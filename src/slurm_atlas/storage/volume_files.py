"""Workspace-rooted file operations, shared by SSH hosts and temporary helpers.

Directory descriptors keep a concurrent symlink replacement from redirecting an
operation outside the workspace. Symlinks may be listed/copied, never traversed.
"""

from contextlib import contextmanager
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.paths import resolve_path, relative_path
from slurm_atlas.storage.filesystem import parent_descriptor, stamp, capture, restore
from slurm_atlas.storage.live_backup import MARKER
from slurm_atlas.storage.catalogue import identity


@contextmanager
def directory(root, path="."):
    if path == ".":
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    else:
        with parent_descriptor(root, path) as (parent, name):
            fd = os.open(
                name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
    try:
        yield fd
    finally:
        os.close(fd)


def normalize(root, value, cwd, missing=False):
    """Check every traversed component, including ones preceding '..'."""
    if not value or "\0" in value:
        raise AtlasError("Specify a valid workspace path")
    parts = [] if value.startswith("/") or cwd == "." else cwd.split("/")
    if not value.startswith("/"):
        with directory(root, cwd):
            pass
    components = value.split("/")
    for index, part in enumerate(components):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
        if parts[0] == MARKER or part.startswith(
            (".atlas-transfer-", ".atlas-backup-")
        ):
            raise AtlasError("The workspace identity marker is reserved")
        if any(components[index + 1 :]):
            try:
                with directory(root, "/".join(parts)):
                    pass
            except FileNotFoundError:
                if not missing:
                    raise
    return resolve_path(value, cwd, {})


def entry_at(parent, name):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    result = {
        "mode": stat.S_IMODE(info.st_mode) & 0o777,
        "mtime_ns": info.st_mtime_ns,
        "size": info.st_size,
    }
    if stat.S_ISDIR(info.st_mode):
        result["type"] = "directory"
    elif stat.S_ISREG(info.st_mode):
        result["type"] = "file"
    elif stat.S_ISLNK(info.st_mode):
        result.update(type="symlink", target=os.readlink(name, dir_fd=parent))
    else:
        raise AtlasError("Unsupported special file")
    return result


def metadata(root, path, recursive=False):
    entries = {}
    if path != ".":
        with parent_descriptor(root, path) as (parent, name):
            entries[path] = entry_at(parent, name)
        if entries[path]["type"] != "directory":
            return entries

    def walk(fd, prefix):
        for name in sorted(os.listdir(fd)):
            if not prefix and name == MARKER:
                continue
            relative = prefix + "/" + name if prefix else name
            entry = entry_at(fd, name)
            entries[relative] = entry
            if recursive and entry["type"] == "directory":
                child = os.open(
                    name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                try:
                    walk(child, relative)
                finally:
                    os.close(child)

    with directory(root, path) as fd:
        walk(fd, "" if path == "." else path)
    return entries


def stage_entry(parent, name, destination):
    """Copy a stable tree into private staging without following source links."""
    entry = entry_at(parent, name)
    if entry["type"] == "symlink":
        destination.symlink_to(entry["target"])
        return
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if entry["type"] == "directory":
        flags |= os.O_DIRECTORY
    fd = os.open(name, flags, dir_fd=parent)
    try:
        before = os.fstat(fd)
        if entry["type"] == "directory":
            if not stat.S_ISDIR(before.st_mode):
                raise AtlasError("Source changed during copy")
            destination.mkdir()
            for child in sorted(os.listdir(fd)):
                if child == MARKER:
                    raise AtlasError("Cannot transfer the workspace identity marker")
                stage_entry(fd, child, destination / child)
        else:
            if not stat.S_ISREG(before.st_mode):
                raise AtlasError("Source changed during copy")
            with (
                os.fdopen(os.dup(fd), "rb") as source,
                destination.open("xb") as output,
            ):
                shutil.copyfileobj(source, output, length=1024 * 1024)
        if stamp(before) != stamp(os.fstat(fd)) or stamp(before) != stamp(
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        ):
            raise AtlasError(
                "Source changed during copy; destination was not installed"
            )
        destination.chmod(entry["mode"])
        os.utime(destination, ns=(entry["mtime_ns"], entry["mtime_ns"]))
    finally:
        os.close(fd)


def remove_at(parent, name):
    entry = entry_at(parent, name)
    if entry["type"] == "directory":
        if not shutil.rmtree.avoids_symlink_attacks:
            raise AtlasError("Safe recursive deletion is unavailable on this platform")
        shutil.rmtree(name, dir_fd=parent)
    else:
        os.unlink(name, dir_fd=parent)


def copy_into(staged, parent, name):
    """Install private staged bytes using only the held destination descriptor."""
    if staged.is_symlink():
        os.symlink(os.readlink(staged), name, dir_fd=parent)
        return
    info = staged.stat()
    if staged.is_dir():
        os.mkdir(name, mode=0o700, dir_fd=parent)
        child = os.open(
            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
        )
        try:
            for source in staged.iterdir():
                copy_into(source, child, source.name)
            os.fchmod(child, stat.S_IMODE(info.st_mode) & 0o777)
        finally:
            os.close(child)
    else:
        fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            stat.S_IMODE(info.st_mode) & 0o777,
            dir_fd=parent,
        )
        with os.fdopen(fd, "wb") as destination, staged.open("rb") as source:
            shutil.copyfileobj(source, destination, length=1024 * 1024)
    os.utime(
        name,
        ns=(info.st_mtime_ns, info.st_mtime_ns),
        dir_fd=parent,
        follow_symlinks=False,
    )


def install(root, target, staged, force, recursive):
    """Keep old content until verified data is installed on the actual volume.

    Regular files and links are published with an atomic no-clobber hard link.
    Some CephFS deployments reject renameat2(RENAME_NOREPLACE). Directories use
    exclusive mkdir instead; interrupted directory copies may leave a partial
    destination, while a replaced original remains available in its backup.
    """
    with parent_descriptor(root, target) as (parent, name):
        try:
            existing = entry_at(parent, name)
        except FileNotFoundError:
            existing = None
        if existing and not force:
            raise AtlasError("Destination exists; use --force")
        if existing and existing["type"] == "directory" and not recursive:
            raise AtlasError("Replacing a directory requires --recursive")
        pending, backup = ".atlas-transfer-" + identity(), ".atlas-backup-" + identity()
        moved = False
        try:
            is_directory = staged.is_dir() and not staged.is_symlink()
            if not is_directory:
                copy_into(staged, parent, pending)
            if existing:
                os.rename(name, backup, src_dir_fd=parent, dst_dir_fd=parent)
                moved = True
            if is_directory:
                copy_into(staged, parent, name)
            else:
                os.link(
                    pending,
                    name,
                    src_dir_fd=parent,
                    dst_dir_fd=parent,
                    follow_symlinks=False,
                )
            if moved:
                remove_at(parent, backup)
        except BaseException as exc:
            if moved:
                raise AtlasError(
                    "Transfer failed; original destination retained as " + backup
                ) from exc
            raise
        finally:
            try:
                remove_at(parent, pending)
            except FileNotFoundError:
                pass


def operate(root, args, catalogue, writer):
    """Return the existing file-command result schema or a pinned transfer tree."""
    command, cwd = args.file_command, args.cwd
    path = None
    if command not in ("cp", "mv", "upload", "download"):
        path = normalize(
            root,
            getattr(args, "path", "."),
            cwd,
            missing=command == "mkdir" and args.recursive,
        )
    if command in ("cd", "pwd"):
        if command == "pwd":
            path = cwd
        with directory(root, path):
            pass
        return {"directory": path}
    if command == "mkdir":
        if path == ".":
            return {}
        components = PurePosixPath(path).parts
        for index in range(
            1 if args.recursive else len(components), len(components) + 1
        ):
            current = "/".join(components[:index])
            with parent_descriptor(root, current) as (parent, name):
                try:
                    os.mkdir(name, dir_fd=parent)
                except FileExistsError:
                    with directory(root, current):
                        pass
        return {}
    if command == "rm":
        if path == ".":
            raise AtlasError("Cannot remove the workspace root")
        with parent_descriptor(root, path) as (parent, name):
            if entry_at(parent, name)["type"] == "directory" and not args.recursive:
                raise AtlasError("Directory removal requires --recursive")
            remove_at(parent, name)
        return {}
    if command in ("ls", "tree", "stat", "find", "du"):
        if command == "stat":
            if path == ".":
                with directory(root) as fd:
                    entry = entry_at(fd, ".")
            else:
                with parent_descriptor(root, path) as (parent, name):
                    entry = entry_at(parent, name)
            return {
                **entry,
                "path": relative_path(path, cwd),
                "conflict": False,
            }
        files = metadata(root, path, command in ("tree", "find", "du"))
        if command in ("find", "du"):
            from slurm_atlas.storage.exploration import explore

            return explore(args, path, cwd, files, {})
        return [
            {
                **entry,
                "path": relative_path(name, cwd),
                "conflict": False,
                "depth": len(PurePosixPath(name).parts)
                - (0 if path == "." else len(PurePosixPath(path).parts)),
            }
            for name, entry in sorted(files.items())
            if command == "tree" or name != path or entry["type"] != "directory"
        ]
    if command in ("cp", "mv", "upload", "download", "cat", "tail"):
        with tempfile.TemporaryDirectory(prefix="atlas-file-") as temporary:
            stage = Path(temporary)
            source = (
                None
                if command == "upload"
                else normalize(
                    root, getattr(args, "source", getattr(args, "path", ".")), cwd
                )
            )
            target = (
                normalize(root, args.destination, cwd)
                if command in ("cp", "mv", "upload")
                else None
            )
            if source == "." and command != "upload":
                raise AtlasError(
                    "Transfer a child directory instead of the workspace root"
                )
            if target == ".":
                raise AtlasError("Cannot replace the workspace root")
            if command in ("cp", "mv") and (
                target == source
                or target.startswith(source + "/")
                or source.startswith(target + "/")
            ):
                raise AtlasError("Source and destination cannot overlap")
            if command == "upload":
                restore(stage / "input", {"files": args.transfer}, catalogue.objects)
                item = stage / "input" / "entry"
            else:
                with parent_descriptor(root, source) as (parent, name):
                    entry = entry_at(parent, name)
                    if command in ("cat", "tail") and entry["type"] != "file":
                        raise AtlasError("Not a regular file")
                    if entry["type"] == "directory" and not args.recursive:
                        raise AtlasError("Directory operation requires --recursive")
                    item = stage / "entry"
                    stage_entry(parent, name, item)
            if command == "tail":
                from collections import deque

                if args.lines < 0:
                    raise AtlasError("Line count must not be negative")
                with item.open("rb") as content:
                    last = deque(content, maxlen=args.lines)
                item.write_bytes(b"".join(last))
            if command in ("cp", "mv", "upload"):
                install(root, target, item, args.force, args.recursive)
                if command == "mv":
                    with parent_descriptor(root, source) as (parent, name):
                        remove_at(parent, name)
                return {}
            files, busy = capture(stage, catalogue, writer, {})
            if busy:
                raise AtlasError("Source changed during transfer; retry")
            return {"transfer": files}
    raise AtlasError("This operation is not available on live shared files")
