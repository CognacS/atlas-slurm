"""Exercise live file behavior through the same request boundary as both routes."""

import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_commands
import slurm_atlas.storage.live_files as live_files
from slurm_atlas.cli.app import parser, dispatch
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.live_backup import initialize, SharedBackup, MARKER
from slurm_atlas.storage.shared import (
    storage_config,
    active_operations,
    backup_allowed,
)
from slurm_atlas.storage.volume_files import operate, normalize, install
from slurm_atlas.cli.completion import shell_arguments, WorkspaceCompleter
from prompt_toolkit.document import Document


class LiveFilesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.service, self.workspace = self.fixture.s, self.fixture.ws
        self.catalogue = self.service.catalogue
        self.mount = Path(self.fixture.temp.name) / "mount"
        self.mount.mkdir()
        self.storage = {
            **storage_config("test-claim", self.workspace),
            "mount": str(self.mount),
            "root": str(self.mount / self.workspace),
            "verified": True,
        }
        p = patch("pathlib.Path.is_mount", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.root = initialize(self.catalogue, self.storage, self.workspace)
        self.catalogue.change(
            lambda s: s["workspaces"][self.workspace].update(storage=self.storage)
        )
        self.writer, _ = self.catalogue.begin(self.workspace)
        self.addCleanup(self.catalogue.finish, self.writer)

    def operation(self, *arguments):
        args = parser().parse_args(["file", *arguments])
        args.cwd = "."
        return operate(self.root, args, self.catalogue, self.writer)

    def dispatch(self, *arguments):
        def execute(service, settings, host):
            with patch(
                "slurm_atlas.jobs.runner.object_store",
                return_value=self.service.objects,
            ):
                live_files.run(settings)

        with (
            patch("slurm_atlas.storage.live_files.host_for", return_value=None),
            patch("slurm_atlas.storage.live_files.launch", side_effect=execute),
        ):
            return dispatch(
                parser().parse_args(["file", *arguments]), self.fixture.core
            )

    def test_listing_uses_live_data_and_hides_marker(self):
        (self.root / "unsaved").write_text("hello")
        self.assertEqual([r["path"] for r in self.dispatch("ls")], ["unsaved"])
        self.assertIsNone(self.catalogue.read()["workspaces"][self.workspace]["head"])
        self.assertEqual(self.dispatch("stat", "unsaved")["size"], 5)

    def test_navigation_mutations_and_transfer_roundtrip(self):
        self.dispatch("mkdir", "data/sub", "-r")
        self.dispatch("cd", "data/sub")
        self.assertEqual(self.dispatch("pwd")["path"], "/data/sub")
        Path("input").write_bytes(b"first\nsecond\n")
        self.dispatch("upload", "input", "original")
        self.assertEqual(
            (self.root / "data/sub/original").read_bytes(), Path("input").read_bytes()
        )
        self.dispatch("cp", "original", "copy")
        self.dispatch("mv", "copy", "moved")
        self.dispatch("download", "moved", "received")
        self.assertEqual(Path("received").read_bytes(), Path("input").read_bytes())
        self.dispatch("rm", "original")
        self.assertFalse((self.root / "data/sub/original").exists())
        saved = self.catalogue.read()["workspaces"][self.workspace]
        self.assertFalse(saved["file_backup_required"])
        self.assertIn("data/sub/moved", self.catalogue.manifest(saved["head"])["files"])
        self.assertFalse(active_operations(self.catalogue.read(), self.workspace))

    def test_symlinks_and_workspace_root_cannot_be_traversed_or_replaced(self):
        outside = self.mount / "outside"
        outside.mkdir()
        (outside / "secret").write_text("untouched")
        (self.root / "link").symlink_to(outside, target_is_directory=True)
        for path in ("link/secret", "link/../other", MARKER):
            with self.subTest(path=path), self.assertRaises((AtlasError, OSError)):
                normalize(self.root, path, ".")
        for command in (
            ("rm", "/", "-r"),
            ("rm", MARKER),
            ("cd", "link"),
            ("cat", "link"),
        ):
            with (
                self.subTest(command=command),
                self.assertRaises((AtlasError, OSError)),
            ):
                self.operation(*command)
        self.operation("rm", "link")
        self.assertEqual((outside / "secret").read_text(), "untouched")

    def test_force_recursive_flags_and_overlapping_copy(self):
        (self.root / "file").write_text("one")
        (self.root / "existing").write_text("two")
        with self.assertRaises(AtlasError):
            self.operation("cp", "file", "existing")
        self.operation("cp", "file", "existing", "--force")
        self.assertEqual((self.root / "existing").read_text(), "one")
        self.operation("mkdir", "dir/sub", "-r")
        with self.assertRaises(AtlasError):
            self.operation("cp", "dir", "dir/sub/other", "-r")
        with self.assertRaises(AtlasError):
            self.operation("rm", "dir")
        self.operation("cp", "dir", "dir2", "-r")
        self.operation("rm", "dir2", "-r")
        self.assertTrue((self.root / "dir/sub").is_dir())

    def test_exclusive_install_does_not_overwrite_existing_directory(self):
        (self.root / "target").mkdir()
        source = self.mount / "source"
        source.mkdir()
        (source / "file").write_text("hello")
        with self.assertRaises(AtlasError):
            install(self.root, "target", source, force=False, recursive=True)
        self.assertFalse((self.root / "target/file").exists())

    def test_download_directory_symlinks_and_tail_zero(self):
        self.operation("mkdir", "dir")
        (self.root / "dir/file").write_text("one\ntwo\n")
        (self.root / "dir/link").symlink_to("file")
        self.dispatch("download", "dir", "received", "-r")
        self.assertTrue(Path("received/link").is_symlink())
        self.assertEqual(Path("received/file").read_text(), "one\ntwo\n")
        result = self.operation("tail", "dir/file", "-n", "0")
        self.assertEqual(result["transfer"]["entry"]["size"], 0)

    def test_dirty_changes_remain_protected_if_checkpoint_fails(self):
        with patch.object(
            SharedBackup, "save", side_effect=AtlasError("backup unavailable")
        ):
            with self.assertRaisesRegex(AtlasError, "backup unavailable"):
                self.dispatch("mkdir", "changed")
        self.assertTrue((self.root / "changed").is_dir())
        self.assertTrue(
            self.catalogue.read()["workspaces"][self.workspace]["file_backup_required"]
        )

    def test_lost_acknowledgement_is_not_replayed_and_pin_is_retained(self):
        with (
            patch("slurm_atlas.storage.live_files.host_for", return_value=None),
            patch(
                "slurm_atlas.storage.live_files.launch",
                side_effect=TimeoutError("lost response"),
            ) as launch,
        ):
            with self.assertRaisesRegex(AtlasError, "not retried"):
                dispatch(
                    parser().parse_args(["file", "mkdir", "uncertain"]),
                    self.fixture.core,
                )
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(
            len(active_operations(self.catalogue.read(), self.workspace)), 1
        )
        with self.assertRaisesRegex(AtlasError, "active or uncertain"):
            self.catalogue.idle(self.catalogue.read(), self.workspace)

    def test_completed_lost_response_releases_pin_without_replay(self):
        writer, _ = self.catalogue.begin(self.workspace)
        self.catalogue.change(
            lambda s: s["writers"][writer].update(
                file_operation={"command": "mkdir", "client_lost": True}
            )
        )
        self.service.objects.put(live_files.result_key(writer), b'{"result": {}}')
        live_files.recover_finished(self.service, self.workspace)
        self.assertNotIn(writer, self.catalogue.read()["writers"])

    def test_backup_cannot_clear_dirty_flag_while_another_mutation_runs(self):
        self.catalogue.change(
            lambda s: (
                s["workspaces"][self.workspace].update(file_backup_required=True),
                s["writers"][self.writer].update(file_operation={"mutation": True}),
            )
        )
        other, _ = self.catalogue.begin(self.workspace)
        self.addCleanup(self.catalogue.finish, other)
        SharedBackup(self.catalogue, self.workspace, self.root, other).save()
        self.assertTrue(
            self.catalogue.read()["workspaces"][self.workspace]["file_backup_required"]
        )

    def test_active_transfer_is_not_unpinned_by_another_client(self):
        writer, _ = self.catalogue.begin(self.workspace)
        self.addCleanup(self.catalogue.finish, writer)
        self.catalogue.change(
            lambda s: s["writers"][writer].update(
                file_operation={"command": "download"}
            )
        )
        self.service.objects.put(live_files.result_key(writer), b'{"result": {}}')
        live_files.recover_finished(self.service, self.workspace)
        self.assertIn(writer, self.catalogue.read()["writers"])

    def test_absolute_operands_work_with_a_stale_virtual_directory(self):
        self.dispatch("mkdir", "old")
        self.dispatch("cd", "old")
        (self.root / "old").rmdir()
        Path("input").write_text("hello")
        self.dispatch("upload", "input", "/new")
        self.dispatch("download", "/new", "received")
        self.assertEqual(Path("received").read_text(), "hello")
        self.dispatch("cd", "/")
        self.assertEqual(self.dispatch("pwd")["path"], "/")

    def test_recursive_mkdir_checks_symlink_before_dotdot(self):
        (self.root / "link").symlink_to(self.mount, target_is_directory=True)
        with self.assertRaises((AtlasError, OSError)):
            self.operation("mkdir", "link/../created", "-r")
        self.assertFalse((self.root / "created").exists())

    def test_shared_checkpoint_excludes_private_transfer_staging(self):
        (self.root / ".atlas-transfer-pending").write_text("partial")
        (self.root / "real").write_text("content")
        backup = SharedBackup(self.catalogue, self.workspace, self.root, self.writer)
        self.assertTrue(backup.save())
        self.assertNotIn(".atlas-transfer-pending", backup.previous)
        self.assertIn("real", backup.previous)

    def test_draining_workspace_rejects_file_request_before_execution(self):
        self.catalogue.change(
            lambda s: (
                s["workspaces"][self.workspace].update(active_host="host"),
                s.setdefault("hosts", {}).update({"host": {"state": "DRAINING"}}),
            )
        )
        with (
            patch("slurm_atlas.storage.live_files.host_for", return_value=None),
            patch("slurm_atlas.storage.live_files.launch") as launch,
        ):
            with self.assertRaisesRegex(AtlasError, "draining"):
                self.dispatch("mkdir", "blocked")
        launch.assert_not_called()
        self.assertFalse(active_operations(self.catalogue.read(), self.workspace))

    def test_stopped_host_helper_can_checkpoint_but_cannot_replace_live_backup(self):
        self.catalogue.change(
            lambda s: (
                s["workspaces"][self.workspace].update(active_host="host"),
                s.setdefault("hosts", {}).update({"host": {"state": "STOPPED"}}),
            )
        )
        self.dispatch("mkdir", "after-stop")
        saved = self.catalogue.read()["workspaces"][self.workspace]
        self.assertIn("after-stop", self.catalogue.manifest(saved["head"])["files"])
        self.assertFalse(saved["file_backup_required"])
        self.catalogue.change(lambda s: s["hosts"]["host"].update(state="READY"))
        self.assertFalse(
            backup_allowed(self.catalogue.read(), self.workspace, self.writer)
        )

    def test_duplicate_runtime_does_not_acknowledge_an_active_mutation(self):
        import time

        writer, _ = self.catalogue.begin(self.workspace)
        self.addCleanup(self.catalogue.finish, writer)
        self.catalogue.change(
            lambda s: s["writers"][writer].update(
                file_operation={
                    "command": "mkdir",
                    "mutation": True,
                    "started": time.time(),
                }
            )
        )
        settings = {
            "writer": writer,
            "workspace": self.workspace,
            "deadline": time.time() + 60,
            "storage": self.storage,
            "arguments": {"file_command": "mkdir"},
        }
        with (
            patch(
                "slurm_atlas.jobs.runner.object_store",
                return_value=self.service.objects,
            ),
            patch("slurm_atlas.storage.volume_files.operate") as operation,
        ):
            self.assertEqual(live_files.run(settings), 1)
        operation.assert_not_called()
        self.assertIsNone(self.service.objects.get(live_files.result_key(writer)))

    def test_completed_cpu_helper_is_not_stopped_again(self):
        writer, _ = self.catalogue.begin(self.workspace)
        self.addCleanup(self.catalogue.finish, writer)
        self.catalogue.change(
            lambda s: s["writers"][writer].update(file_operation={"command": "ls"})
        )
        settings = {
            "writer": writer,
            "workspace": self.workspace,
            "storage": self.storage,
        }
        run = SimpleNamespace(
            id="native-helper",
            status=SimpleNamespace(state="COMPLETED"),
            refresh=lambda: None,
        )

        def submit(*args, **kwargs):
            self.service.objects.put(live_files.result_key(writer), b'{"result": []}')
            self.assertEqual(kwargs["shared_claim"], "test-claim")
            return run, "function"

        with (
            patch.object(self.fixture.core, "submit", side_effect=submit),
            patch.object(self.fixture.core, "stop", create=True) as stop,
        ):
            live_files.launch(self.service, settings, host=None)
        stop.assert_not_called()

    def test_partial_forced_directory_copy_preserves_original_backup(self):
        source = self.mount / "source"
        source.mkdir()
        (source / "new").write_text("replacement")
        (self.root / "target").mkdir()
        (self.root / "target/original").write_text("keep me")
        import slurm_atlas.storage.volume_files as volume_files

        original = volume_files.copy_into

        def fail(staged, parent, name):
            if name == "new":
                raise OSError("disk full")
            return original(staged, parent, name)

        with patch("slurm_atlas.storage.volume_files.copy_into", side_effect=fail):
            with self.assertRaisesRegex(AtlasError, "original destination retained"):
                install(self.root, "target", source, force=True, recursive=True)
        backups = list(self.root.glob(".atlas-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "original").read_text(), "keep me")
        backup = SharedBackup(self.catalogue, self.workspace, self.root, self.writer)
        self.assertTrue(backup.save())
        self.assertIn(backups[0].name + "/original", backup.previous)


class InterfaceTests(unittest.TestCase):
    def test_remote_parser_and_completion_only_offer_slurm_and_authentication(self):
        with patch(
            "slurm_atlas.common.config.read", return_value={"remote_host": "host"}
        ):
            definitions = parser()
            self.assertIn("sbatch", definitions.atlas_commands)
            self.assertIn("login", definitions.atlas_commands)
            self.assertNotIn("file", definitions.atlas_commands)
            self.assertNotIn("host", definitions.atlas_commands)
            self.assertNotIn("build", definitions.format_help())
            with (
                self.assertRaises(SystemExit),
                patch("sys.stderr", new_callable=io.StringIO),
            ):
                definitions.parse_args(["file", "ls"])
            self.assertEqual(shell_arguments("ls"), ["ls"])
            self.assertEqual(shell_arguments("help squeue"), ["squeue", "--help"])
            completions = {
                c.text
                for c in WorkspaceCompleter().get_completions(
                    Document(""), SimpleNamespace()
                )
            }
            self.assertNotIn("cd", completions)
            self.assertIn("squeue", completions)

    def test_local_installation_remains_complete_without_project_selection(self):
        with patch(
            "slurm_atlas.common.config.read", side_effect=AtlasError("no selection")
        ):
            self.assertIn("host", parser().atlas_commands)
            self.assertIn("file", parser().atlas_commands)
            self.assertEqual(shell_arguments("ls"), ["file", "ls"])
