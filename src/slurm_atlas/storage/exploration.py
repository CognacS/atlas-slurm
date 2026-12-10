"""Metadata-only workspace exploration; no blob downloads or job reconciliation."""

import fnmatch
from pathlib import PurePosixPath

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.paths import relative_path


def explore(args, path, cwd, files, conflicts):
    if path != "." and path not in files:
        raise AtlasError("Saved path does not exist")
    selected = {
        name: entry
        for name, entry in files.items()
        if path == "." or name == path or name.startswith(path + "/")
    }
    if args.file_command == "find":
        if path == ".":
            selected["."] = {"type": "directory"}
        kind = {"f": "file", "d": "directory", "l": "symlink"}.get(args.type)
        return [
            {
                "path": relative_path(name, cwd),
                "type": entry["type"],
                "conflict": any(
                    name == c or name.startswith(c + "/") for c in conflicts
                ),
            }
            for name, entry in sorted(selected.items())
            if (kind is None or entry["type"] == kind)
            and fnmatch.fnmatchcase(PurePosixPath(name).name or ".", args.name)
        ]
    totals = {
        name: 0 for name, entry in selected.items() if entry["type"] == "directory"
    }
    totals[path] = 0
    for name, entry in selected.items():
        if entry["type"] != "file":
            continue  # Logical regular-file bytes, not filesystem allocation.
        size = entry.get("size", 0)
        for parent in map(str, PurePosixPath(name).parents):
            if parent in totals:
                totals[parent] += size
        if name == path:
            totals[path] += size
    if args.summarize:
        totals = {path: totals[path]}
    return [
        {"path": relative_path(name, cwd), "bytes": total}
        for name, total in sorted(totals.items())
    ]
