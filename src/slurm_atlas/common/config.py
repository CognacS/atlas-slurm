"""Machine-local selections only; all catalogue and workspace data is remote."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from slurm_atlas.common.errors import AtlasError


def locate(start=None):
    if start is None and os.environ.get("ATLAS_CONFIG_FILE"):
        selected = Path(os.environ["ATLAS_CONFIG_FILE"]).expanduser().resolve()
        if not selected.is_file():
            raise AtlasError(
                "ATLAS_CONFIG_FILE does not identify an existing configuration file"
            )
        return selected
    start = Path(start or Path.cwd()).resolve()
    for parent in (start, *start.parents):
        if (parent / ".atlas/config.json").is_file():
            return parent / ".atlas/config.json"
    raise AtlasError("Run atlas init in your project directory first")


def read(start=None):
    return json.loads(locate(start).read_text())


def write(data, path=None):
    path = Path(path) if path else locate()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".config-", text=True)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def select_image(name, revision=None):
    data = read()
    choices = data.setdefault("workspace_choices", {})
    if data.get("image"):
        choices[data["image"]] = data.get("workspace", "main")
    data.update(image=name, workspace=choices.get(name, "main"))
    if revision:
        data["revision"] = revision
    else:
        data.pop("revision", None)
    write(data)


def select_workspace(name):
    data = read()
    data["workspace"] = name
    if data.get("image"):
        data.setdefault("workspace_choices", {})[data["image"]] = name
    write(data)


def private_text(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise AtlasError("Refusing a symbolic-link credential/configuration path")
    descriptor = os.open(
        path,
        os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    if hasattr(os, "fchmod"):
        os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(value)


def remote_interface():
    """Provisioned host sessions expose the Slurm interface automatically.

    This is a presentation choice, not an authorization boundary. Ordinary
    installations, including ones without a selected project, remain local.
    """
    try:
        return bool(read().get("remote_host"))
    except AtlasError:
        return False
