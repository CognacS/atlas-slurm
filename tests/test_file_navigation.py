"""Remote navigation is local state; local transfer paths and jobs stay unchanged."""

import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from prompt_toolkit.document import Document
import test_commands
import slurm_atlas.cli.app as cli
import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.storage.paths import prompt_directory
from slurm_atlas.cli.output import text
from slurm_atlas.cli.completion import shell_arguments, WorkspaceCompleter


class FileNavigationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.command = self.fixture.command
        self.s = self.fixture.s
        self.command("file", "mkdir", "data/sub", "-r")
        Path("local.txt").write_text("hello\nworld\n")
        self.command("file", "upload", "local.txt", "data/one.txt")

    def test_cd_pwd_and_local_persistence(self):
        remote_before = self.s.catalogue.read()
        local_before = Path.cwd()
        self.assertEqual(self.command("file", "pwd")["path"], "/")
        self.command("file", "cd", "data")
        self.assertEqual(self.command("file", "pwd")["path"], "/data")
        self.assertEqual(prompt_directory(config.read()), "/data")
        self.assertEqual(Path.cwd(), local_before)
        self.assertEqual(self.s.catalogue.read(), remote_before)
        self.assertEqual(config.read()["project"], "test")

    def test_parent_and_absolute_paths_are_workspace_rooted(self):
        self.command("file", "cd", "data/sub")
        self.command("file", "cd", "..")
        self.assertEqual(self.command("file", "pwd")["path"], "/data")
        self.command("file", "cd", "../../../../")
        self.assertEqual(self.command("file", "pwd")["path"], "/")
        self.command("file", "cd", "/data/sub")
        self.command("file", "cd")
        self.assertEqual(self.command("file", "pwd")["path"], "/")

    def test_relative_listing_stat_and_remote_copy_move_remove(self):
        self.command("file", "cd", "data")
        self.assertEqual(
            {r["path"] for r in self.command("file", "ls")}, {"sub", "one.txt"}
        )
        self.assertEqual(self.command("file", "stat", "one.txt")["size"], 12)
        self.command("file", "cp", "one.txt", "two.txt")
        self.command("file", "mv", "two.txt", "sub/moved.txt")
        self.assertEqual(
            self.command("file", "stat", "/data/sub/moved.txt")["type"], "file"
        )
        self.command("file", "rm", "sub/moved.txt")
        with self.assertRaises(AtlasError):
            self.command("file", "stat", "sub/moved.txt")

    def test_upload_and_download_keep_host_paths_local(self):
        self.command("file", "cd", "data/sub")
        self.command("file", "upload", "local.txt", "uploaded.txt")
        self.command("file", "download", "uploaded.txt", "downloaded.txt")
        self.assertEqual(Path("downloaded.txt").read_text(), "hello\nworld\n")
        self.assertEqual(
            self.command("file", "stat", "/data/sub/uploaded.txt")["size"], 12
        )

    def test_non_directory_and_missing_cd_do_not_change_selection(self):
        for path in ("data/one.txt", "missing"):
            with self.subTest(path=path), self.assertRaises(AtlasError):
                self.command("file", "cd", path)
        self.assertEqual(self.command("file", "pwd")["path"], "/")

    def test_symlink_traversal_and_cd_are_rejected(self):
        Path("local-link").symlink_to("data")
        self.command("file", "upload", "local-link", "link")
        for path in ("link", "link/sub", "link/../data"):
            with self.subTest(path=path), self.assertRaises(AtlasError):
                self.command("file", "cd", path)

    def test_stale_directory_does_not_redirect_relative_mutations(self):
        self.command("file", "cd", "data/sub")
        self.command("file", "rm", "/data/sub", "-r")
        with self.assertRaises(AtlasError):
            self.command("file", "mkdir", "unexpected")
        self.command("file", "cd", "/")
        self.assertEqual(self.command("file", "pwd")["path"], "/")
        self.assertNotIn(
            "unexpected",
            self.s.catalogue.manifest(
                self.s.catalogue.read()["workspaces"][self.fixture.ws]["head"]
            )["files"],
        )

    def test_workspace_selection_remembers_separate_directories(self):
        self.command("file", "cd", "data")
        self.command("workspace", "create", "other")
        self.assertEqual(self.command("file", "pwd")["path"], "/")
        self.command("workspace", "use", "main")
        self.assertEqual(self.command("file", "pwd")["path"], "/data")

    def test_cd_does_not_change_submitted_job_root(self):
        self.command("file", "cd", "data")
        key = self.s.submit(test_commands.Request(), argv=["true"])
        self.assertEqual(self.s.job(key)["root"], "/workspace")

    def test_root_cannot_be_removed_or_replaced(self):
        for args in (("rm", "/", "-r"), ("upload", "local.txt", "/", "--force")):
            with self.subTest(args=args), self.assertRaises(AtlasError):
                self.command("file", *args)

    def test_find_glob_type_and_du_are_metadata_only(self):
        self.command("file", "cd", "data")
        manifest = self.s.catalogue.manifest(
            self.s.catalogue.read()["workspaces"][self.fixture.ws]["head"]
        )
        blobs = {e.get("blob") for e in manifest["files"].values()} - {None}
        get = self.s.objects.get

        def metadata_only(key):
            if key in blobs:
                raise AssertionError("Unexpected content download")
            return get(key)

        with patch.object(self.s.objects, "get", side_effect=metadata_only):
            self.assertEqual(
                [
                    r["path"]
                    for r in self.command(
                        "file", "find", ".", "--name", "*.txt", "--type", "f"
                    )
                ],
                ["one.txt"],
            )
            self.assertEqual(
                self.command("file", "du", "-s"), [{"path": ".", "bytes": 12}]
            )
            rows = self.command("file", "du")
            self.assertIn({"path": "sub", "bytes": 0}, rows)

    def test_empty_directory_and_file_find(self):
        self.assertEqual(self.command("file", "ls", "data/sub"), [])
        self.assertEqual(
            self.command("file", "find", "data/one.txt")[0]["path"], "data/one.txt"
        )

    def test_completion_paths_follow_cwd_and_quote_spaces(self):
        self.command("file", "mkdir", "data/with space")
        self.command("file", "cd", "data")
        completer = WorkspaceCompleter()
        with (
            patch("slurm_atlas.backend.core.Core", return_value=self.fixture.core),
            patch("slurm_atlas.jobs.service.Service", return_value=self.s),
        ):
            self.assertEqual([c.text for c in completer.paths("o", False)], ["one.txt"])
            self.assertEqual(
                [c.text for c in completer.paths("with", True)], ["'with space/'"]
            )
            self.assertEqual(
                [c.text for c in completer.paths("/data/o", False)], ["/data/one.txt"]
            )

    def test_tail_f_never_selects_another_workspace_job(self):
        jobs = {
            "wrong": {
                "workspace": "other-workspace",
                "output_paths": {"stdout": "new.log"},
                "log_created": 999,
            },
            "correct": {
                "workspace": self.fixture.ws,
                "output_paths": {"stdout": "new.log"},
                "log_created": 1,
            },
        }
        with (
            patch.object(self.s.__class__, "jobs", return_value=jobs) as lookup,
            patch("slurm_atlas.storage.file_commands.follow") as follow,
        ):
            self.command("file", "tail", "-f", "new.log")
        follow.assert_called_once()
        self.assertEqual(follow.call_args.args[1], "correct")
        lookup.assert_called_once_with(history=False, reconcile=False)

    def test_selections_are_isolated_by_image(self):
        state = self.s.catalogue.read()
        self.s.catalogue.change(
            lambda s: s["images"].update({"other": state["images"]["cpu"]})
        )
        self.command("file", "cd", "data")
        self.command("image", "use", "other")
        self.command("workspace", "create", "main")
        self.assertEqual(self.command("file", "pwd")["path"], "/")
        self.command("image", "use", "cpu")
        self.assertEqual(self.command("file", "pwd")["path"], "/data")

    def test_conflicted_descendant_does_not_prevent_browsing_parent(self):
        workspace = self.s.catalogue.read()["workspaces"][self.fixture.ws]
        manifest = self.s.catalogue.manifest(workspace["head"])
        head = self.s.catalogue.save_manifest(
            manifest["files"],
            {"data/sub": {"base": {}, "variants": {"a": {}, "b": {}}}},
        )
        self.s.catalogue.change(
            lambda s: s["workspaces"][self.fixture.ws].update(head=head)
        )
        self.command("file", "cd", "data")
        self.assertEqual(self.command("file", "pwd")["path"], "/data")
        with self.assertRaises(AtlasError):
            self.command("file", "cd", "sub")
        self.assertEqual(self.command("file", "conflicts")[0]["path"], "sub")


class TerminalOutputTests(unittest.TestCase):
    def main_result(self, argv, value):
        with (
            patch("slurm_atlas.backend.core.Core"),
            patch.object(cli, "dispatch", return_value=value),
            patch("slurm_atlas.monitoring.auth.logout_command", return_value=value),
            patch("sys.stdout", io.StringIO()) as stdout,
        ):
            self.assertEqual(cli.main(argv), 0)
        return stdout.getvalue()

    def test_pwd_plain_cd_quiet_and_json_explicit(self):
        self.assertEqual(
            self.main_result(["file", "pwd"], {"path": "/data"}), "/data\n"
        )
        self.assertEqual(
            self.main_result(["file", "cd", "data"], {"path": "/data"}), ""
        )
        self.assertEqual(
            json.loads(self.main_result(["file", "pwd", "--json"], {"path": "/data"})),
            {"path": "/data"},
        )

    def test_default_dictionaries_are_human_details(self):
        output = self.main_result(["build"], {"image": "training", "revision": "v1"})
        self.assertIn("Image: training", output)
        self.assertNotIn("{", output)
        output = self.main_result(["--json", "build"], {"image": "training"})
        self.assertEqual(json.loads(output), {"image": "training"})

    def test_mutations_quiet_transfer_messages_readable(self):
        self.assertEqual(
            self.main_result(["file", "mkdir", "data"], {"generation": "internal"}), ""
        )
        self.assertEqual(
            self.main_result(
                ["file", "upload", "local", "remote"], {"generation": "internal"}
            ),
            "Uploaded local -> remote\n",
        )

    def test_listing_tree_stat_and_conflict_markers(self):
        row = {
            "path": "file",
            "type": "file",
            "size": 12,
            "mode": 0o644,
            "mtime_ns": 0,
            "depth": 1,
            "conflict": True,
        }
        self.assertEqual(self.main_result(["file", "ls"], [row]), "file [CONFLICT]\n")
        output = self.main_result(["file", "ls", "-l"], [row])
        self.assertIn("-rw-r--r--", output)
        self.assertIn("12B", output)
        self.assertIn("  file [CONFLICT]", self.main_result(["file", "tree"], [row]))
        self.assertIn("Size: 12B", self.main_result(["file", "stat", "file"], row))

    def test_json_is_available_after_non_streaming_command(self):
        for argv in (
            ["image", "list", "--json"],
            ["workspace", "list", "--json"],
            ["build", "--json"],
            ["init", "project", "--json"],
            ["logout", "--json"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(
                    json.loads(self.main_result(argv, {"status": "ok"})),
                    {"status": "ok"},
                )

    def test_tree_marks_conflicted_root(self):
        row = {"path": "file", "type": "file", "size": 1, "depth": 0, "conflict": True}
        self.assertIn(
            "file [CONFLICT]", self.main_result(["file", "tree", "file"], [row])
        )

    def test_destructive_commands_without_paths_fail_before_core(self):
        for argv in (["file", "rm", "-r"], ["file", "mkdir"]):
            with (
                patch("slurm_atlas.backend.core.Core") as core,
                patch("sys.stderr", io.StringIO()),
            ):
                self.assertEqual(cli.main(argv), 2)
            core.assert_not_called()

    def test_terminal_controls_in_metadata_are_escaped(self):
        self.assertEqual(text("name\x1b[31m\n"), "name\\x1b[31m\\n")

    def test_interactive_aliases_and_help(self):
        for name in (
            "cd",
            "pwd",
            "ls",
            "tree",
            "cat",
            "stat",
            "tail",
            "find",
            "du",
            "mkdir",
            "cp",
            "mv",
            "rm",
        ):
            self.assertEqual(shell_arguments(name + " path")[:2], ["file", name])
        self.assertEqual(shell_arguments("help ls"), ["file", "ls", "--help"])
        self.assertEqual(
            shell_arguments("srun python3 -c 'print(1)'"),
            ["srun", "python3", "-c", "print(1)"],
        )

    def test_command_completion_has_no_network_dependency(self):
        completer = WorkspaceCompleter()
        for raw, expected in (("sq", "squeue"), ("file p", "pwd"), ("fi", "file")):
            values = [c.text for c in completer.get_completions(Document(raw), None)]
            self.assertIn(expected, values)

    def test_offline_path_completion_fails_without_exposing_backend_errors(self):
        with patch("slurm_atlas.common.config.read", side_effect=OSError("secret")):
            self.assertEqual(list(WorkspaceCompleter().paths("", False)), [])
