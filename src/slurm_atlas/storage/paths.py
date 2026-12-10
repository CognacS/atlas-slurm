"""Local virtual-directory choices; remote paths never change host cwd."""

import posixpath

import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError


def current_directory(project, image, workspace):
    entry = (
        config.read()
        .get("file_directories", {})
        .get(project, {})
        .get(image, {})
        .get(workspace, {})
    )
    return entry.get("path", ".") if isinstance(entry, dict) else entry


def select_directory(project, image, workspace, path, workspace_name):
    choices = config.read()
    choices.setdefault("file_directories", {}).setdefault(project, {}).setdefault(
        image, {}
    )[workspace] = {"path": path, "name": workspace_name}
    config.write(choices)


def prompt_directory(choices):
    # This is a local hint; file operations validate the actual workspace ID
    # and published directory before using it. No network request per prompt.
    records = (
        choices.get("file_directories", {})
        .get(choices.get("project"), {})
        .get(choices.get("image"), {})
    )
    for record in reversed(list(records.values())):
        if isinstance(record, dict) and record.get("name") == choices.get(
            "workspace", "main"
        ):
            return display_path(record["path"])
    return "/"


def resolve_path(value, cwd, files):
    """Lexical workspace-rooted resolution, refusing symlink/file traversal."""
    if not value or "\x00" in value:
        raise AtlasError("Specify a valid workspace path")
    parts = [] if value.startswith("/") else ([] if cwd == "." else cwd.split("/"))
    components = value.split("/")
    for index, part in enumerate(components):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
        entry = files.get("/".join(parts))
        if (
            entry
            and entry["type"] != "directory"
            and any(p for p in components[index + 1 :])
        ):
            raise AtlasError("Cannot traverse a file or symbolic link")
    return "/".join(parts) or "."


def require_directory(path, files, conflicts):
    if path == ".":
        return
    if files.get(path, {}).get("type") != "directory":
        raise AtlasError(
            "Not a saved directory; use file cd / to return to the workspace root"
        )
    if any(
        path == conflict or path.startswith(conflict + "/") for conflict in conflicts
    ):
        raise AtlasError("Directory has an unresolved conflict")


def display_path(path):
    return "/" if path == "." else "/" + path


def relative_path(path, cwd):
    return posixpath.relpath(path, cwd)


def resolve_arguments(args, cwd, files, conflicts):
    """Normalize remote operands only; host upload/download paths stay local."""
    operands = {
        "ls": ("path",),
        "tree": ("path",),
        "stat": ("path",),
        "cat": ("path",),
        "tail": ("path",),
        "head": ("path",),
        "find": ("path",),
        "du": ("path",),
        "mkdir": ("path",),
        "rm": ("path",),
        "conflicts": ("path",),
        "upload": ("destination",),
        "download": ("source",),
        "cp": ("source", "destination"),
        "mv": ("source", "destination"),
    }.get(args.file_command, ())
    for operand in operands:
        value = getattr(args, operand, None)
        if value is not None:
            if not value.startswith("/"):
                require_directory(cwd, files, conflicts)
            setattr(args, operand, resolve_path(value, cwd, files))
