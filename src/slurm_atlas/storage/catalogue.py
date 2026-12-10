"""Pure tree merging and one conditional catalogue coordinating workspace writers."""

from __future__ import annotations

import copy
import json
from pathlib import PurePosixPath
import time
import uuid

from slurm_atlas.common.errors import AtlasError, ConcurrentUpdate
from slurm_atlas.storage.store import encoded

DEFAULT_POLICY = {
    "save_interval": 300,
    "archive_enabled": True,
    "archive_interval": 86400,
    "versions": 4,
    "final_retry": 600,
    "log_days": 30,
}


def identity():
    return uuid.uuid4().hex


def path_name(value):
    p = PurePosixPath(value)
    if not value or p.is_absolute() or ".." in p.parts or str(p) == ".":
        raise AtlasError(f"Expected a workspace-relative path: {value}")
    return str(p)


def equivalent(a, b):
    if a is None or b is None:
        return a is b
    return {k: v for k, v in a.items() if k not in ("mtime_ns", "blob")} == {
        k: v for k, v in b.items() if k not in ("mtime_ns", "blob")
    }


def conflicts_with_tree(tree):
    for name in tree:
        for parent in PurePosixPath(name).parents:
            if str(parent) == ".":
                break
            if str(parent) not in tree or tree[str(parent)]["type"] != "directory":
                return str(parent)
    return None


def merge(base, local, current, conflicts, source, owners=None):
    """Three-way changes, retaining alternatives and a structurally valid visible tree."""
    owners = owners or {}
    result, unresolved = copy.deepcopy(current), copy.deepcopy(conflicts)
    changed = {p for p in set(base) | set(local) if base.get(p) != local.get(p)}
    directory_conflicts = set()
    for name in sorted(changed, key=lambda p: (len(PurePosixPath(p).parts), p)):
        old, wanted, remote = base.get(name), local.get(name), current.get(name)
        ancestor = next(
            (p for p in unresolved if name == p or name.startswith(p + "/")), None
        )
        if ancestor:
            # Keep latest local subtree per source, including explicit deletion.
            unresolved[ancestor]["variants"][source] = {
                p: copy.deepcopy(e)
                for p, e in local.items()
                if p == ancestor or p.startswith(ancestor + "/")
            }
            continue
        if equivalent(wanted, remote):
            if wanted is not None:
                result[name] = copy.deepcopy(remote)
                result[name]["mtime_ns"] = max(
                    wanted.get("mtime_ns", 0), remote.get("mtime_ns", 0)
                )
            continue
        own_retry = (
            owners.get(name) == source
            and remote is not None
            and remote["type"] != "directory"
            and (wanted is None or wanted["type"] != "directory")
        )
        if equivalent(old, remote) or own_retry:
            if wanted is None:
                result.pop(name, None)
            else:
                result[name] = copy.deepcopy(wanted)
        else:
            if any(e and e["type"] == "directory" for e in (old, wanted, remote)):
                directory_conflicts.add(name)
            current_source = owners.get(name, "current")
            if current_source == source:
                current_source = "current"
            unresolved[name] = {
                "base": {name: old} if old else {},
                "variants": {
                    current_source: {name: remote} if remote else {},
                    source: {name: wanted} if wanted else {},
                },
            }
    # Detect deleting/retyping a directory against remote descendant edits.
    candidates = set(base) | set(local) | set(current)
    structural = set(directory_conflicts)
    for name in candidates:
        old, a, b = base.get(name), local.get(name), current.get(name)
        was_dir = old and old["type"] == "directory"
        a_removed = was_dir and (a is None or a["type"] != "directory")
        b_removed = was_dir and (b is None or b["type"] != "directory")
        a_desc = any(
            p.startswith(name + "/")
            and local.get(p) is not None
            and base.get(p) != local.get(p)
            for p in set(base) | set(local)
        )
        b_desc = any(
            p.startswith(name + "/")
            and current.get(p) is not None
            and base.get(p) != current.get(p)
            for p in set(base) | set(current)
        )
        descendant_conflict = any(p.startswith(name + "/") for p in unresolved)
        if (
            (a_removed and b_desc)
            or (b_removed and a_desc)
            or ((a_removed or b_removed) and descendant_conflict)
        ):
            structural.add(name)
    while True:
        invalid = conflicts_with_tree(result)
        if not invalid:
            break
        structural.add(invalid)
        # Restore the complete current branch, retaining the local alternative below.
        for p in list(result):
            if p == invalid or p.startswith(invalid + "/"):
                result.pop(p)
        result.update(
            {
                p: copy.deepcopy(e)
                for p, e in current.items()
                if p == invalid or p.startswith(invalid + "/")
            }
        )
    processed = []
    for name in sorted(structural, key=lambda x: (len(PurePosixPath(x).parts), x)):
        if any(name.startswith(parent + "/") for parent in processed):
            continue
        processed.append(name)
        prior = [
            (p, unresolved.pop(p))
            for p in list(unresolved)
            if p == name or p.startswith(name + "/")
        ]

        def subtree(tree):
            return {
                p: copy.deepcopy(e)
                for p, e in tree.items()
                if p == name or p.startswith(name + "/")
            }

        current_source = owners.get(name, "current")
        if current_source == source:
            current_source = "current"
        variants = {
            current_source: subtree(current),
            source: subtree(local),
        }
        for conflict_path, conflict in prior:
            for previous_source, alternative in conflict["variants"].items():
                if previous_source == source:
                    continue
                if (
                    conflict_path == name
                    and conflict_path not in conflicts
                    and previous_source == current_source
                ):
                    continue  # The entry-only new conflict must not replace the complete current subtree.
                branch = variants.setdefault(previous_source, subtree(current))
                for p in list(branch):
                    if p == conflict_path or p.startswith(conflict_path + "/"):
                        branch.pop(p)
                branch.update(copy.deepcopy(alternative))
        original_base = (
            copy.deepcopy(conflicts[name]["base"])
            if name in conflicts
            else subtree(base)
        )
        if name not in conflicts:
            for conflict_path, previous in prior:
                if conflict_path not in conflicts:
                    continue
                for p in list(original_base):
                    if p == conflict_path or p.startswith(conflict_path + "/"):
                        original_base.pop(p)
                original_base.update(copy.deepcopy(previous["base"]))
        unresolved[name] = {"base": original_base, "variants": variants}
        for p in list(result):
            if p == name or p.startswith(name + "/"):
                result.pop(p)
        result.update(subtree(current))
    return result, unresolved


class Catalogue:
    """Small control record plus immutable manifests/blobs; no database/service required."""

    def __init__(self, objects, clock=time.time):
        self.objects, self.clock = objects, clock

    @staticmethod
    def validate_version(state):
        if state.get("version") != 1:
            raise AtlasError("Unsupported catalogue version; use a compatible CLI")
        return state

    def read(self):
        item = self.objects.get("catalogue.json")
        return (
            self.validate_version(json.loads(item[0]))
            if item
            else {
                "version": 1,
                "images": {},
                "workspaces": {},
                "jobs": {},
                "writers": {},
                "blobs": {},
                "gc": [],
            }
        )

    def change(self, operation):
        for _ in range(32):
            item = self.objects.get("catalogue.json")
            state = self.validate_version(json.loads(item[0])) if item else self.read()
            result = operation(state)
            try:
                self.objects.put(
                    "catalogue.json", encoded(state), item[1] if item else None
                )
                return result
            except ConcurrentUpdate:
                continue
        raise AtlasError(
            "Workspace is busy; no change was committed. Retry the command."
        )

    def manifest(self, key):
        if key is None:
            return {"files": {}, "conflicts": {}, "created": 0}
        item = self.objects.get("manifests/" + key)
        if item is None:
            raise AtlasError("Referenced manifest is missing; refusing partial restore")
        value = json.loads(item[0])
        if value.get("version", 1) != 1:
            raise AtlasError("Unsupported manifest version; use a compatible CLI")
        return value

    def save_manifest(self, files, conflicts, owners=None, provenance=None):
        value = {
            "version": 1,
            "files": files,
            "conflicts": conflicts,
            "owners": owners or {},
            "provenance": provenance or {},
            "created": self.clock(),
        }
        key = identity()
        self.objects.put("manifests/" + key, encoded(value))
        return key

    def workspace(self, name, image, create=False):
        def op(s):
            found = next(
                (
                    k
                    for k, w in s["workspaces"].items()
                    if w["name"] == name and w["image"] == image
                ),
                None,
            )
            if found:
                return found
            if not create:
                raise AtlasError(f"No workspace {image}/{name}")
            if image not in s["images"]:
                raise AtlasError("Build/select an image first")
            if s["images"][image].get("deleting"):
                raise AtlasError("Image is being deleted")
            key = identity()
            s["workspaces"][key] = {
                "name": name,
                "image": image,
                "head": None,
                "history": [],
                "root": s["images"][image].get("root", "/workspace"),
                "policy": dict(DEFAULT_POLICY),
                "last_archive": self.clock(),
                "last_archived_head": None,
                "environment_policy": "shared-default",
            }
            return key

        return self.change(op)

    def begin(self, workspace, writer=None, lease=900):
        writer = writer or identity()

        def op(s):
            w = s["workspaces"][workspace]
            s["writers"][writer] = {
                "workspace": workspace,
                "baseline": w["head"],
                "candidates": [],
                "expires": self.clock() + lease,
                "job": writer if writer in s["jobs"] else None,
            }
            return w["head"]

        return writer, self.change(op)

    def renew(self, writer, lease=900):
        def op(s):
            self.require_writer(s, writer)
            ref = s["writers"][writer]
            ref["expires"] = max(ref["expires"], self.clock() + lease)

        self.change(op)

    def require_writer(self, s, writer):
        w = s["writers"].get(writer)
        job_id = w.get("job") if w else None
        job = s["jobs"].get(job_id) if job_id is not None else None
        invalid_job = job_id is not None and (job is None or job.get("fenced"))
        expired_local = w is not None and job_id is None and w["expires"] < self.clock()
        if w is None or invalid_job or expired_local:
            raise AtlasError(
                "Writer expired/fenced; start again without overwriting newer state"
            )
        return w

    def pin_existing(self, writer, digests):
        if not digests:
            return {}

        def op(state):
            ref = self.require_writer(state, writer)
            found = {h: state["blobs"][h] for h in digests if h in state["blobs"]}
            ref["candidates"] = list(set(ref["candidates"]) | set(found.values()))
            return found

        return self.change(op)

    def blob(self, writer, digest, path):
        proposed = "objects/" + identity()

        def pin(s):
            w = self.require_writer(s, writer)
            key = s["blobs"].get(digest, proposed)
            if key not in w["candidates"]:
                w["candidates"].append(key)
            return key

        key = self.change(pin)
        if key == proposed:
            # New content gets a unique key pinned before upload. Publish its
            # digest only after the managed transfer completes successfully.
            if hasattr(self.objects, "upload_blob"):
                self.objects.upload_blob(key, path)
            elif hasattr(self.objects, "put_file"):
                self.objects.put_file(key, path)
            else:
                self.objects.put(key, path.read_bytes())

            totals = getattr(self, "upload_totals", None)
            if totals is None:
                self.upload_totals = totals = {}
            count = totals.setdefault(writer, {"files": 0, "bytes": 0})
            count["files"] += 1
            count["bytes"] += path.stat().st_size

            def ready(s):
                self.require_writer(s, writer)
                s["blobs"].setdefault(digest, key)

            self.change(ready)
        return key

    def publish(self, workspace, writer, baseline, local, *, expected_head=Ellipsis):
        # Build immutable candidate inside each re-evaluation; CAS losers become harmless orphans.
        def op(s):
            ref = self.require_writer(s, writer)
            if ref["workspace"] != workspace:
                raise AtlasError("Writer/workspace mismatch")
            w = s["workspaces"][workspace]
            from slurm_atlas.storage.shared import backup_allowed

            if expected_head is not Ellipsis and not backup_allowed(
                s, workspace, writer
            ):
                raise AtlasError("Backup host was replaced; refusing stale publication")
            if expected_head is not Ellipsis and w["head"] != expected_head:
                raise AtlasError(
                    "Shared backup head changed externally; volume files were retained"
                )
            current = self.manifest(w["head"])
            if expected_head is not Ellipsis and (
                current["conflicts"]
                or baseline != current["files"]
                or conflicts_with_tree(local)
            ):
                raise AtlasError(
                    "Shared backup tree changed or is incomplete; previous checkpoint retained"
                )
            files, conflicts = merge(
                baseline,
                local,
                current["files"],
                current["conflicts"],
                writer,
                current.get("owners", {}),
            )
            if files == current["files"] and conflicts == current["conflicts"]:
                key = w["head"]
            else:
                owners = copy.deepcopy(current.get("owners", {}))
                for path in set(baseline) | set(local):
                    if (
                        files.get(path) != current["files"].get(path)
                        and baseline.get(path) != local.get(path)
                        and not any(
                            path == c or path.startswith(c + "/") for c in conflicts
                        )
                    ):
                        if path in files:
                            owners[path] = writer
                        else:
                            owners.pop(path, None)
                from slurm_atlas.storage.checkpoints import environment

                provenance = environment(s, workspace, writer)
                key = self.save_manifest(files, conflicts, owners, provenance)
                w["head"] = key
            policy = w["policy"]
            if (
                policy["archive_enabled"]
                and self.clock() - w["last_archive"] >= policy["archive_interval"]
            ):
                if key and key != w["last_archived_head"]:
                    w["history"].append({"id": key, "time": self.clock()})
                    w["history"] = (
                        w["history"][-max(0, policy["versions"] - 1) :]
                        if policy["versions"] > 1
                        else []
                    )
                    w["last_archived_head"] = key
                w["last_archive"] = self.clock()
            # A local tree can retain files another job deleted from the shared head.
            # Protect that tree, not only the merged head, for future local updates.
            ref["baseline"] = self.save_manifest(
                local, {}, provenance={"writer": writer}
            )
            ref["candidates"] = []
            ref["expires"] = max(ref["expires"], self.clock() + 900)
            return key, bool(conflicts)

        return self.change(op)

    def finish(self, writer):
        self.change(lambda s: s["writers"].pop(writer, None))

    def idle(self, s, workspace):
        from slurm_atlas.storage.shared import active_operations

        if active_operations(s, workspace):
            raise AtlasError("Workspace has an active or uncertain live file operation")
        if any(
            j["workspace"] == workspace
            and j.get("state")
            not in (
                "COMPLETED",
                "ERROR",
                "STOPPED",
                "CANCELLED",
                "TIMEOUT",
                "STARTUP_ERROR",
                "WORKSPACE_CONFLICT",
            )
            for j in s["jobs"].values()
        ):
            raise AtlasError("Workspace has queued/running jobs")
        if any(
            w["workspace"] == workspace and w["expires"] >= self.clock()
            for w in s["writers"].values()
        ):
            raise AtlasError("Workspace has an active file operation")

    def resolve(
        self,
        workspace,
        path,
        variant=None,
        delete=False,
        replacement=None,
        expected=None,
    ):
        def op(s):
            w = s["workspaces"][workspace]
            manifest = self.manifest(w["head"])
            if expected is not None and w["head"] != expected:
                raise AtlasError(
                    "Workspace changed during resolution; inspect and retry"
                )
            conflict = manifest["conflicts"].get(path)
            if not conflict:
                raise AtlasError("Conflict no longer exists; refresh the tree")
            chosen = (
                replacement
                if replacement is not None
                else ({} if delete else conflict["variants"].get(variant))
            )
            if chosen is None:
                raise AtlasError(
                    "Select a listed conflict variant or explicit deletion"
                )
            for p in list(manifest["files"]):
                if p == path or p.startswith(path + "/"):
                    manifest["files"].pop(p)
            if any(p in manifest["files"] for p in chosen):
                raise AtlasError("Resolution destination already exists")
            manifest["files"].update(copy.deepcopy(chosen))
            manifest["conflicts"].pop(path)
            if conflicts_with_tree(manifest["files"]):
                raise AtlasError("Resolution would create an invalid tree")
            owners = manifest.get("owners", {})
            for p in list(owners):
                if p == path or p.startswith(path + "/"):
                    owners.pop(p)
            for p in chosen:
                owners[p] = variant or identity()
            w["head"] = self.save_manifest(
                manifest["files"],
                manifest["conflicts"],
                owners,
                manifest.get("provenance", {}),
            )

        self.change(op)

    def collect(self):
        """Retire unreferenced blob keys atomically, then delete them from S3.

        A new upload receives a new key even when its hash matches old content.
        Thus a delayed deletion cannot remove a concurrently re-uploaded file.
        """

        listed = (
            list(self.objects.list("objects/")) if hasattr(self.objects, "list") else []
        )

        manifests = {}  # Immutable records can be reused after a CAS retry.

        def mark(s):
            for key, w in list(s["writers"].items()):
                try:
                    self.require_writer(s, key)
                except AtlasError:
                    operation = w.get("file_operation", {})
                    if w.get("job") is None and operation.get("started"):
                        # Expired client leases do not prove a remote mutation
                        # stopped. Retain its pins until receipt reconciliation
                        # or confirmed native termination releases the writer.
                        continue
                    s["writers"].pop(key)
            from slurm_atlas.storage.checkpoints import heads as checkpoint_heads

            heads = {w["head"] for w in s["workspaces"].values()}
            heads.update(checkpoint_heads(s))
            heads.update(
                h["id"] for w in s["workspaces"].values() for h in w["history"]
            )
            heads.update(w["baseline"] for w in s["writers"].values())
            live = {k for w in s["writers"].values() for k in w["candidates"]}
            live_by_hash = {}
            for head in heads:
                if head not in manifests:
                    manifests[head] = self.manifest(head)
                manifest = manifests[head]
                entries = list(manifest["files"].values())
                for c in manifest["conflicts"].values():
                    entries.extend(
                        e
                        for tree in [c.get("base", {}), *c["variants"].values()]
                        for e in tree.values()
                    )
                live.update(e["blob"] for e in entries if e and "blob" in e)
                live_by_hash.update(
                    {
                        e["hash"]: e["blob"]
                        for e in entries
                        if e and "hash" in e and "blob" in e
                    }
                )
            for digest, key in list(s["blobs"].items()):
                if key not in live:
                    s["gc"].append(key)
                    s["blobs"].pop(digest)
            # Duplicate uploads can have different keys for identical bytes. Keep
            # the hash index pointed at a live copy when an older copy is retired.
            for digest, key in live_by_hash.items():
                if digest not in s["blobs"] or s["blobs"][digest] not in live:
                    s["blobs"][digest] = key
            if hasattr(self.objects, "list"):
                known = set(s["blobs"].values())
                s["gc"].extend(k for k in listed if k not in live and k not in known)
            s["gc"] = sorted(set(s["gc"]))
            return list(s["gc"])

        keys = self.change(mark)
        deleted = set()
        failure = None
        for key in keys:
            try:
                self.objects.delete(key)
                deleted.add(key)
            except Exception as exc:
                failure = exc
                break
        if deleted:
            self.change(
                lambda state: state.update(
                    gc=[k for k in state["gc"] if k not in deleted]
                )
            )
        if failure:
            raise failure
        return len(deleted)
