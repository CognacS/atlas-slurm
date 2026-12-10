"""File command application operations over published workspace state."""

import copy
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import time
import threading
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.filesystem import capture
from slurm_atlas.storage.catalogue import conflicts_with_tree, identity, path_name
from slurm_atlas.jobs.io import follow
from slurm_atlas.storage.paths import (
    current_directory,
    select_directory,
    resolve_path,
    require_directory,
    display_path,
    relative_path,
    resolve_arguments,
)


def check_conflict(path, conflicts):
    if any(
        path == c or path.startswith(c + "/") or c.startswith(path + "/")
        for c in conflicts
    ):
        raise AtlasError(
            "Path has unresolved conflicts; use atlas file conflicts resolve"
        )


def file_operation(s, a):
    if getattr(a, "job", None):
        from slurm_atlas.jobs.ids import service_id

        a = copy.copy(a)
        a.job = service_id(s, a.job)
    workspace = s.selected_workspace()
    saved = s.catalogue.read()["workspaces"][workspace]
    if (saved.get("storage") or {}).get(
        "kind"
    ) == "shared" and a.file_command != "snapshots":
        from slurm_atlas.storage.live_files import operation

        return operation(s, a)
    # Pin a coherent generation while transferring bytes, so concurrent cleanup
    # cannot reclaim a file between manifest lookup and download.
    if a.file_command in ("cat", "download", "tail"):
        ws = s.selected_workspace()
        writer, head = s.catalogue.begin(ws)
        stop = threading.Event()

        def renew():
            while not stop.wait(60):
                try:
                    s.catalogue.renew(writer)
                except Exception:
                    return

        threading.Thread(target=renew, daemon=True).start()
        try:
            return _file_operation(s, a, head)
        finally:
            stop.set()
            s.catalogue.finish(writer)
    return _file_operation(s, a)


def _file_operation(s, a, pinned_head=None):
    if a.file_command == "snapshots":
        s.reconcile()
    ws = s.selected_workspace()
    w = s.catalogue.read()["workspaces"][ws]
    metadata_only = a.file_command == "snapshots" and a.action in (
        "list",
        "configure",
        "cleanup",
    )
    if (w.get("storage") or {}).get("kind") == "shared" and not metadata_only:
        raise AtlasError(
            "This workspace uses live shared storage; browse it on the remote host. Artifact file commands do not show live shared files."
        )
    m = s.catalogue.manifest(pinned_head or w["head"])
    files = m["files"]
    cmd = a.file_command
    cwd = current_directory(s.config["project"], w["image"], ws)
    a = copy.copy(a)
    if cmd == "cd":
        path = resolve_path(a.path, cwd, files)
        require_directory(path, files, m["conflicts"])
        select_directory(s.config["project"], w["image"], ws, path, w["name"])
        return {"path": display_path(path)}
    if cmd == "pwd":
        require_directory(cwd, files, m["conflicts"])
        return {"path": display_path(cwd)}
    resolve_arguments(a, cwd, files, m["conflicts"])
    if cmd == "conflicts":
        if a.path:
            a.path = path_name(a.path)
        if a.action == "list":
            return [
                {"path": relative_path(p, cwd), "variants": ",".join(c["variants"])}
                for p, c in m["conflicts"].items()
            ]
        if a.action == "show":
            return m["conflicts"].get(a.path, {})
        if not a.path:
            raise AtlasError("Specify a conflict path")
        if sum(map(bool, [a.variant, a.delete, a.keep_both, a.upload])) != 1:
            raise AtlasError(
                "Choose one resolution: --variant, --delete, --keep-both or --upload"
            )
        replacement = None
        writer = None
        try:
            if a.keep_both:
                c = m["conflicts"].get(a.path)
                if not c:
                    raise AtlasError("No such conflict")
                replacement = {}
                for source, tree in c["variants"].items():
                    for p, e in tree.items():
                        replacement[a.path + "." + source + p[len(a.path) :]] = (
                            copy.deepcopy(e)
                        )
            elif a.upload:
                writer, head = s.catalogue.begin(ws)
                if head != w["head"]:
                    raise AtlasError("Workspace changed; inspect conflict again")
                with tempfile.TemporaryDirectory() as tmp:
                    replacement_path = Path(a.upload)
                    if replacement_path.is_symlink() or not replacement_path.is_file():
                        raise AtlasError("Conflict replacement must be a regular file")
                    shutil.copy2(replacement_path, Path(tmp) / "replacement")
                    entries, busy = capture(tmp, s.catalogue, writer, {})
                    if busy:
                        raise AtlasError("Replacement changed during capture")
                    replacement = {a.path: entries["replacement"]}
            s.catalogue.resolve(ws, a.path, a.variant, a.delete, replacement, w["head"])
        finally:
            if writer:
                s.catalogue.finish(writer)
        return {"resolved": a.path}
    if cmd == "snapshots":
        if a.action == "list":
            return [
                {"id": w["head"], "kind": "current"},
                *(
                    {"id": h["id"], "kind": "archive", "time": h["time"]}
                    for h in w["history"]
                ),
            ]
        if a.action == "configure":
            if a.enable and a.disable:
                raise AtlasError("Choose --enable or --disable, not both")
            updates = {
                k: v
                for k, v in [
                    ("versions", a.versions),
                    ("archive_interval", a.interval),
                    ("save_interval", a.save_interval),
                    ("final_retry", a.final_retry),
                ]
                if v is not None
            }
            if (
                any(v < 1 for k, v in updates.items() if k != "final_retry")
                or updates.get("final_retry", 0) < 0
            ):
                raise AtlasError("Invalid snapshot policy")
            if a.enable:
                updates["archive_enabled"] = True
            if a.disable:
                updates["archive_enabled"] = False
            s.catalogue.change(
                lambda state: state["workspaces"][ws]["policy"].update(updates)
            )
            return updates
        if a.action == "cleanup":
            if a.keep < 0:
                raise AtlasError("--keep must not be negative")
            s.catalogue.change(
                lambda state: state["workspaces"][ws].update(
                    history=state["workspaces"][ws]["history"][-a.keep :]
                    if a.keep
                    else []
                )
            )
            return {"removed_content_objects": s.catalogue.collect()}
        allowed = {w["head"], *(h["id"] for h in w["history"])}
        if a.id not in allowed:
            raise AtlasError("Snapshot is not retained in this workspace")

        def restore_head(state):
            # Validate retention inside the CAS transaction: cleanup could have
            # removed this snapshot since the command first read the tree.
            current = state["workspaces"][ws]
            retained = {current["head"], *(h["id"] for h in current["history"])}
            if a.id not in retained:
                raise AtlasError(
                    "Snapshot is no longer retained; inspect snapshots again"
                )
            if a.in_place:
                s.catalogue.idle(state, ws)
                target = ws
            else:
                target = identity()
                name = a.name or "restored-" + a.id[:8]
                if any(
                    x["image"] == current["image"] and x["name"] == name
                    for x in state["workspaces"].values()
                ):
                    raise AtlasError("Destination workspace exists")
                state["workspaces"][target] = {
                    **copy.deepcopy(current),
                    "name": name,
                    "history": [],
                }
            destination = state["workspaces"][target]
            if a.in_place and current["head"] and current["head"] != a.id:
                history = [
                    h
                    for h in current["history"]
                    if h["id"] not in (a.id, current["head"])
                ]
                history.append({"id": current["head"], "time": time.time()})
                retained = max(0, current["policy"]["versions"] - 1)
                destination["history"] = history[-retained:] if retained else []
            destination["head"] = a.id
            return target

        return {"workspace_id": s.catalogue.change(restore_head), "snapshot": a.id}
    if cmd in ("find", "du"):
        from slurm_atlas.storage.exploration import explore

        return explore(a, a.path, cwd, files, m["conflicts"])
    if cmd in ("ls", "tree", "stat", "cat", "tail"):
        path = "." if a.path == "." else path_name(a.path)
        if cmd not in ("cat", "tail") and path != "." and path not in files:
            raise AtlasError("Saved path does not exist")
        if cmd == "stat":
            return {
                **files.get(path, {"type": "directory"}),
                "path": relative_path(path, cwd),
                "conflict": any(
                    path == c or path.startswith(c + "/") for c in m["conflicts"]
                ),
            }
        if cmd in ("cat", "tail"):
            if cmd == "tail" and a.follow:
                jobs = s.jobs(history=False, reconcile=False)
                matching = [
                    (key, j)
                    for key, j in jobs.items()
                    if j.get("workspace") == ws
                    and path in j.get("output_paths", {}).values()
                    and (not a.job or key == a.job)
                ]
                if matching:
                    key, _ = max(
                        matching, key=lambda x: (x[1].get("log_created") or 0, x[0])
                    )
                    follow(s, key, path)
                    return None
            check_conflict(path, m["conflicts"])
            entry = files.get(path)
            if not entry or entry["type"] != "file":
                raise AtlasError("Not a saved regular file")
            item = s.objects.get(entry["blob"])
            if not item:
                raise AtlasError("Saved content is missing")
            if cmd == "tail" and a.lines < 0:
                raise AtlasError("Line count must not be negative")
            data = (
                item[0]
                if cmd == "cat"
                else b"".join(item[0].splitlines(keepends=True)[-a.lines :])
                if a.lines
                else b""
            )
            sys.stdout.buffer.write(data)
            return None
        prefix = "" if path == "." else path + "/"
        return [
            {
                "path": relative_path(p, cwd),
                "type": e["type"],
                "size": e.get("size", ""),
                "mode": e.get("mode"),
                "mtime_ns": e.get("mtime_ns"),
                "target": e.get("target"),
                "depth": len(PurePosixPath(p).parts)
                - (len(PurePosixPath(path).parts) if path != "." else 0),
                "conflict": any(
                    p == c or p.startswith(c + "/") for c in m["conflicts"]
                ),
            }
            for p, e in sorted(files.items())
            if (p == path and (cmd != "ls" or e["type"] != "directory"))
            or (p.startswith(prefix) and (cmd == "tree" or "/" not in p[len(prefix) :]))
        ]
    if cmd == "download":
        return download(s, a, files, m["conflicts"])

    def mutate(tree, conflicts, writer):
        if cmd in ("cp", "mv", "upload"):
            target = path_name(a.destination)
            check_conflict(target, conflicts)
            if tree.get(target, {}).get("type") == "directory" and not a.recursive:
                raise AtlasError("Replacing a directory requires --recursive")
            if target in tree and not a.force:
                raise AtlasError("Destination exists; use --force")
            parent = str(PurePosixPath(target).parent)
            if parent != "." and tree.get(parent, {}).get("type") != "directory":
                raise AtlasError("Destination parent must exist")
            replacement = {}
            if cmd == "upload":
                local = Path(a.source)
                if local.is_dir() and not local.is_symlink() and not a.recursive:
                    raise AtlasError("Directory upload requires --recursive")
                with tempfile.TemporaryDirectory() as tmp:
                    stage = Path(tmp) / "input"
                    stage.mkdir()
                    if local.is_symlink():
                        (stage / "entry").symlink_to(os.readlink(local))
                    elif local.is_dir():
                        shutil.copytree(local, stage / "entry", symlinks=True)
                    else:
                        shutil.copy2(local, stage / "entry")
                    scanned, busy = capture(stage, s.catalogue, writer, {})
                    if busy:
                        raise AtlasError("Source changed during upload; retry")
                    replacement = {
                        target + p[len("entry") :]: e for p, e in scanned.items()
                    }
            else:
                source = path_name(a.source)
                check_conflict(source, conflicts)
                if target == source or target.startswith(source + "/"):
                    raise AtlasError(
                        "Destination must differ and cannot be inside source"
                    )
                if source not in tree:
                    raise AtlasError("Source does not exist")
                if tree[source]["type"] == "directory" and not a.recursive:
                    raise AtlasError("Directory operation requires --recursive")
                replacement = {
                    target + p[len(source) :]: copy.deepcopy(e)
                    for p, e in tree.items()
                    if p == source or p.startswith(source + "/")
                }
                if cmd == "mv":
                    for p in list(tree):
                        if p == source or p.startswith(source + "/"):
                            tree.pop(p)
            for p in list(tree):
                if p == target or p.startswith(target + "/"):
                    tree.pop(p)
            tree.update(replacement)
        elif cmd == "mkdir":
            path = path_name(a.path)
            check_conflict(path, conflicts)
            parts = list(PurePosixPath(path).parents)[:-1][::-1] if a.recursive else []
            for p in [*map(str, parts), path]:
                if p in tree and tree[p]["type"] != "directory":
                    raise AtlasError("Path is not a directory")
                tree.setdefault(
                    p, {"type": "directory", "mode": 0o755, "mtime_ns": time.time_ns()}
                )
        elif cmd == "rm":
            path = path_name(a.path)
            check_conflict(path, conflicts)
            if path not in tree:
                raise AtlasError("Path does not exist")
            if tree[path]["type"] == "directory" and not a.recursive:
                raise AtlasError("Directory removal requires --recursive")
            for p in list(tree):
                if p == path or p.startswith(path + "/"):
                    tree.pop(p)
        if conflicts_with_tree(tree):
            raise AtlasError("Operation would create invalid parent paths")

    return {"generation": s.mutate_files(mutate)[0]}


def download(service, args, files, conflicts):
    """Stage and verify saved content before replacing any local destination.

    Keep an existing destination as a sibling backup until installation succeeds.
    If rollback itself fails, leave that backup in place for manual recovery.
    """
    from slurm_atlas.storage.filesystem import restore
    from slurm_atlas.storage.catalogue import identity

    source = path_name(args.source)
    check_conflict(source, conflicts)
    entry = files.get(source)
    if not entry:
        raise AtlasError("No saved source")
    destination = Path(os.path.abspath(os.path.expanduser(args.destination)))
    current = Path.cwd().resolve()
    if destination.resolve() in (current, *current.parents):
        raise AtlasError(
            "Download destination cannot be the current directory or its ancestor"
        )
    if entry["type"] == "directory" and not args.recursive:
        raise AtlasError("Directory transfer requires --recursive")
    exists = destination.exists() or destination.is_symlink()
    if exists and not args.force:
        raise AtlasError("Destination exists; use --force")
    if destination.is_dir() and not destination.is_symlink() and not args.recursive:
        raise AtlasError("Replacing a directory requires --recursive")

    with tempfile.TemporaryDirectory(
        prefix=".atlas-download-", dir=destination.parent
    ) as tmp:
        staging = Path(tmp) / "tree"
        if entry["type"] == "directory":
            tree = {
                p[len(source) + 1 :]: e
                for p, e in files.items()
                if p.startswith(source + "/")
            }
            restore(staging, {"files": tree}, service.objects)
            completed = staging
            completed.chmod(entry["mode"] & 0o777)
            os.utime(completed, ns=(entry["mtime_ns"], entry["mtime_ns"]))
        else:
            restore(staging, {"files": {"entry": entry}}, service.objects)
            completed = staging / "entry"
        backup = (
            destination.with_name(".atlas-backup-" + identity()) if exists else None
        )
        if backup:
            os.replace(destination, backup)
        try:
            os.replace(completed, destination)
        except OSError:
            if backup:
                try:
                    os.replace(backup, destination)
                except OSError as rollback_error:
                    raise AtlasError(
                        "Download failed; original destination retained at "
                        + str(backup)
                    ) from rollback_error
            raise
        if backup:
            if backup.is_dir() and not backup.is_symlink():
                shutil.rmtree(backup)
            else:
                backup.unlink()
    return {"downloaded": str(destination)}
