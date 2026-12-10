"""One host checkpoints a live shared tree; the volume remains authoritative."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time

from .errors import AtlasError
from .filesystem import capture, restore
from .shared_workspace import prepare
from .workspace import conflicts_with_tree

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
    manifest = catalogue.manifest(snapshot["workspaces"][workspace]["head"])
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
        self.worker = threading.Thread(target=self._work, daemon=True)

    def status(self, **values):
        def update(state):
            ref = self.catalogue.require_writer(state, self.writer)
            if ref["workspace"] != self.workspace:
                raise AtlasError("Backup writer/workspace mismatch")
            from .shared_workspace import backup_allowed

            if not backup_allowed(state, self.workspace, self.writer):
                raise AtlasError("Backup host was replaced; volume files were retained")
            state["workspaces"][self.workspace].setdefault("backup", {}).update(values)

        self.catalogue.change(update)

    def save(self):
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
            )
            return False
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
        }
        if not busy:
            details["last_complete"] = now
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
            self.wake.wait(self.interval)
            self.wake.clear()
            if self.stopping.is_set():
                break
            with self.lock:
                generation = self.requested
            success = False
            try:
                success = self.save()
            except Exception as exc:
                try:
                    self.status(state="FAILED", error_type=type(exc).__name__)
                except Exception:
                    pass  # Existing volume/head remain intact if bookkeeping fails.
            with self.lock:
                self.completed, self.complete_save = generation, success

    def start(self):
        self.worker.start()
        self.request()

    def request(self):
        with self.lock:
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
