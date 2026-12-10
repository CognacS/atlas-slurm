"""Run the same bounded file request over host SSH or in a CPU allocation.

The shared volume is authoritative. Transfer manifests only move selected bytes;
file mutations never publish a fictitious S3-only workspace state.
"""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import slurm_atlas.common.bundle as bundle
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.paths import current_directory, display_path, select_directory
from slurm_atlas.storage.filesystem import capture
from slurm_atlas.storage.store import encoded
from slurm_atlas.storage.catalogue import identity

MUTATIONS = frozenset(("mkdir", "rm", "cp", "mv", "upload"))
TIMEOUT = 600  # Client/helper safety bound, unrelated to cluster quotas.


def result_key(writer):
    return "file-operations/" + writer + ".json"


def recover_finished(service, workspace):
    """Recover abandoned responses without unpinning another client's transfer."""
    state = service.catalogue.read()
    for writer, record in state["writers"].items():
        op = record.get("file_operation")
        if record.get("workspace") != workspace or not op:
            continue
        if not op.get("client_lost") and record["expires"] >= time.time():
            continue
        completed = bool(service.objects.get(result_key(writer)))
        if not completed and op.get("native_id"):
            raw = service.core.get(
                f"/api/v1/-/{service.config['project']}/runs/{op['native_id']}"
            )
            completed = (raw.get("status") or {}).get("state") in (
                "COMPLETED",
                "STOPPED",
                "ERROR",
            )
        if not completed and op.get("host"):
            host = state.get("hosts", {}).get(op["host"], {})
            if host.get("native_id"):
                raw = service.core.get(
                    f"/api/v1/-/{service.config['project']}/runs/{host['native_id']}"
                )
                completed = (raw.get("status") or {}).get("state") in (
                    "COMPLETED",
                    "STOPPED",
                )
        if completed or (not op.get("started") and record["expires"] < time.time()):
            service.catalogue.finish(writer)
            service.objects.delete(result_key(writer))


def host_for(service, workspace):
    from slurm_atlas.hosts.sessions import private_directory

    state = service.catalogue.read()
    key = state["workspaces"][workspace].get("active_host")
    record = state.get("hosts", {}).get(key, {})
    if (
        record.get("state") == "READY"
        and not record.get("cancel")
        and record.get("owner") == authenticated_username(service.core)
        and record.get("transport") == "websocket"
        and (private_directory(key) / "identity.json").is_file()
    ):
        return key, record
    return None


def launch(service, request, host):
    """Once execution is attempted, never retry a mutation through another route."""
    writer = request["writer"]
    if host:
        from slurm_atlas.hosts.sessions import connection_files
        from slurm_atlas.ssh.transport import proxy_tunnel

        key, record = host
        with proxy_tunnel(
            service.core, service.config["project"], record["native_id"]
        ) as port:
            ssh, alias = connection_files(
                record,
                key,
                service.core,
                service.config["project"],
                address="127.0.0.1",
                port=port,
            )
            completed = subprocess.run(
                [
                    *ssh,
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=15",
                    alias,
                    "/opt/atlas-runtime/bin/python",
                    "-I",
                    "-",
                ],
                input=bundle.source(request).encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=TIMEOUT + 30,
            )
            if completed.returncode and not service.objects.get(result_key(writer)):
                raise AtlasError("Host file request failed before returning a result")
        return
    from slurm_atlas.jobs.resources import resolve
    from slurm_atlas.jobs.script import Request

    mapping = resolve(
        Request(cpus=1, memory=256 * 1024**2),
        service.core.profiles(),
        preferences=("cpu",),
    )
    state = service.catalogue.read()
    saved = state["workspaces"][request["workspace"]]
    image = state["images"][saved["image"]]
    reference = image["revisions"][image["current"]]["image"]
    print(
        "atlas: Opening a temporary CPU helper on the workspace volume...",
        file=sys.stderr,
    )
    run, _ = service.core.submit(
        service.config["project"],
        "atlas-file-" + writer,
        reference,
        bundle.source(request),
        [],
        mapping["profile"],
        mapping["resources"],
        shared_claim=request["storage"]["claim"],
    )
    service.catalogue.change(
        lambda s: s["writers"][writer]["file_operation"].update(native_id=run.id)
    )
    deadline = time.monotonic() + TIMEOUT
    try:
        while time.monotonic() < deadline:
            if service.objects.get(result_key(writer)):
                return
            run.refresh()
            if run.status.state in ("COMPLETED", "ERROR", "STOPPED"):
                if service.objects.get(result_key(writer)):
                    return
                raise AtlasError("File helper ended without a result")
            time.sleep(2)
        raise AtlasError("File helper timed out")
    finally:
        # A local polling timeout alone does not stop a native Core run.
        try:
            run.refresh()
            if run.status.state not in ("COMPLETED", "ERROR", "STOPPED"):
                service.core.stop(service.config["project"], run.id)
        except Exception:
            print(
                "atlas: Could not confirm helper cleanup; inspect native run " + run.id,
                file=sys.stderr,
            )


def operation(service, args):
    workspace = service.selected_workspace()
    recover_finished(service, workspace)
    saved = service.catalogue.read()["workspaces"][workspace]
    storage = saved["storage"]
    if not storage.get("verified"):
        raise AtlasError(
            "Shared volume is not verified; reconnect its host before using it"
        )
    from slurm_atlas.storage.session import require_volume

    require_volume(service.core, service.config["project"], storage)
    if args.file_command == "conflicts":
        if args.action == "list":
            return []  # Live POSIX writes do not create artifact merge variants.
        raise AtlasError(
            "Live files use normal filesystem writes; there are no artifact conflict variants"
        )
    if args.file_command == "tail" and args.follow:
        # Preserve the managed-job log stream rather than allocating a helper
        # indefinitely for a polling tail command.
        from slurm_atlas.jobs.io import follow
        from slurm_atlas.storage.paths import resolve_path

        cwd = current_directory(service.config["project"], saved["image"], workspace)
        path = resolve_path(args.path, cwd, {})
        matches = [
            (key, job)
            for key, job in service.jobs(history=False).items()
            if job.get("workspace") == workspace
            and path in job.get("output_paths", {}).values()
            and (not args.job or args.job == key)
        ]
        if not matches:
            raise AtlasError(
                "Live tail -f requires a managed job output; use tail without -f for other files"
            )
        return follow(
            service,
            max(matches, key=lambda pair: (pair[1].get("created", 0), pair[0]))[0],
            path,
        )
    host = host_for(service, workspace)
    writer, _ = service.catalogue.begin(
        workspace, "file-" + identity(), lease=TIMEOUT + 300
    )
    stop = threading.Event()

    def renew():
        while not stop.wait(60):
            try:
                service.catalogue.renew(writer, lease=TIMEOUT + 300)
            except Exception:
                return

    threading.Thread(target=renew, daemon=True).start()
    attempted = False
    try:

        def admit(state):
            current = state["workspaces"][workspace]
            owner = state.get("hosts", {}).get(current.get("active_host"), {})
            if (
                not current["storage"].get("verified")
                or owner.get("volume_releasing")
                or owner.get("state") == "DRAINING"
                or (owner.get("cancel") and owner.get("state") != "STOPPED")
            ):
                raise AtlasError(
                    "Workspace is draining or its volume is being released"
                )
            state["writers"][writer]["file_operation"] = {
                "command": args.file_command,
                "host": host[0] if host else None,
                "native_id": None,
                "created": time.time(),
                "mutation": args.file_command in MUTATIONS,
            }

        service.catalogue.change(admit)
        values = copy.copy(vars(args))
        values["cwd"] = current_directory(
            service.config["project"], saved["image"], workspace
        )
        if args.file_command == "upload":
            source = Path(args.source)
            if source.is_dir() and not source.is_symlink() and not args.recursive:
                raise AtlasError("Directory upload requires --recursive")
            with tempfile.TemporaryDirectory(prefix="atlas-upload-") as temporary:
                target = Path(temporary) / "entry"
                if source.is_symlink():
                    target.symlink_to(source.readlink())
                elif source.is_dir():
                    shutil.copytree(source, target, symlinks=True)
                else:
                    shutil.copy2(source, target)
                values["transfer"], busy = capture(
                    temporary, service.catalogue, writer, {}
                )
                if busy:
                    raise AtlasError("Source changed during upload; retry")
            # Local source paths must never be resolved as remote operands.
            values.pop("source", None)
        request = {
            "role": "files",
            "writer": writer,
            "workspace": workspace,
            "storage": storage,
            "arguments": values,
            "project": service.config["project"],
            "bucket": service.objects.bucket,
            "prefix": service.objects.prefix,
            "deadline": time.time() + TIMEOUT,
        }
        attempted = True
        launch(service, request, host)
        item = service.objects.get(result_key(writer))
        if not item:
            raise AtlasError("File request returned no acknowledgement")
        response = json.loads(item[0])
        if response.get("error"):
            raise AtlasError(response["error"])
        result = response["result"]
        if args.file_command in ("cd", "pwd"):
            path = result["directory"]
            if args.file_command == "cd":
                select_directory(
                    service.config["project"],
                    saved["image"],
                    workspace,
                    path,
                    saved["name"],
                )
            return {"path": display_path(path)}
        if "transfer" in result:
            from slurm_atlas.storage.file_commands import download

            transfer_args = copy.copy(args)
            transfer_args.source = "entry"
            if args.file_command == "download":
                return download(service, transfer_args, result["transfer"], {})
            with tempfile.TemporaryDirectory(prefix="atlas-read-") as temporary:
                transfer_args.destination = str(Path(temporary) / "content")
                transfer_args.force = False
                transfer_args.recursive = False
                download(service, transfer_args, result["transfer"], {})
                with Path(transfer_args.destination).open("rb") as content:
                    shutil.copyfileobj(content, sys.stdout.buffer)
            return None
        return (
            {"uploaded": args.destination} if args.file_command == "upload" else result
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise AtlasError(
            "File request outcome is uncertain; it was not retried. Operation " + writer
        ) from exc
    finally:
        stop.set()
        # Retain the activity pin after lost acknowledgement: volume release must
        # not race a process which may still be writing. The next request recovers
        # pins whose immutable result has arrived.
        if not attempted or service.objects.get(result_key(writer)):
            service.catalogue.finish(writer)
            service.objects.delete(result_key(writer))
        else:
            service.catalogue.change(
                lambda s: s["writers"][writer]["file_operation"].update(
                    client_lost=True
                )
            )


def run(settings):
    """Remote entry point; no SDK credentials are carried in the request."""
    import signal
    from slurm_atlas.jobs.runner import object_store
    from slurm_atlas.storage.shared import prepare
    from slurm_atlas.storage.catalogue import Catalogue
    from slurm_atlas.storage.volume_files import operate

    objects = object_store(settings)
    catalogue = Catalogue(objects)
    writer, workspace = settings["writer"], settings["workspace"]

    def expired(_signal, _frame):
        raise AtlasError("File operation exceeded its safety timeout")

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(max(1, int(settings["deadline"] - time.time())))
    response = None
    claimed = False
    try:

        def start(state):
            ref = catalogue.require_writer(state, writer)
            if ref.get("workspace") != workspace or not ref.get("file_operation"):
                raise AtlasError("File operation no longer admitted")
            if time.time() >= settings["deadline"]:
                raise AtlasError("File request expired before execution")
            op = ref["file_operation"]
            if op.get("started"):
                return False
            op["started"] = time.time()
            current = state["workspaces"][workspace]
            if not current["storage"].get("verified"):
                raise AtlasError("Shared volume admission is closed")
            if op["mutation"]:
                current["file_generation"] = current.get("file_generation", 0) + 1
                current["file_backup_required"] = True
            return True

        claimed = catalogue.change(start)
        if not claimed:
            return 1  # A duplicate must not publish a result for the active writer.
        root = prepare(settings["storage"], workspace)
        result = operate(
            root, SimpleNamespace(**settings["arguments"]), catalogue, writer
        )
        if settings["arguments"]["file_command"] in MUTATIONS:

            def checkpoint(state):
                current = state["workspaces"][workspace]
                owner = state.get("hosts", {}).get(current.get("active_host"), {})
                if owner.get("state") == "READY":
                    owner["backup_request"] = identity()
                    return False
                if owner and owner.get("state") != "STOPPED":
                    raise AtlasError(
                        "Files changed, but host state is uncertain; retain the volume until a complete backup"
                    )
                if current.get("file_backup_writer") not in (None, writer):
                    raise AtlasError(
                        "Files changed; another checkpoint is active. Retain the volume"
                    )
                current["file_backup_writer"] = writer
                return True

            if catalogue.change(checkpoint):
                from slurm_atlas.storage.live_backup import SharedBackup

                backup = SharedBackup(catalogue, workspace, root, writer)
                if not backup.save():
                    raise AtlasError(
                        "Files changed, but backup was incomplete; retain the volume"
                    )
        response = {"result": result}
    except (AtlasError, OSError, ValueError, KeyError) as exc:
        # OSError's path may contain user data; human messages go only to this
        # project's authenticated S3 scope, never CLI telemetry.
        if claimed:
            response = {"error": str(exc)}
    finally:
        signal.alarm(0)
        try:
            catalogue.change(
                lambda s: s["workspaces"][workspace].pop("file_backup_writer", None)
                if claimed
                and s["workspaces"][workspace].get("file_backup_writer") == writer
                else None
            )
        finally:
            if response is not None:
                objects.put(result_key(writer), encoded(response))
    return 0 if response and "result" in response else 1
