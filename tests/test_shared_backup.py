"""Volume-authoritative recovery and one-writer incremental artifact checkpoints."""

from pathlib import Path
import unittest
from unittest.mock import patch

import test_commands
from slurm_atlas import config
from slurm_atlas.cli import dispatch, parser
from slurm_atlas.errors import AtlasError
from slurm_atlas.filesystem import restore
from slurm_atlas.shared_backup import initialize, SharedBackup, MARKER
from slurm_atlas.shared_workspace import storage_config
from slurm_atlas.script import Request


class SharedBackupTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.catalogue = self.fixture.s.catalogue
        self.workspace = self.fixture.ws
        self.mount = Path(self.fixture.temp.name) / "mounted"
        self.mount.mkdir()
        self.storage = {
            **storage_config("durable", self.workspace),
            "mount": str(self.mount),
            "root": str(self.mount / self.workspace),
        }
        self.root = Path(self.storage["root"])
        p = patch("pathlib.Path.is_mount", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        initialize(self.catalogue, self.storage, self.workspace)
        self.writer, _ = self.catalogue.begin(self.workspace, "host-test")
        self.backup = SharedBackup(
            self.catalogue, self.workspace, self.root, self.writer
        )

    def test_changed_files_only_deletions_and_marker_exclusion(self):
        (self.root / "dataset").write_bytes(b"data")
        (self.root / "checkpoint").write_bytes(b"first")
        self.assertTrue(self.backup.save())
        first = self.catalogue.read()["workspaces"][self.workspace]["head"]
        objects = self.fixture.core.storage
        blobs = set(objects.list("objects/"))
        self.assertNotIn(MARKER, self.catalogue.manifest(first)["files"])
        self.assertTrue(self.backup.save())
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["head"], first
        )
        self.assertEqual(set(objects.list("objects/")), blobs)
        (self.root / "checkpoint").write_bytes(b"second")
        self.backup.save()
        self.assertEqual(len(set(objects.list("objects/")) - blobs), 1)
        (self.root / "dataset").unlink()
        self.backup.save()
        saved = self.catalogue.read()["workspaces"][self.workspace]
        self.assertNotIn("dataset", self.catalogue.manifest(saved["head"])["files"])
        self.assertEqual(saved["backup"]["state"], "SAVED")

    def test_host_crash_recovery_does_not_overwrite_unsaved_volume_files(self):
        (self.root / "checkpoint").write_text("saved")
        self.backup.save()
        (self.root / "checkpoint").write_text("newer unsaved volume data")
        initialize(self.catalogue, self.storage, self.workspace)
        self.assertEqual(
            (self.root / "checkpoint").read_text(), "newer unsaved volume data"
        )
        self.catalogue.finish(self.writer)
        writer, _ = self.catalogue.begin(self.workspace, "replacement")
        replacement = SharedBackup(self.catalogue, self.workspace, self.root, writer)
        replacement.save()
        head = self.catalogue.read()["workspaces"][self.workspace]["head"]
        destination = self.mount / "readback"
        restore(destination, self.catalogue.manifest(head), self.catalogue.objects)
        self.assertEqual(
            (destination / "checkpoint").read_text(), "newer unsaved volume data"
        )

    def test_new_empty_volume_root_restores_saved_tree_before_marker(self):
        (self.root / "checkpoint").write_text("saved")
        self.backup.save()
        alternate = {**self.storage, "root": str(self.mount / "restored")}
        initialized = initialize(self.catalogue, alternate, self.workspace)
        self.assertEqual((initialized / "checkpoint").read_text(), "saved")
        self.assertTrue((initialized / MARKER).exists())

    def test_failed_restore_does_not_publish_partial_initialized_directory(self):
        alternate = {**self.storage, "root": str(self.mount / "failed")}
        with patch(
            "slurm_atlas.shared_backup.restore", side_effect=OSError("failed download")
        ):
            with self.assertRaises(OSError):
                initialize(self.catalogue, alternate, self.workspace)
        self.assertFalse(Path(alternate["root"]).exists())
        self.assertFalse(list(self.mount.glob(".atlas-restore-*")))

    def test_missing_mount_never_falls_back_to_container_directory(self):
        alternate = {**self.storage, "root": str(self.mount / "missing")}
        with (
            patch("pathlib.Path.is_mount", return_value=False),
            self.assertRaises(AtlasError),
        ):
            initialize(self.catalogue, alternate, self.workspace)
        self.assertFalse(Path(alternate["root"]).exists())

    def test_unknown_existing_directory_is_never_overwritten(self):
        alternate = {**self.storage, "root": str(self.mount / "unknown")}
        directory = Path(alternate["root"])
        directory.mkdir()
        (directory / "user-file").write_text("keep")
        with self.assertRaises(AtlasError):
            initialize(self.catalogue, alternate, self.workspace)
        self.assertEqual((directory / "user-file").read_text(), "keep")

    def test_failed_upload_preserves_backup_head_and_live_files(self):
        (self.root / "checkpoint").write_text("first")
        self.backup.save()
        head = self.backup.head
        (self.root / "checkpoint").write_text("newer")
        with (
            patch.object(self.catalogue, "blob", side_effect=OSError("upload failed")),
            self.assertRaises(OSError),
        ):
            self.backup.save()
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["head"], head
        )
        self.assertEqual((self.root / "checkpoint").read_text(), "newer")

    def test_external_head_change_never_silently_merges_two_authoritative_trees(self):
        (self.root / "checkpoint").write_text("first")
        self.backup.save()
        stale = self.backup.head
        writer, _ = self.catalogue.begin(self.workspace, "other")
        other = SharedBackup(self.catalogue, self.workspace, self.root, writer)
        (self.root / "checkpoint").write_text("second")
        other.save()
        self.assertNotEqual(other.head, stale)
        with self.assertRaises(AtlasError):
            self.backup.save()
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["head"], other.head
        )

    def test_changing_files_are_not_a_complete_shutdown_backup(self):
        with patch(
            "slurm_atlas.shared_backup.capture", return_value=({}, ["active-file"])
        ):
            self.assertFalse(self.backup.save())
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["backup"]["state"],
            "PARTIAL",
        )

    def test_project_default_registration_is_remote_and_does_not_allocate_storage(self):
        before = config.read()
        result = dispatch(
            parser().parse_args(["storage", "use", "durable"]), self.fixture.core
        )
        self.assertEqual(result["claim"], "durable")
        self.assertEqual(config.read(), before)
        self.assertFalse(self.fixture.core.submissions)

    def test_draining_workspace_rejects_new_compute_submissions(self):
        self.catalogue.change(
            lambda state: state.setdefault("hosts", {}).update(
                {"host": {"workspace": self.workspace, "state": "DRAINING"}}
            )
        )
        with self.assertRaises(AtlasError):
            self.fixture.s.submit(Request(), argv=["true"])
        self.assertFalse(self.fixture.core.submissions)

    def test_shared_checkpoint_policy_can_be_configured_without_mutating_live_files(
        self,
    ):
        self.catalogue.change(
            lambda state: state["workspaces"][self.workspace].update(
                storage=self.storage
            )
        )
        before = (self.root / MARKER).read_text()
        result = dispatch(
            parser().parse_args(
                ["file", "snapshots", "configure", "--save-interval", "60"]
            ),
            self.fixture.core,
        )
        self.assertEqual(result["save_interval"], 60)
        self.assertEqual((self.root / MARKER).read_text(), before)

    def test_stop_intent_blocks_submissions_before_native_query_returns(self):
        self.catalogue.change(
            lambda state: state.setdefault("hosts", {}).update(
                {
                    "host": {
                        "workspace": self.workspace,
                        "state": "READY",
                        "cancel": True,
                    }
                }
            )
        )
        with self.assertRaises(AtlasError):
            self.fixture.s.submit(Request(), argv=["true"])
        self.assertFalse(self.fixture.core.submissions)

    def test_missing_workspace_is_not_recreated_under_active_jobs(self):
        alternate = {**self.storage, "root": str(self.mount / "lost")}
        self.catalogue.change(
            lambda state: state["jobs"].update(
                {"job": {"workspace": self.workspace, "state": "RUNNING"}}
            )
        )
        with self.assertRaises(AtlasError):
            initialize(self.catalogue, alternate, self.workspace)
        self.assertFalse(Path(alternate["root"]).exists())

    def test_fenced_old_host_cannot_overwrite_replacement_backup_status(self):
        self.backup.save()
        before = self.catalogue.read()["workspaces"][self.workspace]["backup"]
        self.catalogue.finish(self.writer)
        with self.assertRaises(AtlasError):
            self.backup.status(state="FAILED")
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["backup"], before
        )

    def test_background_failure_can_be_retried_without_stopping_the_host(self):
        import threading

        first, second = threading.Event(), threading.Event()
        attempts = []

        def save():
            attempts.append(1)
            if len(attempts) == 1:
                first.set()
                raise OSError("private backend diagnostic")
            second.set()
            return True

        self.backup.interval = 60
        with patch.object(self.backup, "save", side_effect=save):
            self.backup.worker.start()
            try:
                self.backup.request()
                self.assertTrue(first.wait(2))
                ticket = self.backup.request()
                self.assertTrue(second.wait(2))
            finally:
                self.backup.close()
        self.assertTrue(self.backup.succeeded(ticket))
        self.assertNotIn("private backend diagnostic", str(self.catalogue.read()))

    def test_multiple_requests_are_serialized_and_latest_request_is_acknowledged(self):
        import threading

        entered, release, completed = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        calls = []

        def save():
            calls.append(1)
            if len(calls) == 1:
                entered.set()
                release.wait(2)
            else:
                completed.set()
            return True

        self.backup.interval = 60
        with patch.object(self.backup, "save", side_effect=save):
            self.backup.worker.start()
            try:
                self.backup.request()
                self.assertTrue(entered.wait(2))
                self.backup.request()
                ticket = self.backup.request()
                release.set()
                self.assertTrue(completed.wait(2))
            finally:
                release.set()
                self.backup.close()
        self.assertEqual(len(calls), 2)
        self.assertTrue(self.backup.succeeded(ticket))

    def test_replaced_host_cannot_publish_even_before_its_old_writer_is_removed(self):
        self.backup.save()
        head = self.backup.head
        self.catalogue.change(
            lambda state: state["workspaces"][self.workspace].update(
                active_host="replacement"
            )
        )
        with self.assertRaises(AtlasError):
            self.backup.save()
        with self.assertRaises(AtlasError):
            self.catalogue.publish(
                self.workspace,
                self.writer,
                self.backup.previous,
                {},
                expected_head=head,
            )
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["head"], head
        )

    def test_concurrent_directory_changes_do_not_publish_a_conflicted_backup(self):
        (self.root / "checkpoint").write_text("saved")
        self.backup.save()
        head = self.backup.head
        with patch(
            "slurm_atlas.shared_backup.capture",
            return_value=(
                {"missing-parent/file": {"type": "file"}},
                ["missing-parent"],
            ),
        ):
            self.assertFalse(self.backup.save())
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["head"], head
        )
        self.assertFalse(self.catalogue.manifest(head)["conflicts"])
        self.assertEqual(
            self.catalogue.read()["workspaces"][self.workspace]["backup"]["state"],
            "PARTIAL",
        )
