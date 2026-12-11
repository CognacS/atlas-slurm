"""SDK-managed remote login/editor sessions with explicit durable-storage prerequisites."""

from contextlib import ExitStack
import base64
import os
import sys
import json
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import time

from platformdirs import user_state_path

import slurm_atlas.common.bundle as bundle
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.resources import resolve
from slurm_atlas.jobs.script import Request
from slurm_atlas.jobs.service import Service, TERMINAL
from slurm_atlas.common.config import private_text
from slurm_atlas.storage.shared import storage_config
from slurm_atlas.storage.catalogue import identity


def require_owned(record, core):
    if record.get("owner") != authenticated_username(core):
        raise AtlasError(
            "This remote session is not owned by your authenticated account"
        )


def private_directory(key):
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise AtlasError("Invalid remote session identity")
    from slurm_atlas.common.config import remote_interface

    if remote_interface():
        from slurm_atlas.ssh.access import ssh_home

        path = ssh_home() / ".local/state/slurm-atlas/hosts" / key
    else:
        path = user_state_path("slurm-atlas", appauthor=False) / "hosts" / key
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise AtlasError("Refusing a symbolic-link SSH state directory")
    path.chmod(0o700)
    return path


def public_identity(path):
    result = subprocess.run(
        ["ssh-keygen", "-l", "-f", str(path)], capture_output=True, timeout=10
    )
    if result.returncode:
        raise AtlasError("Invalid SSH public key")
    fields = Path(path).read_text().strip().split()
    if len(fields) < 2 or not fields[0].startswith("ssh-"):
        raise AtlasError("Unsupported SSH public key format")
    return " ".join(fields[:2])


def create_identity(key, identity_file=None):
    if not shutil.which("ssh") or not shutil.which("ssh-keygen"):
        raise AtlasError("Install an OpenSSH client with ssh and ssh-keygen")
    path = (
        Path(identity_file).expanduser().resolve()
        if identity_file
        else private_directory(key) / "id_ed25519"
    )
    if not identity_file and not path.exists():
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
            check=True,
            timeout=15,
        )
        path.chmod(0o600)
    elif not path.is_file():
        raise AtlasError("SSH identity file does not exist")
    public = public_identity(str(path) + ".pub")
    return str(path), public


def lookup(args, core, choices):
    service = Service(core, choices)
    records = service.catalogue.read().get("hosts", {})
    if args.name in records:
        matches = [(args.name, records[args.name])]
    else:
        owner = authenticated_username(core)
        matches = [
            (key, record)
            for key, record in records.items()
            if args.name == record.get("name") and record.get("owner") == owner
        ]
        active = [
            (key, record) for key, record in matches if record.get("state") != "STOPPED"
        ]
        if active:
            matches = active
        elif matches:
            matches = [max(matches, key=lambda item: item[1].get("created", 0))]
    if len(matches) != 1:
        raise AtlasError("Specify one existing remote session name or ID")
    key, record = matches[0]
    require_owned(record, core)
    return service, key, record


def raw_run(core, project, native):
    return core.get(f"/api/v1/-/{project}/runs/{native}")


def endpoints(raw):
    k8s = (raw.get("status") or {}).get("k8s") or {}
    service = k8s.get("service") or {}
    ports = [
        p.get("nodePort")
        for p in (service.get("spec") or {}).get("ports", [])
        if p.get("port") == 2222 and p.get("nodePort")
    ]
    values = []
    for pod in k8s.get("pods") or []:
        status = pod.get("status") or {}
        if status.get("podIP"):
            values.append((status["podIP"], 2222))
        if status.get("hostIP"):
            values.extend((status["hostIP"], port) for port in ports)
    return sorted(set(values))


def public_host_key(record):
    """Validate the public identity supplied through authenticated project state."""
    fields = record["host_key"].split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519":
        raise AtlasError("Remote host did not publish a supported public host key")
    try:
        blob = base64.b64decode(fields[1], validate=True)
        if (
            len(blob) != 51
            or blob[:15] != b"\x00\x00\x00\x0bssh-ed25519"
            or blob[15:19] != b"\x00\x00\x00 "
        ):
            raise ValueError("Invalid ed25519 key encoding")
    except ValueError:
        raise AtlasError("Malformed public host key") from None
    return fields


def refresh_proxy_host_key(record, key):
    fields = public_host_key(record)
    alias = "atlas-" + key
    from slurm_atlas.ssh.access import atomic_text

    atomic_text(
        private_directory(key) / "known_hosts_vscode",
        f"{alias},[{alias}]:2222 " + " ".join(fields[:2]) + "\n",
    )


def connection_files(
    record,
    key,
    core,
    project,
    address=None,
    port=None,
    jump=None,
    proxy_command=None,
    identity_file=None,
):
    require_owned(record, core)
    if record.get("state") != "READY" or not record.get("host_key"):
        raise AtlasError("Remote session is not ready; inspect its status first")
    if record.get("user") != "atlas":
        raise AtlasError("Unexpected SSH account in remote session metadata")
    for value in (address, jump):
        if value and (
            value.startswith("-") or not re.fullmatch(r"[A-Za-z0-9_.:@-]+", value)
        ):
            raise AtlasError("Invalid SSH address or jump-host syntax")
    if port is not None and not 1 <= port <= 65535:
        raise AtlasError("SSH port must be between 1 and 65535")
    if proxy_command:
        address = "127.0.0.1"
        port = 2222
    if not address:
        raw = raw_run(core, project, record["native_id"])
        candidates = endpoints(raw)
        for candidate, number in candidates:
            try:
                with socket.create_connection((candidate, number), timeout=2):
                    address, port = candidate, number
                break
            except OSError:
                continue
        if not address:
            raise AtlasError(
                "No directly reachable SSH route. Supply --address/--ssh-port and, if needed, --jump through an approved bastion; never disable host-key checks"
            )
    port = port or 2222
    fields = public_host_key(record)
    local = private_directory(key)
    selected_identity = identity_file
    identity_file = local / "identity.json"
    if not selected_identity and not identity_file.exists():
        raise AtlasError(
            "No local SSH identity for this session; use the machine that created it or an explicitly configured SSH identity"
        )
    identity = selected_identity or json.loads(identity_file.read_text())["identity"]
    alias = "atlas-" + key
    known = local / ("known_hosts_vscode" if proxy_command else "known_hosts")
    from slurm_atlas.ssh.access import atomic_text

    atomic_text(known, f"{alias},[{alias}]:{port} " + " ".join(fields[:2]) + "\n")

    def quoted(value):
        value = str(value)
        if any(c in value for c in "\r\n"):
            raise AtlasError("Invalid SSH configuration value")
        return '"' + value.replace("\\", "/").replace('"', '\\"') + '"'

    lines = [
        f"Host {alias}",
        f"  HostName {quoted(address)}",
        f"  Port {port}",
        f"  User {record['user']}",
        f"  IdentityFile {quoted(identity)}",
        "  IdentitiesOnly yes",
        "  StrictHostKeyChecking yes",
        f"  HostKeyAlias {alias}",
        f"  UserKnownHostsFile {quoted(known)}",
        "  ForwardAgent no",
        "  ExitOnForwardFailure yes",
        "  ServerAliveInterval 30",
    ]
    if proxy_command:
        lines.append("  ProxyCommand " + proxy_command)
    if jump:
        lines.append("  ProxyJump " + quoted(jump))
    configuration = local / ("ssh_config_vscode" if proxy_command else "ssh_config")
    atomic_text(configuration, "\n".join(lines) + "\n")
    return ["ssh", "-F", str(configuration)], alias


def release_volume(service, key, record, core, project):
    """Close job admission atomically before ending the volume-owning workflow."""
    owner = record.get("owner_run") or record.get("volume_pipeline")
    if not owner:
        raise AtlasError("This host has no workflow-held volume")
    if record.get("state") != "STOPPED":
        raise AtlasError(
            "Stop the host and confirm its status before releasing its volume"
        )
    if record.get("native_id") and not record.get("native_deleted"):
        native = raw_run(core, project, record["native_id"])
        if (native.get("status") or {}).get("state") not in (
            "STOPPED",
            "COMPLETED",
        ):
            raise AtlasError("Native host is not confirmed stopped")
    snapshot = service.catalogue.read()
    if snapshot["workspaces"][record["workspace"]].get("active_host") != key:
        raise AtlasError(
            "A replacement host owns this workspace; its volume cannot be released here"
        )
    confirmed_terminal = set()
    for job_id, job in snapshot["jobs"].items():
        if (
            job.get("workspace") == record["workspace"]
            and job.get("state") not in TERMINAL
        ):
            if not job.get("native_id") or (
                raw_run(core, project, job["native_id"]).get("status") or {}
            ).get("state") not in ("STOPPED", "COMPLETED", "ERROR"):
                raise AtlasError(
                    "Compute jobs are still active or uncertain; retain the volume"
                )
            confirmed_terminal.add(job_id)
    if (record.get("started") or record.get("storage_initialized")) and not record.get(
        "backup_complete"
    ):
        raise AtlasError(
            "Host did not confirm a complete final backup; reconnect a recovery host before releasing the volume"
        )
    from slurm_atlas.storage.session import stop_volume

    def fence(state):
        from slurm_atlas.storage.shared import active_operations

        workspace = state["workspaces"][record["workspace"]]
        if active_operations(state, record["workspace"]) or workspace.get(
            "file_backup_required"
        ):
            raise AtlasError(
                "Live file operations or uncheckpointed changes hold this volume; retain it"
            )
        if workspace.get("active_host") != key:
            raise AtlasError(
                "Workspace ownership changed; volume release was not started"
            )
        for job_id, job in state["jobs"].items():
            if (
                job.get("workspace") == record["workspace"]
                and job.get("state") not in TERMINAL
                and job_id not in confirmed_terminal
            ):
                raise AtlasError(
                    "A new or uncertain job holds this volume; release was not started"
                )
        # Admission and this gate share the catalogue CAS. A submission that
        # read the previous verified flag must recheck inside its own intent.
        workspace["storage"]["verified"] = False
        state["hosts"][key]["volume_releasing"] = True

    service.catalogue.change(fence)
    stop_volume(core, project, owner)

    def released(state):
        state["hosts"][key].update(volume_released=True, volume_releasing=False)
        state["workspaces"][record["workspace"]]["storage"]["verified"] = False

    service.catalogue.change(released)
    return {
        "host": record["name"],
        "status": "Volume release requested; files recoverable from the last S3 backup",
    }


def start(args, core, choices):
    if not args.server_image:
        raise AtlasError(
            "Build the remote server image first and specify --server-image; see examples/Dockerfile.remote"
        )
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}", args.name or ""):
        raise AtlasError("Specify a simple remote-session name (up to 48 characters)")
    if args.cpus < 1 or args.mem < 1:
        raise AtlasError("Host CPU and memory requests must be positive")
    if args.claim and args.session_volume:
        raise AtlasError("Choose --claim or --session-volume")
    if args.session_volume is not None and args.session_volume < 1:
        raise AtlasError("Session volume size must be positive")
    owner = authenticated_username(core)
    service = Service(core, choices)
    state = service.catalogue.read()
    if (
        choices.get("image") not in state["images"]
        or args.server_image not in state["images"]
    ):
        raise AtlasError(
            "Selected compute image and server image must exist in this project"
        )
    workspace_name = choices.get("workspace") or "main"
    existing = next(
        (
            key
            for key, w in state["workspaces"].items()
            if w["image"] == choices["image"] and w["name"] == workspace_name
        ),
        None,
    )
    previous_storage = state["workspaces"].get(existing, {}).get("storage") or {}
    provisioning = bool(args.session_volume)
    if provisioning and previous_storage.get("owner_run"):
        previous_owner = raw_run(
            core, choices["project"], previous_storage["owner_run"]
        )
        if (previous_owner.get("status") or {}).get("state") not in (
            "STOPPED",
            "COMPLETED",
            "ERROR",
        ):
            raise AtlasError(
                "The previous session volume is still owned by a live workflow; reconnect or release it before creating another"
            )
    if not provisioning and previous_storage.get("owner_run"):
        if any(
            host.get("workspace") == existing
            and host.get("owner_run") == previous_storage["owner_run"]
            and (host.get("volume_releasing") or host.get("volume_released"))
            for host in state.get("hosts", {}).values()
        ):
            raise AtlasError(
                "This session volume is being released; request a new --session-volume after its owner stops"
            )
    args.claim = (
        None
        if provisioning
        else (
            args.claim
            or (state["workspaces"].get(existing, {}).get("storage") or {}).get("claim")
            or (state.get("storage") or {}).get("claim")
        )
    )
    if not args.claim and not provisioning:
        raise AtlasError(
            "Use --session-volume SIZE for workflow-held RWX storage, or --claim for an independently retained volume"
        )
    if existing:
        workspace = existing
        saved = state["workspaces"][workspace]
        if service.catalogue.manifest(saved["head"])["conflicts"]:
            raise AtlasError(
                "Resolve saved conflicts before initializing shared storage"
            )
        if (
            not provisioning
            and saved.get("storage")
            and saved["storage"].get("claim") != args.claim
        ):
            raise AtlasError("Workspace already uses another claim")
    else:
        workspace = service.catalogue.workspace(workspace_name, choices["image"], True)
    for prior in state.get("hosts", {}).values():
        if (
            prior.get("name") == args.name and prior.get("owner") == owner
        ) or prior.get("workspace") == workspace:
            if (
                prior.get("state") == "STOPPED"
                and prior.get("native_id")
                and not prior.get("native_deleted")
            ):
                raw = raw_run(core, choices["project"], prior["native_id"])
                if (raw.get("status") or {}).get("state") not in (
                    "STOPPED",
                    "COMPLETED",
                ):
                    raise AtlasError(
                        "Previous native service is not confirmed stopped; inspect/stop it before replacement"
                    )
    storage = storage_config(args.claim, workspace) if args.claim else None
    if storage and previous_storage.get("owner_run"):
        storage["owner_run"] = previous_storage["owner_run"]
        from slurm_atlas.storage.session import require_volume

        require_volume(core, choices["project"], storage)
    if storage and getattr(args, "simplified", False):
        storage["persistent_home"] = True
    key = identity()
    profile = next((p for p in core.profiles() if p["id"] == "cpu"), None)
    if profile is None:
        raise AtlasError(
            "Atlas's verified reserved CPU profile is unavailable; no shared/default profile was substituted"
        )
    mapping = resolve(Request(cpus=args.cpus, memory=args.mem), [profile])
    image = state["images"][args.server_image]
    server_revision = getattr(args, "server_revision", None) or image["current"]
    reference = image["revisions"][server_revision]["image"]
    function_name = "h-" + key[:12]
    if len("s-" + choices["project"] + "-" + function_name + "-latest") > 63:
        raise AtlasError("Project name is too long for Core's generated service names")
    identity_key = key
    if getattr(args, "simplified", False):
        from slurm_atlas.ssh.access import slot

        identity_key = slot(choices["project"], owner, args.name, core)
    private_key, public_key = create_identity(identity_key, args.identity)
    identity_record = private_directory(key) / "identity.json"
    private_text(identity_record, json.dumps({"identity": private_key}))
    settings = {
        "role": "host",
        "transport": "websocket",
        "id": key,
        "workspace": workspace,
        "workspace_name": workspace_name,
        "project": choices["project"],
        "image": choices["image"],
        "revision": choices.get("revision")
        or state["images"][choices["image"]]["current"],
        "storage": storage,
        "bucket": service.objects.bucket,
        "prefix": service.objects.prefix,
        "public_key": public_key,
        "user": "atlas",
        "vscode": args.command == "vscode" or args.with_vscode,
        "persistent_home": getattr(args, "simplified", False),
        "owner": owner,
    }
    record = {
        "id": key,
        "name": args.name,
        "workspace": workspace,
        "owner": owner,
        "image": reference,
        "server_image": args.server_image,
        "compute_image": choices["image"],
        "compute_revision": settings["revision"],
        "compute_ref": state["images"][choices["image"]]["revisions"][
            settings["revision"]
        ]["image"],
        "workspace_name": workspace_name,
        "managed": getattr(args, "simplified", False),
        "recovery_id": state["workspaces"]
        .get(workspace, {})
        .get("recovery", {})
        .get("id"),
        "transport": "websocket",
        "lifecycle_protocol": 2,
        "profile": mapping["profile"],
        "function_name": function_name,
        "native_id": None,
        "state": "SUBMITTING",
        "created": time.time(),
        "user": "atlas",
        "vscode": settings["vscode"],
        "claim": args.claim,
        "owner_run": (storage or {}).get("owner_run"),
    }

    def reserve(snapshot):
        from slurm_atlas.storage.shared import active_operations

        if active_operations(snapshot, workspace):
            raise AtlasError(
                "A live file operation is active or uncertain; wait before replacing the host"
            )
        if provisioning or not snapshot["workspaces"][workspace].get("storage"):
            # Conversion must be idle; replacing a shared login host must not
            # require stopping its independent queued/running compute jobs.
            service.catalogue.idle(snapshot, workspace)
        for item in snapshot.get("hosts", {}).values():
            if item.get("workspace") == workspace and item.get("volume_releasing"):
                raise AtlasError(
                    "Volume release is in progress; wait before replacing the host"
                )
            if item.get("state") != "STOPPED" and (
                (item.get("name") == args.name and item.get("owner") == owner)
                or item.get("workspace") == workspace
            ):
                raise AtlasError(
                    "A host already exists or its submission is uncertain; inspect it before starting another"
                )
        snapshot.setdefault("hosts", {})[key] = record
        if storage:
            snapshot["workspaces"][workspace]["storage"] = {
                **storage,
                "verified": False,
            }
        snapshot["workspaces"][workspace]["active_host"] = key

    service.catalogue.change(reserve)
    try:
        if provisioning:
            from slurm_atlas.storage.session import create_volume

            def acknowledge(**values):
                service.catalogue.change(
                    lambda snapshot: snapshot["hosts"][key].update(values)
                )

            acknowledge(state="PROVISIONING")
            claim, owner_run = create_volume(
                core,
                choices["project"],
                key,
                args.session_volume,
                acknowledge,
            )
            args.claim = claim
            storage = {**storage_config(claim, workspace), "owner_run": owner_run}
            if getattr(args, "simplified", False):
                storage["persistent_home"] = True
            settings["storage"] = storage

            def attach(snapshot):
                snapshot["workspaces"][workspace]["storage"] = {
                    **storage,
                    "verified": False,
                }
                snapshot["hosts"][key].update(claim=claim, owner_run=owner_run)

            service.catalogue.change(attach)
        function = core.project(choices["project"]).new_function(
            name=function_name,
            kind="container",
            image=reference,
            command="/opt/atlas-runtime/bin/python",
            source={
                "source": "atlas_bootstrap.py",
                "base64": base64.b64encode(bundle.source(settings).encode()).decode(),
                "lang": "python",
            },
        )
        run = function.run(
            "serve",
            args=["-I", "/shared/atlas_bootstrap.py"],
            profile=mapping["profile"],
            resources=mapping["resources"],
            run_as_user=1000,
            run_as_group=1000,
            fs_group=1000,
            replicas=1,
            volumes=[
                {
                    "volume_type": "shared_volume",
                    "name": args.claim,
                    "mount_path": "/workspace",
                }
            ],
            service_type="ClusterIP",
            service_ports=[{"port": 8081, "target_port": 8081}],
        )
        service.catalogue.change(
            lambda snapshot: snapshot["hosts"][key].update(
                native_id=run.id, state="STARTING"
            )
        )
    except Exception:
        service.catalogue.change(
            lambda snapshot: snapshot["hosts"][key].update(state="SUBMISSION_AMBIGUOUS")
        )
        raise AtlasError(
            "Host submission was not acknowledged; inspect host status before retrying"
        ) from None
    return {
        "host": args.name,
        "id": key,
        "native_id": run.id,
        "state": "STARTING",
        "next": "atlas host status " + args.name,
        "connection": "SSH uses the authenticated Atlas HTTPS proxy; no public editor port was opened",
    }


def simple_start(args, core, choices):
    """One host per owner/name, automatic environment/storage and reusable SSH."""
    from slurm_atlas.hosts.environment import DEFAULT_SIZE, prepare
    from slurm_atlas.ssh.access import register
    import slurm_atlas.common.config as config
    import hashlib

    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}", args.name):
        raise AtlasError("Specify a simple host name (up to 48 characters)")
    import math

    if (
        not math.isfinite(args.wait_timeout)
        or args.wait_timeout <= 0
        or args.cpus < 1
        or args.mem < 1
    ):
        raise AtlasError("Host resources and readiness timeout must be positive")
    if args.claim and args.session_volume is not None:
        raise AtlasError("Choose --claim or --session-volume")
    if args.session_volume is not None and args.session_volume < 1:
        raise AtlasError("Session volume size must be positive")
    owner = authenticated_username(core)
    service = Service(core, choices)
    snapshot = service.catalogue.read()
    active = [
        (key, h)
        for key, h in snapshot.get("hosts", {}).items()
        if h.get("owner") == owner
        and h.get("name") == args.name
        and h.get("state") != "STOPPED"
    ]
    if len(active) > 1:
        raise AtlasError(
            "Multiple hosts match this account/name; inspect them before continuing"
        )
    if active:
        key, record = active[0]
        selected = snapshot["workspaces"].get(record["workspace"], {})
        if choices.get("image") and (
            selected.get("image") != choices["image"]
            or selected.get("name") != (choices.get("workspace") or "main")
        ):
            raise AtlasError(
                "Host "
                + args.name
                + " belongs to "
                + str(selected.get("image"))
                + "/"
                + str(selected.get("name"))
                + "; select that workspace or start a differently named host"
            )
        if record.get("native_id") and record.get("state") == "READY":
            native = raw_run(core, choices["project"], record["native_id"])
            native_state = (native.get("status") or {}).get("state")
            if native_state in ("STOPPED", "COMPLETED"):
                service.catalogue.change(
                    lambda s: s["hosts"][key].update(state="STOPPED")
                )
                active = []
            elif native_state == "ERROR":
                raise AtlasError(
                    "The native host failed; stop it before starting a replacement"
                )
            else:
                from slurm_atlas.storage.session import require_volume

                saved = snapshot["workspaces"][record["workspace"]]
                require_volume(core, choices["project"], saved.get("storage") or {})
    if active:
        key, record = active[0]
        if args.dockerfile:
            raise AtlasError("Stop the current host before rebuilding its environment")
        if record.get("state") not in ("READY", "STARTING"):
            raise AtlasError(
                "Existing host needs attention; inspect atlas host status before retrying"
            )
    else:
        choices = dict(choices)
        args.simplified = True
        if choices.get("_recovery_server_image"):
            args.server_image = choices["_recovery_server_image"]
            args.server_revision = choices["_recovery_server_revision"]
        else:
            args.server_image, args.server_revision = prepare(
                core, choices, args.dockerfile, args.context
            )
        if not choices.get("_workspace_override") and choices.get("workspace") in (
            None,
            "main",
        ):
            choices["workspace"] = (
                "user-" + hashlib.sha256(owner.encode()).hexdigest()[:10]
            )
        saved = next(
            (
                w
                for w in service.catalogue.read()["workspaces"].values()
                if w["image"] == choices["image"] and w["name"] == choices["workspace"]
            ),
            {},
        )
        storage = saved.get("storage") or {}
        if not args.claim and not args.session_volume:
            if storage.get("owner_run"):
                native = raw_run(core, choices["project"], storage["owner_run"])
                if (native.get("status") or {}).get("state") in (
                    "STOPPED",
                    "COMPLETED",
                    "ERROR",
                ):
                    args.session_volume = DEFAULT_SIZE
            elif not storage.get("claim") and not (snapshot.get("storage") or {}).get(
                "claim"
            ):
                args.session_volume = DEFAULT_SIZE
        result = start(args, core, choices)
        key = result["id"]
    deadline = time.monotonic() + args.wait_timeout
    previous = None
    while time.monotonic() < deadline:
        record = service.catalogue.read()["hosts"][key]
        state = record.get("state")
        if state != previous:
            print(
                "Host " + args.name + ": " + str(state).lower(),
                file=sys.stderr,
                flush=True,
            )
            previous = state
        if state == "READY":
            break
        if state in ("ERROR", "STOPPED", "DRAINING", "SUBMISSION_AMBIGUOUS"):
            raise AtlasError("Host is " + str(state) + "; inspect atlas host status")
        time.sleep(2)
    else:
        raise AtlasError(
            "Host is still starting; run atlas host start again to reconnect without resubmitting"
        )
    connection = {}
    if os.name != "nt":
        connection = register(
            core, choices["project"], key, record, install=not args.no_ssh_config
        )
    if os.name != "nt" and not args.no_ssh_config:
        from slurm_atlas.ssh.latest import register as latest_target

        latest = latest_target(Service(core, choices), "@lastint")
        connection["interactive_ssh_alias"] = latest["alias"]
    if not args.no_ssh_config:
        connection = {
            key: value
            for key, value in connection.items()
            if key in ("ssh_alias", "connect", "interactive_ssh_alias")
        }
    # Persist selections only in the matching local project; explicit overrides
    # must not silently rewrite an unrelated .atlas directory.
    try:
        local = config.read()
        if local.get("project") == choices["project"]:
            local.update(
                image=record.get("compute_image")
                or service.catalogue.read()["workspaces"][record["workspace"]]["image"],
                workspace=record.get("workspace_name")
                or service.catalogue.read()["workspaces"][record["workspace"]]["name"],
            )
            if record.get("compute_revision"):
                local["revision"] = record["compute_revision"]
            config.write(local)
    except AtlasError:
        pass
    return {
        "host": args.name,
        "state": "READY",
        "environment": record.get("compute_image"),
        "workspace": record.get("workspace_path")
        or service.catalogue.read()["workspaces"][record["workspace"]]["storage"][
            "root"
        ],
        **({"home": record["home_path"]} if record.get("home_path") else {}),
        **connection,
    }


def connection_for_workspace(core, choices):
    """Default SSH connections follow the selected workspace, not a stale name."""
    state = Service(core, choices).catalogue.read()
    owner = authenticated_username(core)
    workspace = next(
        (
            key
            for key, saved in state["workspaces"].items()
            if saved["image"] == choices["image"]
            and saved["name"] == (choices.get("workspace") or "main")
        ),
        None,
    )
    matches = [
        key
        for key, host in state.get("hosts", {}).items()
        if workspace
        and host.get("workspace") == workspace
        and host.get("owner") == owner
        and host.get("state") == "READY"
        and not host.get("cancel")
    ]
    if len(matches) != 1:
        raise AtlasError(
            "Select one ready host for this workspace; inspect atlas host list or start a named host"
        )
    return matches[0]


def host_command(args, core, choices):
    if args.action == "connect" and not args.name and choices.get("image"):
        args.name = connection_for_workspace(core, choices)
    args.name = args.name or "login"
    if not choices.get("project"):
        raise AtlasError("Select a project with atlas init first")
    if args.action == "start":
        if not args.server_image:
            return simple_start(args, core, choices)
        return start(args, core, choices)
    if args.action == "recover":
        from slurm_atlas.storage.recovery import command as recover

        return recover(args, core, choices)
    if args.action in ("upload", "download"):
        from slurm_atlas.storage.transfers import command as transfer

        return transfer(args, core, choices)
    service = Service(core, choices)
    if args.action == "doctor":
        return {
            "reserved_cpu_profile": any(p["id"] == "cpu" for p in core.profiles()),
            "storage": "Use --session-volume SIZE for workflow-held RWX with S3 backup, or --claim for independent RWX storage",
            "transport": "Uses the SDK-configured authenticated HTTPS/WebSocket proxy; direct routes remain optional",
            "runtime_login": "Core credentials are provided by Atlas; Grafana monitoring is a separate login",
            "instructions": "docs/guides/remote-host.md",
        }
    if args.action == "list":
        return [
            {
                field: record.get(field)
                for field in (
                    "id",
                    "name",
                    "owner",
                    "state",
                    "native_id",
                    "vscode",
                    "claim",
                )
            }
            for record in service.catalogue.read().get("hosts", {}).values()
        ]
    service, key, record = lookup(args, core, choices)
    if args.action in ("status", "stop") and not record.get("native_id"):
        # A lost response is not a failed submission. Recover only a unique
        # native record for the exact generated function; never submit again.
        expression = re.compile(r"(?:^|/)" + re.escape(record["function_name"]) + r":")
        matches = [
            run
            for run in core.runs(choices["project"])
            if expression.search((run.get("spec") or {}).get("function", ""))
        ]
        if len(matches) > 1:
            raise AtlasError(
                "Multiple native hosts match this intent; operator review is required"
            )
        if matches:
            record["native_id"] = matches[0]["id"]
            service.catalogue.change(
                lambda snapshot: snapshot["hosts"][key].update(
                    native_id=record["native_id"]
                )
            )
    if args.action == "release-volume":
        return release_volume(service, key, record, core, choices["project"])
    if args.action == "status":
        if record.get("native_id") and not record.get("native_deleted"):
            raw = raw_run(core, choices["project"], record["native_id"])
            native_state = (raw.get("status") or {}).get("state")
            record["native_state"] = native_state
            if native_state == "ERROR":
                record["state"] = "ERROR"
                record["message"] = (
                    "Native service failed; stop this host to remove its service before replacement"
                )
                service.catalogue.change(
                    lambda snapshot: snapshot["hosts"][key].update(
                        state="ERROR", message=record["message"]
                    )
                )
            elif native_state in TERMINAL:
                service.catalogue.change(
                    lambda snapshot: snapshot["hosts"][key].update(
                        state="STOPPED", native_state=native_state
                    )
                )
                record["state"] = "STOPPED"
                service.catalogue.finish("host-" + key)
        record["backup"] = service.catalogue.read()["workspaces"][
            record["workspace"]
        ].get("backup")
        return {
            field: record.get(field)
            for field in (
                "id",
                "name",
                "state",
                "native_id",
                "profile",
                "vscode",
                "claim",
                "message",
                "error_type",
                "error_location",
                "native_state",
                "active_jobs",
                "backup",
                "owner_run",
                "volume_build",
                "volume_pipeline",
                "volume_released",
            )
        }
    if args.action == "backup":
        from slurm_atlas.storage.backups import request_save

        return request_save(service, record["workspace"])
    if args.action == "stop":
        service.catalogue.change(
            lambda snapshot: snapshot["hosts"][key].update(cancel=True)
        )
        if record.get("native_id") and not record.get("native_deleted"):
            raw = raw_run(core, choices["project"], record["native_id"])
            native_state = (raw.get("status") or {}).get("state")
            if native_state == "ERROR":
                # Failed Deployments can still restart. Explicitly delete this
                # owned run/service instead of treating ERROR as termination.
                core.dh.delete_run(record["native_id"], project=choices["project"])
                service.catalogue.change(
                    lambda snapshot: snapshot["hosts"][key].update(
                        state="STOPPED", native_deleted=True
                    )
                )
                service.catalogue.finish("host-" + key)
                return {
                    "host": record["name"],
                    "status": "Failed native service removed; shared volume and compute jobs retained",
                }
            if (
                native_state not in TERMINAL
                and native_state not in ("CREATED", "READY", "PENDING")
                and record.get("lifecycle_protocol") == 2
                and not args.force
            ):

                def drain(snapshot):
                    from slurm_atlas.storage.shared import active_operations

                    if active_operations(snapshot, record["workspace"]):
                        raise AtlasError(
                            "Live file requests are active or uncertain; wait before stopping the host"
                        )
                    snapshot["hosts"][key].update(state="DRAINING")

                service.catalogue.change(drain)
                return {
                    "host": record["name"],
                    "status": "Draining: waiting for compute jobs and a complete backup; shared volume retained",
                    "inspect": "atlas host status " + record["name"],
                }
            if native_state not in TERMINAL:
                outcome = core.stop(choices["project"], record["native_id"])
                if outcome and outcome.get("deleted"):
                    service.catalogue.change(
                        lambda snapshot: snapshot["hosts"][key].update(
                            state="STOPPED", native_deleted=True
                        )
                    )
                    service.catalogue.finish("host-" + key)
            else:
                service.catalogue.change(
                    lambda snapshot: snapshot["hosts"][key].update(state="STOPPED")
                )
        return {
            "host": args.name,
            "status": "stop requested; shared storage and independent compute jobs retained",
        }
    if record.get("state") != "READY" or not record.get("host_key"):
        raise AtlasError("Remote session is not ready; inspect its status first")
    if args.action == "ssh-config":
        if record.get("managed"):
            from slurm_atlas.ssh.access import register

            return register(
                core, choices["project"], key, record, install=not args.no_ssh_config
            )
        if args.address or args.jump or args.ssh_port:
            raise AtlasError("SSH configuration uses the authenticated Atlas proxy")
        if record.get("transport") != "websocket":
            raise AtlasError(
                "This host does not expose the Atlas WebSocket SSH transport"
            )
        if os.name == "nt":
            raise AtlasError(
                "SSH ProxyCommand export currently supports Linux, macOS and WSL"
            )
        command = shlex.join(
            [
                sys.executable,
                "-m",
                "slurm_atlas.ssh.transport",
                "--project",
                choices["project"],
                "--host",
                key,
            ]
        )
        # OpenSSH expands percent tokens even inside quoted ProxyCommand values.
        command = command.replace("%", "%%")
        ssh, alias = connection_files(
            record, key, core, choices["project"], proxy_command=command
        )
        return {
            "ssh_config": ssh[2],
            "host": alias,
            "workspace": record.get("workspace_path")
            or service.catalogue.read()["workspaces"][record["workspace"]]["storage"][
                "root"
            ],
            "instructions": "Use this SSH config with your terminal or preferred SSH-compatible editor",
        }
    editor = args.action == "editor" or args.command == "vscode"
    if editor and not record.get("vscode"):
        raise AtlasError("This host was not started with the editor enabled")
    if editor and not 1024 <= args.port <= 65535:
        raise AtlasError("Choose a local unprivileged port between 1024 and 65535")
    with ExitStack() as stack:
        proxy = record.get("transport") == "websocket" and not (
            args.address or args.jump or args.ssh_port
        )
        if proxy and args.print_only:
            return {
                "command": shlex.join(
                    [
                        sys.executable,
                        "-m",
                        "slurm_atlas",
                        "--project",
                        choices["project"],
                        args.command,
                        args.action,
                        key,
                        "--port",
                        str(args.port),
                    ]
                ),
                "transport": "Authenticated Atlas HTTPS proxy (local port chosen at connection time)",
            }
        address, port = args.address, args.ssh_port
        if proxy:
            from slurm_atlas.ssh.transport import proxy_tunnel
            from slurm_atlas.hosts.control import ensure_current

            try:
                ensure_current(core, choices["project"], key, record)
            except AtlasError:
                print(
                    "atlas: Host CLI update unavailable; SSH remains usable. Inspect atlas doctor.",
                    file=sys.stderr,
                )

            port = stack.enter_context(
                proxy_tunnel(core, choices["project"], record["native_id"])
            )
            address = "127.0.0.1"
        command, alias = connection_files(
            record, key, core, choices["project"], address, port, args.jump
        )
        if editor:
            command += ["-N", "-L", f"127.0.0.1:{args.port}:127.0.0.1:8080"]
        command.append(alias)
        if args.print_only:
            return {
                "command": shlex.join(command),
                **({"editor": f"http://127.0.0.1:{args.port}"} if editor else {}),
            }
        if editor:
            print(
                f"Open http://127.0.0.1:{args.port} after SSH connects. Ctrl+C closes the tunnel.",
                flush=True,
            )
        return subprocess.call(command)
