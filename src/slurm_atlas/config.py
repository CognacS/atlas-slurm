"""Machine-local selections only; all catalogue and workspace data is remote."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from .errors import AtlasError


def locate(start=None):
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
