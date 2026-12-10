"""Stable content capture and restoration without following symlink destinations."""

from __future__ import annotations

import errno
import hashlib
from contextlib import contextmanager
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.catalogue import path_name


def safe_path(root, relative):
    relative = path_name(relative)
    root = Path(root).resolve()
    target = root / relative
    # Parents must be actual directories, never links, even links within the root.
    for parent in list(target.parents)[:-1]:
        if parent == root:
            break
        if parent.is_symlink():
            raise AtlasError(
                f"Symlink parent is not a valid write destination: {relative}"
            )
    if not target.parent.resolve().is_relative_to(root):
        raise AtlasError("Write escapes workspace")
    return target


@contextmanager
def parent_descriptor(root, relative):
    relative = path_name(relative)
    fd = os.open(Path(root).resolve(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in PurePosixPath(relative).parts[:-1]:
            child = os.open(
                part,
                os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=fd,
            )
            os.close(fd)
            fd = child
        yield fd, PurePosixPath(relative).name
    finally:
        os.close(fd)


def open_destination(root, relative, flags, mode=0o600):
    with parent_descriptor(root, relative) as (parent, name):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), mode, dir_fd=parent)


def stamp(info):
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class ChangingFile(Exception):
    pass


def fingerprint(path, staged=None):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError as exc:
        raise ChangingFile() from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ChangingFile() from exc
        raise AtlasError(f"Cannot read {path.name}: {exc.strerror}") from exc
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(source.fileno())
            target = staged.open("wb") if staged else None
            try:
                while True:
                    try:
                        chunk = source.read(1024 * 1024)
                    except OSError as exc:
                        raise AtlasError("Cannot read workspace content") from exc
                    if not chunk:
                        break
                    digest.update(chunk)
                    if target:
                        target.write(chunk)
                after = os.fstat(source.fileno())
            finally:
                if target:
                    target.close()
        if stamp(before) != stamp(after) or stamp(after) != stamp(path.lstat()):
            raise ChangingFile()
    except FileNotFoundError as exc:
        raise ChangingFile() from exc
    except OSError as exc:
        raise AtlasError(
            "Cannot stage workspace content: " + str(exc.strerror)
        ) from exc
    return digest.hexdigest(), after


def capture(root, catalogue, writer, previous, *, exclude=(), exclude_prefixes=()):
    root = Path(root)
    entries = {}
    busy = []
    pins = catalogue.pin_existing(
        writer, {e["hash"] for e in previous.values() if "hash" in e}
    )

    def walk_error(exc):
        raise AtlasError(
            "Cannot scan workspace directory: " + str(exc.strerror)
        ) from exc

    with tempfile.TemporaryDirectory(prefix="atlas-capture-") as temporary:
        for directory, dirs, names in os.walk(
            root, followlinks=False, onerror=walk_error
        ):
            for name in sorted(dirs + names):
                path = Path(directory) / name
                relative = path.relative_to(root).as_posix()
                if relative in exclude or any(
                    part.startswith(exclude_prefixes) for part in Path(relative).parts
                ):
                    if name in dirs:
                        dirs.remove(name)
                    continue
                try:
                    info = path.lstat()
                    entry = {
                        "mode": stat.S_IMODE(info.st_mode) & 0o777,
                        "mtime_ns": info.st_mtime_ns,
                    }
                    if stat.S_ISLNK(info.st_mode):
                        entry.update(type="symlink", target=os.readlink(path))
                    elif stat.S_ISDIR(info.st_mode):
                        entry.update(type="directory")
                    elif stat.S_ISREG(info.st_mode):
                        old = previous.get(relative, {})
                        staged = Path(temporary) / "content"
                        blob = None
                        if old.get("hash") in pins:
                            content_hash, after = fingerprint(path)
                            if content_hash == old["hash"]:
                                blob = pins[content_hash]
                        if blob is None:
                            content_hash, after = fingerprint(path, staged)
                            try:
                                blob = catalogue.blob(writer, content_hash, staged)
                            finally:
                                staged.unlink(missing_ok=True)
                        entry.update(
                            type="file",
                            size=after.st_size,
                            hash=content_hash,
                            blob=blob,
                        )
                    else:
                        raise AtlasError("Unsupported special file: " + relative)
                    entries[relative] = entry
                except (FileNotFoundError, ChangingFile):
                    busy.append(relative)
                    if relative in previous:
                        old = dict(previous[relative])
                        if "hash" in old:
                            if old["hash"] not in pins:
                                raise AtlasError(
                                    "Cannot retain unpinned content of changing file: "
                                    + relative
                                )
                            old["blob"] = pins[old["hash"]]
                        entries[relative] = old
    return entries, busy


def restore(root, manifest, objects, interrupted=lambda: False):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise AtlasError(
            "Restore destination must be empty; image files should live outside the workspace"
        )
    files = manifest["files"]
    for name, entry in sorted(
        files.items(), key=lambda x: (len(Path(x[0]).parts), x[0])
    ):
        if interrupted():
            raise AtlasError(
                "Restoration interrupted; partial tree will not be published"
            )
        target = safe_path(root, name)
        if entry["type"] == "directory":
            with parent_descriptor(root, name) as (parent, leaf):
                os.mkdir(leaf, dir_fd=parent)
        elif entry["type"] == "symlink":
            with parent_descriptor(root, name) as (parent, leaf):
                os.symlink(entry["target"], leaf, dir_fd=parent)
        elif entry["type"] == "file":
            fd = open_destination(root, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(fd, "wb") as stream:
                if hasattr(objects, "download"):
                    objects.download(entry["blob"], stream)
                else:
                    item = objects.get(entry["blob"])
                    if item is None:
                        raise AtlasError("Missing content object")
                    stream.write(item[0])
            digest = hashlib.sha256()
            with os.fdopen(open_destination(root, name, os.O_RDONLY), "rb") as source:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
            if digest.hexdigest() != entry["hash"]:
                raise AtlasError(f"Content integrity check failed: {name}")
        else:
            raise AtlasError("Unknown manifest entry type")
    # Permissions/times last: read-only directories must not block child restoration.
    for name, entry in sorted(
        files.items(), key=lambda x: len(Path(x[0]).parts), reverse=True
    ):
        target = safe_path(root, name)
        if entry["type"] != "symlink":
            os.chmod(target, entry["mode"] & 0o777)
        os.utime(
            target, ns=(entry["mtime_ns"], entry["mtime_ns"]), follow_symlinks=False
        )
