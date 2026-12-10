"""One host checkpoints a live shared tree; the volume remains authoritative."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.filesystem import capture, restore
from slurm_atlas.storage.shared import prepare
from slurm_atlas.storage.catalogue import conflicts_with_tree, identity
from slurm_atlas.storage.store import encoded

MARKER = ".atlas-workspace-id"


def initialize(catalogue, storage, workspace):
    """Keep existing live data; restore artifacts only into a new workspace root."""
    root, mount = Path(storage["root"]), Path(storage["mount"])
    if root.exists():
        return prepare(storage, workspace)
    if not mount.is_mount() or not root.resolve().is_relative_to(mount.resolve()):
        raise AtlasError("Expected independent shared storage is not mounted")
    snapshot = catalogue.read()
    if any(
        job.get("workspace") == workspace
        and job.get("state")
        not in (
            "COMPLETED",
            "ERROR",
            "STOPPED",
            "CANCELLED",
            "TIMEOUT",
            "STARTUP_ERROR",
            "WORKSPACE_CONFLICT",
        )
        for job in snapshot["jobs"].values()
    ):
        raise AtlasError(
            "Live workspace is missing while compute jobs remain; stop them before restoring artifacts"
        )
    saved = snapshot["workspaces"][workspace]
    recovery = saved.get("recovery", {})
    point = recovery.get("checkpoint") if recovery.get("state") == "RESTORING" else None
    previous_volume = any(
        host.get("workspace") == workspace and host.get("storage_initialized")
        for host in snapshot.get("hosts", {}).values()
    )
    if (saved.get("complete_checkpoint") or previous_volume) and not point:
        raise AtlasError(
            "The saved workspace is missing from this volume; use atlas host recover to explicitly select a checkpoint"
        )
    manifest = catalogue.manifest(point["head"] if point else saved["head"])
    if manifest["conflicts"]:
        raise AtlasError(
            "Resolve saved artifact conflicts before initializing shared storage"
        )
    if MARKER in manifest["files"]:
        raise AtlasError(
            "Saved user tree contains the reserved shared-workspace marker"
        )
    root.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=".atlas-restore-", dir=root.parent))
    try:
        restore(staged, manifest, catalogue.objects)
        with (staged / MARKER).open("x") as stream:
            json.dump({"workspace": workspace, "claim": storage["claim"]}, stream)
        # Host startup is serialized in the catalogue. Publishing the directory
        # after a complete restore keeps a crash from exposing partial contents.
        if root.exists():
            return prepare(storage, workspace)
        os.rename(staged, root)
        return prepare(storage, workspace)
    finally:
        if staged.exists():
            shutil.rmtree(staged)


class SharedBackup:
    """Serialize incremental captures while the host keeps serving/renewing leases."""

    def __init__(self, catalogue, workspace, root, writer):
        self.catalogue, self.workspace, self.root, self.writer = (
            catalogue,
            workspace,
            root,
            writer,
        )
        saved = catalogue.read()["workspaces"][workspace]
        self.head = saved["head"]
        self.previous = catalogue.manifest(self.head)["files"]
        self.interval = saved["policy"]["save_interval"]
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.lock = threading.Lock()
        self.requested = self.completed = 0
        self.complete_save = False
        self.request_token = None
        self.attempt_token = None
        self.worker = threading.Thread(target=self._work, daemon=True)

    def status(self, **values):
        def update(state):
            ref = self.catalogue.require_writer(state, self.writer)
            if ref["workspace"] != self.workspace:
                raise AtlasError("Backup writer/workspace mismatch")
            from slurm_atlas.storage.shared import backup_allowed

            if not backup_allowed(state, self.workspace, self.writer):
                raise AtlasError("Backup host was replaced; volume files were retained")
            state["workspaces"][self.workspace].setdefault("backup", {}).update(values)

        self.catalogue.change(update)

    def _verify_source(self):
        """Never interpret a missing mount/root as an empty successful backup."""
        saved = self.catalogue.read()["workspaces"][self.workspace]
        storage = saved.get("storage")
        try:
            if storage:
                prepare(storage, self.workspace)
            marker = self.root / MARKER
            if (
                marker.is_symlink()
                or json.loads(marker.read_text()).get("workspace") != self.workspace
            ):
                raise AtlasError("Workspace identity changed during backup")
            info = self.root.stat()
            return info.st_dev, info.st_ino
        except (OSError, ValueError, AtlasError) as exc:
            if storage:
                self.catalogue.change(
                    lambda state: state["workspaces"][self.workspace]["storage"].update(
                        verified=False
                    )
                )
            raise AtlasError(
                "Workspace storage is unavailable; backup publication is suspended"
            ) from exc

    def save(self):
        started = time.time()
        totals = dict(getattr(self.catalogue, "upload_totals", {}).get(self.writer, {}))
        error = None
        outcome = "FAILED"
        try:
            complete = self._save()
            outcome = "SAVED" if complete else "PARTIAL"
            return complete
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            finished = time.time()
            current = getattr(self.catalogue, "upload_totals", {}).get(self.writer, {})
            log = {
                "started": started,
                "finished": finished,
                "duration": max(0, finished - started),
                "outcome": outcome,
                "uploaded_files": current.get("files", 0) - totals.get("files", 0),
                "uploaded_bytes": current.get("bytes", 0) - totals.get("bytes", 0),
                "error_type": error,
            }
            try:
                self.catalogue.objects.put(
                    "sync-logs/"
                    + self.workspace
                    + "/"
                    + str(int(started * 1000000))
                    + "-"
                    + identity()
                    + ".json",
                    encoded(log),
                )
                self.status(last_duration=log["duration"], log_error=None)
                self._prune_logs(finished)
            except Exception as exc:
                try:
                    self.status(log_error=type(exc).__name__)
                except Exception:
                    pass  # Data publication must not be undone by a logging failure.

    def _prune_logs(self, now):
        policy = self.catalogue.read()["workspaces"][self.workspace]["policy"]
        cutoff = int((now - policy.get("log_days", 30) * 86400) * 1000000)
        for key in self.catalogue.objects.list("sync-logs/" + self.workspace + "/"):
            timestamp = key.rsplit("/", 1)[-1].split("-", 1)[0]
            if timestamp.isdigit() and int(timestamp) < cutoff:
                self.catalogue.objects.delete(key)

    def _save(self):
        source_identity = self._verify_source()
        self.status(state="SAVING", attempted=time.time())
        generation = self.catalogue.read()["workspaces"][self.workspace].get(
            "file_generation", 0
        )
        files, busy = capture(
            self.root,
            self.catalogue,
            self.writer,
            self.previous,
            exclude=(MARKER,),
            exclude_prefixes=(".atlas-transfer-",),
        )
        if conflicts_with_tree(files):
            self.status(
                state="PARTIAL",
                changing_files=max(1, len(busy)),
                error_type="ChangingTree",
                attempt_request=self.attempt_token,
            )
            return False
        if self._verify_source() != source_identity:
            raise AtlasError(
                "Workspace mount changed during backup; previous checkpoints retained"
            )
        head, conflicts = self.catalogue.publish(
            self.workspace, self.writer, self.previous, files, expected_head=self.head
        )
        if conflicts:
            raise AtlasError(
                "Unexpected shared backup conflict; volume files were retained"
            )
        self.head, self.previous = head, files
        now = time.time()
        details = {
            "state": "PARTIAL" if busy else "SAVED",
            "head": head,
            "last_success": now,
            "changing_files": len(busy),
            "error_type": None,
            "attempt_request": self.attempt_token,
        }
        if not busy:
            details["last_complete"] = now
            details["last_complete_head"] = head
            details["complete_request"] = self.attempt_token
        from slurm_atlas.storage.checkpoints import environment, record

        point_id = identity()

        def checkpoint(state):
            from slurm_atlas.storage.shared import backup_allowed

            self.catalogue.require_writer(state, self.writer)
            if (
                not backup_allowed(state, self.workspace, self.writer)
                or state["workspaces"][self.workspace]["head"] != head
            ):
                raise AtlasError(
                    "Backup ownership or generation changed before checkpoint publication"
                )
            point = {
                "id": point_id,
                "head": head,
                "time": now,
                "complete": not busy,
                "omissions": list(busy),
                **environment(state, self.workspace, self.writer),
            }
            record(state, self.workspace, point)

        self.catalogue.change(checkpoint)
        self.status(**details)
        if not busy:

            def acknowledge(state):
                saved = state["workspaces"][self.workspace]
                if saved.get("file_generation", 0) == generation and not any(
                    record["file_operation"].get("mutation")
                    for key, record in state["writers"].items()
                    if key != self.writer
                    and record.get("workspace") == self.workspace
                    and record.get("file_operation")
                ):
                    saved["file_backup_required"] = False

            self.catalogue.change(acknowledge)
        return not busy

    def _work(self):
        while not self.stopping.is_set():
            try:
                self.interval = self.catalogue.read()["workspaces"][self.workspace][
                    "policy"
                ]["save_interval"]
            except Exception:
                pass  # Keep the last known interval during transient storage errors.
            self.wake.wait(self.interval)
            self.wake.clear()
            if self.stopping.is_set():
                break
            with self.lock:
                generation = self.requested
                self.attempt_token = self.request_token
            success = False
            try:
                success = self.save()
            except Exception as exc:
                try:
                    self.status(
                        state="FAILED",
                        error_type=type(exc).__name__,
                        attempt_request=self.attempt_token,
                    )
                except Exception:
                    pass  # Existing volume/head remain intact if bookkeeping fails.
            with self.lock:
                self.completed, self.complete_save = generation, success

    def start(self):
        self.worker.start()
        self.request()

    def request(self, token=None):
        with self.lock:
            if token is not None:
                self.request_token = token
            self.requested += 1
            generation = self.requested
        self.wake.set()
        return generation

    def succeeded(self, generation):
        with self.lock:
            return self.completed >= generation and self.complete_save

    def close(self):
        self.stopping.set()
        self.wake.set()
        if self.worker.ident is not None:
            self.worker.join(timeout=2)
        # A forced container exit may interrupt upload. The independent volume
        # remains mounted by surviving jobs and can be remounted by a new host.
