"""Readable entry points for the existing UUID-backed workspace and user home.

Canonical directories never move. Relative symlinks are regenerated on the
mounted volume, and existing user files/links are never replaced to claim a name.
"""

import hashlib
import os
from pathlib import Path
import re
import stat

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.common.user_names import owner_display
from slurm_atlas.hosts.user_home import location, prepare


def readable_name(value, fallback):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip(".-")[:80] or fallback


def directory(parent, name, key):
    """Use a real directory, choosing a stable suffix when a file/link conflicts."""
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for label in (name, name + "-" + key[:8]):
            try:
                os.mkdir(label, mode=0o755, dir_fd=fd)
                return parent / label
            except FileExistsError:
                info = os.stat(label, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    return parent / label
    finally:
        os.close(fd)
    raise AtlasError("Readable path names are occupied; existing files were preserved")


def link(parent, name, target, key):
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    relative = os.path.relpath(target, parent)
    try:
        for label in (name, name + "-" + key[:8]):
            try:
                os.symlink(relative, label, dir_fd=fd, target_is_directory=True)
                return parent / label
            except FileExistsError:
                info = os.stat(label, dir_fd=fd, follow_symlinks=False)
                if (
                    stat.S_ISLNK(info.st_mode)
                    and os.readlink(label, dir_fd=fd) == relative
                ):
                    return parent / label
    finally:
        os.close(fd)
    raise AtlasError("Readable aliases are occupied; existing files were preserved")


def aliases(storage, image, workspace_name, owner):
    mount, root = Path(storage["mount"]), Path(storage["root"])
    if (
        mount.is_symlink()
        or root.is_symlink()
        or not root.resolve().is_relative_to(mount.resolve())
    ):
        raise AtlasError(
            "Readable aliases require the verified workspace inside its mount"
        )
    mount, root = mount.resolve(), root.resolve()
    canonical_home = prepare(root, location(root, owner))
    key = hashlib.sha256(owner.encode()).hexdigest()
    user = owner_display(owner) or "user"
    # Keep historical automatic workspace names in the catalogue, while giving
    # their filesystem entry point the readable authenticated account name.
    label = user if workspace_name == "user-" + key[:10] else workspace_name
    image_directory = directory(mount, readable_name(image, "image"), root.name)
    workspace = link(
        image_directory, readable_name(label, "workspace"), root, root.name
    )
    homes = directory(root, "home", root.name)
    home = link(homes, user, canonical_home, key)
    return workspace, workspace / home.relative_to(root)
