"""Slurm-style interactive allocation control and generated OpenSSH targets."""

import dataclasses
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import slurm_atlas.common.config as config
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.service import TERMINAL
from slurm_atlas.ssh.endpoints import verify_endpoint

MAX_SECONDS = 12 * 60 * 60  # Product policy for interactive allocations only.


def limited(request):
    if request.seconds > MAX_SECONDS:
        raise AtlasError(
            "Interactive allocations have a maximum time limit of 12:00:00"
        )
    return dataclasses.replace(request, seconds=request.seconds or MAX_SECONDS)


def owned_job(service, key):
    import re

    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise AtlasError("Specify the full interactive job ID")
    record = service.job(key)
    if not record or record.get("owner") != authenticated_username(service.core):
        raise AtlasError(
            "Interactive allocation not found or not owned by this account"
        )
    if not record.get("interactive"):
        raise AtlasError(
            "This is a batch/foreground job, not an interactive allocation"
        )
    if record.get("state") in TERMINAL or record.get("cancel") or record.get("fenced"):
        raise AtlasError("Interactive allocation has ended or is stopping")
    return record


def identity(key):
    from slurm_atlas.hosts.sessions import create_identity, private_directory

    private, public = create_identity(key)
    # Reuse the host's strict OpenSSH file generator without copying a private key
    # into shared storage. Every connecting machine authorizes its own public key.
    config.private_text(
        private_directory(key) / "identity.json", json.dumps({"identity": private})
    )
    return private, public


def start(service, request):
    from slurm_atlas.hosts.environment import prepare
    from slurm_atlas.hosts.sessions import private_directory
    from slurm_atlas.storage.catalogue import identity as new_id

    request = limited(request)
    workspace = service.selected_workspace()
    snapshot = service.catalogue.read()
    owner = authenticated_username(service.core)
    matches = [
        (key, host)
        for key, host in snapshot.get("hosts", {}).items()
        if host.get("workspace") == workspace
        and host.get("owner") == owner
        and host.get("state") == "READY"
        and not host.get("cancel")
    ]
    if len(matches) != 1:
        raise AtlasError(
            "Start one owned CPU host on this shared workspace before requesting an interactive allocation"
        )
    host_key, host = matches[0]
    storage = snapshot["workspaces"][workspace].get("storage") or {}
    if storage.get("kind") != "shared" or not storage.get("verified"):
        raise AtlasError(
            "Interactive allocations require the host's verified shared workspace"
        )
    # The existing image builder provides OpenSSH and the non-root atlas account,
    # preserving a custom compute image as the base of its cached derivative.
    if service.config.get("remote_host") == host_key:
        choices = dict(service.config)
        image, revision = prepare(service.core, choices)
        reference = service.catalogue.read()["images"][image]["revisions"][revision][
            "image"
        ]
    else:
        from slurm_atlas.hosts.interactive_control import operation

        print(
            "Preparing the interactive environment (cached after first use)...",
            file=sys.stderr,
        )
        reference = operation(service, host_key, host, "prepare", {})
    client = new_id()
    _, public = identity(client)
    metadata = {"jump_host": host_key, "clients": {client: public}}
    if service.config.get("remote_host") == host_key:
        key = service.submit(
            request, argv=["/bin/true"], interactive=metadata, image_ref=reference
        )
    else:
        from slurm_atlas.hosts.interactive_control import operation

        key = operation(
            service,
            host_key,
            host,
            "submit",
            {
                "request": request.to_dict(),
                "interactive": metadata,
                "image_ref": reference,
            },
        )
    # The allocation's local key state is keyed by the job ID, but the client
    # identity itself stays in its original private directory.
    source = private_directory(client) / "identity.json"
    config.private_text(private_directory(key) / "identity.json", source.read_text())
    return key


def authorize(service, key, record=None, identity_file=None):
    from slurm_atlas.hosts.sessions import private_directory, public_identity

    record = record if record is not None else owned_job(service, key)
    existing = private_directory(key) / "identity.json"
    if identity_file:
        from slurm_atlas.hosts.sessions import create_identity

        private, public = create_identity(key, identity_file)
    elif existing.exists():
        private = json.loads(existing.read_text())["identity"]
        public = public_identity(private + ".pub")
    else:
        private, public = identity(key)
    client = hashlib.sha256(public.encode()).hexdigest()
    interactive = record["interactive"]
    if interactive.get("clients", {}).get(
        client
    ) == public and client in interactive.get("authorized_clients", []):
        # A fresh owned-job read confirms that this exact key is still installed.
        # VS Code makes several connections; don't rewrite shared state and wait
        # for another acknowledgement on every probe.
        return client

    def update(state):
        current = state["jobs"].get(key)
        if (
            not current
            or current.get("owner") != record["owner"]
            or current.get("cancel")
        ):
            raise AtlasError(
                "Interactive allocation stopped before connection authorization"
            )
        current["interactive"].setdefault("clients", {})[client] = public

    host_key = record["interactive"]["jump_host"]
    if service.config.get("remote_host") == host_key:
        service.catalogue.change(update)
    else:
        from slurm_atlas.hosts.interactive_control import operation

        host = service.catalogue.read().get("hosts", {}).get(host_key)
        if (
            not host
            or host.get("owner") != record["owner"]
            or host.get("state") != "READY"
        ):
            raise AtlasError("The owned CPU host is unavailable")
        operation(
            service,
            host_key,
            host,
            "authorize",
            {"key": key, "client": client, "public": public},
        )
    return client


def wait_ready(service, key):
    waiting_reported = False
    try:
        while True:
            record = owned_job(service, key)
            if record.get("interactive", {}).get("endpoint"):
                verify_endpoint(service.core, service.config["project"], record)
                return record
            if record.get("state") != "RUNNING":
                service.reconcile(only=key)
            if not record.get("execution_started") and not waiting_reported:
                print(
                    f"salloc: job {key}: queued / preparing allocation", file=sys.stderr
                )
                waiting_reported = True
            time.sleep(3)
    except KeyboardInterrupt:
        service.cancel(key)
        raise AtlasError("Interactive allocation cancelled while waiting") from None


def ssh_quote(value):
    value = str(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise AtlasError("Invalid SSH configuration value")
    return '"' + value.replace("\\", "/").replace('"', '\\"') + '"'


def install_alias(path, text):
    """Use the existing managed Include; never replace the user's SSH entries."""
    from slurm_atlas.ssh.access import atomic_text, ssh_home
    import fcntl

    directory = ssh_home() / ".ssh" / "atlas"
    if directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link managed SSH directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    config_file = directory.parent / "config"
    lock = directory / ".lock"
    if config_file.is_symlink() or lock.is_symlink():
        raise AtlasError("Refusing a symbolic-link SSH config or lock")
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        content = config_file.read_text() if config_file.exists() else ""
        name = next(
            line.split()[1] for line in text.splitlines() if line.startswith("Host ")
        )
        if any(
            name in line.split()[1:]
            for line in content.splitlines()
            if line.split() and line.split()[0].lower() == "host"
        ):
            raise AtlasError(
                "SSH alias already exists in your unmanaged SSH configuration"
            )
        atomic_text(directory / path, text)
        include = "Include " + ssh_quote(directory / "*.conf")
        if include not in content.splitlines():
            backup = config_file.with_name("config.atlas-backup")
            if content and not backup.exists():
                config.private_text(backup, content)
            atomic_text(
                config_file,
                "# Atlas managed SSH targets\n" + include + "\n\nHost *\n" + content,
            )
    return str(directory / path)


def connect(service, key, install=False, identity_file=None):
    from slurm_atlas.jobs.ids import service_id

    key = service_id(service, key)
    from slurm_atlas.hosts.sessions import connection_files
    from slurm_atlas.ssh.access import register
    from slurm_atlas.ssh.jump import ensure_jump

    if os.name == "nt":
        raise AtlasError("Automated Atlas SSH connections require Linux, macOS or WSL")
    record = owned_job(service, key)
    client = authorize(service, key, record, identity_file=identity_file)
    endpoint = verify_endpoint(service.core, service.config["project"], record)
    host_key = record["interactive"]["jump_host"]
    host = service.catalogue.read().get("hosts", {}).get(host_key)
    if (
        not host
        or host.get("owner") != record["owner"]
        or host.get("state") != "READY"
        or host.get("cancel")
    ):
        raise AtlasError(
            "The CPU jump host is unavailable; the allocation deadline is unchanged"
        )
    remote = service.config.get("remote_host") == host_key
    if not remote:
        registered = register(service.core, service.config["project"], host_key, host)
        jump = registered["ssh_alias"]
        ensure_jump(service, host_key, host, endpoint)
    else:
        from slurm_atlas.ssh.jump import launch

        launch(service.config["project"], host_key)
        jump = None
    # connection_files supplies strict host-key checking, private identity paths
    # and forwarding defaults shared with the existing host implementation.
    ssh_record = {**record, **endpoint, "state": "READY"}
    ssh, original = connection_files(
        ssh_record,
        key,
        service.core,
        service.config["project"],
        address=endpoint["address"],
        port=endpoint["port"],
        jump=jump,
        **({"identity_file": identity_file} if identity_file else {}),
    )
    name = "atlas-job-" + key
    text = (
        Path(ssh[2])
        .read_text()
        .replace("Host " + original + "\n", "Host " + name + "\n", 1)
    )
    from slurm_atlas.ssh.access import atomic_text

    runtime_text = text
    if not remote:
        runtime_text += "\n" + Path(registered["ssh_config"]).read_text()
    atomic_text(Path(ssh[2]), runtime_text)
    if not remote:
        # Some OpenSSH versions lose quoting when expanding ProxyJump's implicit
        # ssh -F command (platformdirs can contain "Application Support"). Use
        # the same jump connection with an explicitly quoted -W command for our
        # private -F invocation. The installed normal alias retains ProxyJump.
        proxy = shlex.join(
            ["ssh", "-F", registered["ssh_config"], "-W", "[%h]:%p", jump]
        )
        ssh.extend(["-o", "ProxyCommand=" + proxy])
    path = install_alias("job-" + key + ".conf", text) if install else ssh[2]
    # The server acknowledges writing authorized_keys; a fixed sleep can race
    # object-store latency and wrongly report an authentication failure.
    deadline = time.monotonic() + 30
    while client not in owned_job(service, key)["interactive"].get(
        "authorized_clients", []
    ):
        if time.monotonic() >= deadline:
            raise AtlasError(
                "The allocation has not acknowledged this machine's SSH key; reconnect shortly"
            )
        time.sleep(1)
    return {
        "alias": name,
        "ssh": [*ssh, name],
        "config": path,
        "workspace": record["root"],
        "cwd": record.get("cwd", record["root"]),
        "endpoint": endpoint,
    }


def instructions(key, seconds):
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    print(
        f"Interactive job {key} is ready.\nTime limit: {hours:02}:{minutes:02}:{seconds:02}\n"
    )
    print(
        "Connect with:\n  ATLAS:    atlas job connect "
        + key
        + " --ssh-config\n  SSH:      ssh atlas-job-"
        + key
    )
    print("\nVS Code: Remote-SSH: Connect to Host… → atlas-job-" + key)
    print(
        "Run the ATLAS command once on each connecting machine before using its SSH alias."
    )
    print("Cancel with: scancel " + key)


def attach(service, key, command, pty=True):
    target = connect(service, key)
    argv = [*target["ssh"][:-1], "-tt" if pty else "-T", target["alias"]]
    if command:
        argv.append(
            "cd -- " + shlex.quote(target["cwd"]) + " && exec " + shlex.join(command)
        )
    try:
        return subprocess.call(argv)
    except KeyboardInterrupt:
        return 130


def finish(service, key, code):
    """Report a controlling shell's exit without mislabelling it as scancel."""
    record = owned_job(service, key)
    host_key = record["interactive"]["jump_host"]
    payload = {"key": key, "exit_code": code}
    if service.config.get("remote_host") == host_key:

        def update(state):
            job = state["jobs"].get(key)
            if not job or job.get("cancel") or job.get("fenced"):
                return
            job["interactive"]["completion"] = code

        service.catalogue.change(update)
    else:
        from slurm_atlas.hosts.interactive_control import operation

        host = service.catalogue.read().get("hosts", {}).get(host_key)
        if not host or host.get("state") != "READY":
            raise AtlasError(
                "Could not report allocation completion; use scancel or reconnect"
            )
        operation(service, host_key, host, "complete", payload)


def run_allocation(args, service, request):
    existing = os.environ.get("ATLAS_ALLOCATION_ID")
    command = args.workload[1:] if args.workload[:1] == ["--"] else args.workload
    if getattr(args, "json", False):
        raise AtlasError("Terminal allocations do not support --json")
    if args.command == "salloc" and args.no_shell and command:
        raise AtlasError("Do not supply a command with salloc --no-shell")
    if args.command == "srun" and existing:
        if os.environ.get("ATLAS_ALLOCATION_PROJECT") != service.config["project"]:
            raise AtlasError("The active allocation belongs to another project")
        record = owned_job(service, existing)
        for field in ("cpus", "memory", "nodes", "tasks"):
            if hasattr(args, field) and getattr(args, field) > record["request"][field]:
                raise AtlasError("Step resources exceed the interactive allocation")
        if (hasattr(args, "gpus") or hasattr(args, "gres")) and request.gpus > record[
            "request"
        ]["gpus"]:
            raise AtlasError("Step GPUs exceed the interactive allocation")
        return attach(service, existing, command, getattr(args, "pty", False))
    key = start(service, request)
    print(f"{args.command}: job {key} submitted", file=sys.stderr)
    record = wait_ready(service, key)
    instructions(key, record["request"]["seconds"])
    if args.command == "salloc":
        if args.no_shell:
            return 0
        environment = dict(
            os.environ,
            ATLAS_ALLOCATION_ID=key,
            ATLAS_ALLOCATION_PROJECT=service.config["project"],
            SLURM_JOB_ID=key,
        )
        try:
            code = subprocess.call(
                command or [os.environ.get("SHELL", "/bin/bash")], env=environment
            )
        except KeyboardInterrupt:
            code = 130
    else:
        code = attach(service, key, command, True)
    # A transport failure is not proof the user's program ended. Keep the
    # allocation for reconnection; its original runtime cap still applies.
    code = 128 - code if code < 0 else code
    if code != 255:
        finish(service, key, code)
    return code
