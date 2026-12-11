"""Direct SSH transfers with staged, no-clobber publication.

SCP carries one private archive over the existing authenticated host connection.
The archive is validated before installation; S3 is used only for coordination
and completion receipts, never as an intermediate copy of transfer contents.
"""

from contextlib import contextmanager
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.filesystem import parent_descriptor
from slurm_atlas.storage.store import encoded
from slurm_atlas.storage.volume_files import install, normalize, stage_entry
from slurm_atlas.storage.catalogue import identity


def pack(source, destination):
    with tarfile.open(destination, "w", dereference=False) as archive:
        paths = [source]
        if source.is_dir() and not source.is_symlink():
            paths.extend(sorted(source.rglob("*")))
        for path in paths:
            # Hard links are serialized as independent files. This keeps the
            # receive-side format small and prevents link-target traversal.
            archive.inodes.clear()
            relative = path.relative_to(source).as_posix()
            archive.add(
                path,
                arcname="entry" if relative == "." else "entry/" + relative,
                recursive=False,
            )


def unpack(archive_path, destination):
    """Accept only our single-entry tree; never follow archive-created links."""
    seen, directories = set(), []
    with tarfile.open(archive_path, "r:") as archive:
        for entry in archive:
            path = PurePosixPath(entry.name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or not path.parts
                or path.parts[0] != "entry"
            ):
                raise AtlasError("Invalid transfer archive path")
            name = path.as_posix()
            if name in seen or not (entry.isfile() or entry.isdir() or entry.issym()):
                raise AtlasError("Unsupported or duplicate transfer archive entry")
            seen.add(name)
            with parent_descriptor(destination, name) as (parent, leaf):
                if entry.isdir():
                    os.mkdir(leaf, mode=0o700, dir_fd=parent)
                    directories.append((name, entry.mode & 0o777, entry.mtime))
                elif entry.issym():
                    os.symlink(entry.linkname, leaf, dir_fd=parent)
                else:
                    fd = os.open(
                        leaf,
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                        entry.mode & 0o777,
                        dir_fd=parent,
                    )
                    with (
                        os.fdopen(fd, "wb") as output,
                        archive.extractfile(entry) as source,
                    ):
                        shutil.copyfileobj(source, output, length=1024 * 1024)
                    os.utime(
                        leaf,
                        (entry.mtime, entry.mtime),
                        dir_fd=parent,
                        follow_symlinks=False,
                    )
    if "entry" not in seen:
        raise AtlasError("Empty transfer archive")
    for name, mode, mtime in reversed(directories):
        with parent_descriptor(destination, name) as (parent, leaf):
            os.chmod(leaf, mode, dir_fd=parent, follow_symlinks=False)
            os.utime(leaf, (mtime, mtime), dir_fd=parent, follow_symlinks=False)
    return destination / "entry"


def snapshot(source, destination, recursive, *, root=None):
    source = Path(source).absolute()
    # Remote reads must stay rooted at the workspace even if a parent is
    # replaced by a symlink after path validation. Local operands keep their
    # existing behavior, including a user-selected parent outside the workspace.
    root = source.parent if root is None else Path(root).absolute()
    relative = source.relative_to(root).as_posix()
    with parent_descriptor(root, relative) as (parent, name):
        if (
            stat.S_ISDIR(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
            and not recursive
        ):
            raise AtlasError("Directory transfer requires -r/--recursive")
        stage_entry(parent, name, destination)


def remote_path(root, value, host):
    """Translate only the recorded managed home alias; never follow its link."""
    from slurm_atlas.hosts.user_home import location

    home, workspace = host.get("home_path"), host.get("workspace_path")
    if not home or not workspace:
        return normalize(root, value, ".")
    try:
        alias = PurePosixPath(home).relative_to(PurePosixPath(workspace))
    except ValueError:
        raise AtlasError("Managed home must be inside its workspace") from None
    if not alias.parts or ".." in alias.parts:
        raise AtlasError("Invalid managed home alias")
    canonical = Path(location(root, host["owner"]))
    canonical_name = canonical.relative_to(root).as_posix()
    path = PurePosixPath(value)
    parts = path.parts[1:] if path.is_absolute() else path.parts
    if alias.as_posix() == canonical_name or parts[: len(alias.parts)] != alias.parts:
        return normalize(root, value, ".")
    normalize(root, alias.as_posix(), ".")
    try:
        with parent_descriptor(root, alias.as_posix()) as (parent, leaf):
            target = os.readlink(leaf, dir_fd=parent)
    except OSError:
        raise AtlasError(
            "Managed home alias is no longer a valid symbolic link"
        ) from None
    expected = os.path.relpath(canonical, Path(root) / alias.parent)
    if target != expected:
        raise AtlasError(
            "Managed home alias does not match this account's workspace home"
        )
    # Operate on the independently derived canonical path. Following the alias
    # would let a concurrent link replacement redirect the transfer.
    return normalize(root, "/".join((canonical_name, *parts[len(alias.parts) :])), ".")


def remote(request):
    """Fixed remote operations; ownership and storage are rechecked each time."""
    import pwd
    from slurm_atlas.backend.core import Core, authenticated_username
    from slurm_atlas.jobs.service import Service
    from slurm_atlas.storage.shared import prepare
    from slurm_atlas.storage.live_files import result_key

    service = Service(Core(), request["choices"])
    state = service.catalogue.read()
    key, writer = request["host"], request["writer"]
    host = state.get("hosts", {}).get(key, {})
    ref = service.catalogue.require_writer(state, writer)
    if (
        host.get("owner") != authenticated_username(service.core)
        or host.get("state") != "READY"
        or host.get("cancel")
    ):
        raise AtlasError("A ready owned host is required; run atlas host start")
    workspace = host["workspace"]
    if (
        ref.get("workspace") != workspace
        or ref.get("file_operation", {}).get("host") != key
    ):
        raise AtlasError("Transfer does not match the admitted host workspace")
    saved = state["workspaces"][workspace]
    if not saved["storage"].get("verified"):
        raise AtlasError("Workspace storage is not verified")
    root = prepare(saved["storage"], workspace)
    private = (
        Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/share/slurm-atlas-transfers"
    )
    if private.is_symlink():
        raise AtlasError("Invalid transfer staging directory")
    private.mkdir(parents=True, mode=0o700, exist_ok=True)
    folder = private / writer
    archive = folder / "content.tar"
    action = request["action"]
    if action == "prepare":
        folder.mkdir(mode=0o700)
        if request["direction"] == "download":
            source = remote_path(root, request["source"], host)
            if source == ".":
                raise AtlasError(
                    "Select a file or subdirectory, not the workspace identity root"
                )
            snapshot(root / source, folder / "entry", request["recursive"], root=root)
            pack(folder / "entry", archive)
        return {"archive": str(archive)}
    if action == "commit":
        # Claim exactly once before touching live files. Lost acknowledgements
        # are resolved through the immutable receipt, never by replaying writes.
        def claim(current):
            operation = service.catalogue.require_writer(current, writer)[
                "file_operation"
            ]
            if operation.get("started"):
                raise AtlasError(
                    "Transfer already started; inspect its completion receipt"
                )
            operation["started"] = time.time()
            current["workspaces"][workspace]["file_generation"] = (
                current["workspaces"][workspace].get("file_generation", 0) + 1
            )
            current["workspaces"][workspace]["file_backup_required"] = True

        service.catalogue.change(claim)
        try:
            target = remote_path(root, request["destination"], host)
            if target == ".":
                raise AtlasError("Cannot replace the workspace root")
            extracted = folder / "extracted"
            extracted.mkdir(mode=0o700)
            entry = unpack(archive, extracted)
            install(root, target, entry, request["force"], request["recursive"])
            result = {"uploaded": request["destination"]}
            service.catalogue.change(
                lambda current: current["hosts"][key].update(backup_request=identity())
            )
        except Exception as exc:
            service.objects.put(
                result_key(writer),
                encoded(
                    {
                        "error": str(exc)
                        if isinstance(exc, AtlasError)
                        else type(exc).__name__
                    }
                ),
            )
            raise
        service.objects.put(result_key(writer), encoded({"result": result}))
        return result
    if action == "cleanup":
        shutil.rmtree(folder, ignore_errors=False)
        return {"cleaned": True}
    raise AtlasError("Unsupported transfer operation")


@contextmanager
def lease(catalogue, writer):
    stop = threading.Event()

    def renew():
        while not stop.wait(60):
            try:
                catalogue.renew(writer)
            except Exception:
                return

    worker = threading.Thread(target=renew, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=1)


def command(args, core, choices):
    from slurm_atlas.hosts.sessions import lookup, connection_files
    from slurm_atlas.ssh.transport import proxy_tunnel
    from slurm_atlas.hosts.control import call
    from slurm_atlas.storage.live_files import result_key, recover_finished

    service, key, host = lookup(args, core, choices)
    if (
        host.get("state") != "READY"
        or host.get("cancel")
        or host.get("transport") != "websocket"
    ):
        raise AtlasError("A ready usable host is required; run atlas host start")
    workspace = host["workspace"]
    recover_finished(service, workspace)
    writer, _ = service.catalogue.begin(workspace, "file-" + identity())
    request = {
        "choices": {"project": choices["project"]},
        "host": key,
        "writer": writer,
        "direction": args.action,
        "source": args.source,
        "destination": args.destination,
        "recursive": args.recursive,
        "force": args.force,
    }
    attempted = False
    prepared = False

    def rpc(action):
        return call(
            core,
            choices["project"],
            key,
            host,
            "transfer",
            {**request, "action": action},
            timeout=1800,
        )

    try:

        def admit(state):
            current = state["hosts"][key]
            if (
                current.get("state") != "READY"
                or current.get("cancel")
                or current.get("volume_releasing")
            ):
                raise AtlasError("Host is draining or its volume is being released")
            service.catalogue.require_writer(state, writer)["file_operation"] = {
                "command": args.action,
                "host": key,
                "native_id": None,
                "created": time.time(),
                "mutation": args.action == "upload",
            }

        service.catalogue.change(admit)
        with (
            lease(service.catalogue, writer),
            tempfile.TemporaryDirectory(prefix="atlas-transfer-") as temporary,
        ):
            staging = Path(temporary)
            archive = staging / "content.tar"
            if args.action == "upload":
                snapshot(Path(args.source), staging / "entry", args.recursive)
                pack(staging / "entry", archive)
            else:
                destination = Path(args.destination).absolute()
                if os.path.lexists(destination) and not args.force:
                    raise AtlasError("Destination exists; use --force")
            remote_archive = rpc("prepare")["archive"]
            prepared = True
            # The remote stage is a private generated path, never a user-supplied
            # shell operand. SCP's own overwrite behavior cannot touch live data.
            if not remote_archive.endswith("/" + writer + "/content.tar") or any(
                c
                not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-"
                for c in remote_archive
            ):
                raise AtlasError("Invalid remote transfer staging path")
            with proxy_tunnel(core, choices["project"], host["native_id"]) as port:
                ssh, alias = connection_files(
                    host, key, core, choices["project"], address="127.0.0.1", port=port
                )
                operands = [str(archive), alias + ":" + remote_archive]
                if args.action == "download":
                    operands.reverse()
                completed = subprocess.run(
                    ["scp", "-q", *ssh[1:], *operands], timeout=1800
                )
                if completed.returncode:
                    raise AtlasError(
                        "SSH transfer failed; the live destination was not installed"
                    )
            if args.action == "upload":
                attempted = True
                return rpc("commit")
            entry = unpack(archive, staging)
            install(
                destination.parent, destination.name, entry, args.force, args.recursive
            )
            return {"downloaded": str(destination)}
    finally:
        receipt = service.objects.get(result_key(writer)) if attempted else None
        if not attempted or receipt:
            if prepared:
                try:
                    rpc("cleanup")
                except Exception:
                    pass  # Staging cleanup must not conceal a completed transfer.
            service.catalogue.finish(writer)
        else:
            service.catalogue.change(
                lambda state: state["writers"][writer]["file_operation"].update(
                    client_lost=True
                )
            )
