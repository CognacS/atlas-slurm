"""VS Code probes stay offline; actual connections cannot reuse stale jobs."""

import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import slurm_atlas.ssh.legacy_editor_ssh as editor_ssh
from slurm_atlas.common.errors import AtlasError


class EditorSshTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.settings = self.home / ".ssh/atlas-last/slot/settings.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"project": "test"}))
        self.home_patch = patch(
            "slurm_atlas.ssh.legacy_editor_ssh.ssh_home", return_value=self.home
        )
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)

    def test_config_queries_do_not_connect_even_without_a_running_job(self):
        with patch("slurm_atlas.ssh.latest.prepare") as prepare:
            args = editor_ssh.configuration(["-G", "atlas-test-last"])
        prepare.assert_not_called()
        self.assertEqual(
            args,
            ["-F", str(self.settings.parent / "preview.conf"), "-G", "atlas-test-last"],
        )
        self.assertIn("Host atlas-test-last", Path(args[1]).read_text())

    def test_each_connection_refreshes_exact_target_and_uses_its_private_config(self):
        with patch("slurm_atlas.ssh.latest.prepare") as prepare:
            for _ in range(2):
                args = editor_ssh.configuration(
                    [
                        "-v",
                        "-T",
                        "-D",
                        "12345",
                        "-o",
                        "ConnectTimeout=30",
                        "atlas-test-last",
                        "sh",
                    ]
                )
        self.assertEqual(prepare.call_count, 2)
        prepare.assert_called_with(self.settings)
        self.assertEqual(args[:2], ["-F", str(self.settings.parent / "target.conf")])
        self.assertEqual(args[-2:], ["atlas-test-last", "sh"])

    def test_failed_resolution_never_executes_stale_configuration(self):
        (self.settings.parent / "target.conf").write_text("old target")
        with patch(
            "slurm_atlas.ssh.latest.prepare",
            side_effect=AtlasError("allocation has ended"),
        ):
            with self.assertRaisesRegex(AtlasError, "ended"):
                editor_ssh.configuration(["atlas-test-last"])

    def test_other_hosts_and_options_pass_through_unchanged(self):
        for args in (
            ["-V"],
            ["-G", "personal"],
            ["personal", "echo", "atlas-test-last"],
            ["-o", "HostName=atlas-test-last", "personal"],
        ):
            with self.subTest(args=args):
                self.assertEqual(editor_ssh.configuration(args), args)

    def test_option_parser_respects_values_combined_flags_and_custom_config(self):
        for args, host, query, expected in (
            (
                ["-vG", "atlas-test-last"],
                "atlas-test-last",
                True,
                ["-vG", "atlas-test-last"],
            ),
            (
                ["-G", "-F", "custom config", "atlas-test-last"],
                "atlas-test-last",
                True,
                ["-G", "atlas-test-last"],
            ),
            (
                ["-vFcustom", "atlas-test-last"],
                "atlas-test-last",
                False,
                ["-v", "atlas-test-last"],
            ),
            (
                ["-iidentity", "-o", "LogLevel=ERROR", "user@atlas-test-last"],
                "user@atlas-test-last",
                False,
                ["-iidentity", "-o", "LogLevel=ERROR", "user@atlas-test-last"],
            ),
            (["-F"], None, False, ["-F"]),
        ):
            with self.subTest(args=args):
                self.assertEqual(editor_ssh.invocation(args), (host, query, expected))

    def test_setup_cannot_consume_vscode_installer_from_standard_input(self):
        receiver = self.home / "ssh-receiver"
        receiver.write_text(
            "#!" + sys.executable + "\nimport sys\nsys.stdout.write(sys.stdin.read())\n"
        )
        receiver.chmod(0o700)
        code = (
            "import os; from pathlib import Path; from unittest.mock import patch; "
            "import slurm_atlas.ssh.legacy_editor_ssh as editor_ssh; "
            "\nwith patch('slurm_atlas.ssh.legacy_editor_ssh.ssh_home', return_value=Path("
            + repr(str(self.home))
            + ")), "
            "patch('slurm_atlas.ssh.latest.prepare', side_effect=lambda path: os.read(0, 65536)):\n"
            " editor_ssh.main(['--ssh', "
            + repr(str(receiver))
            + ", '--', 'atlas-test-last', 'sh'])"
        )
        installer = "echo VSCODE-INSTALLER-BEGIN\nprintf 'server ready\\n'\n"
        result = subprocess.run(
            [sys.executable, "-c", code],
            input=installer,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, installer)

    def test_ambiguous_account_entries_are_rejected(self):
        other = self.settings.parent.parent / "another/settings.json"
        other.parent.mkdir()
        other.write_text(self.settings.read_text())
        with self.assertRaisesRegex(AtlasError, "Several accounts"):
            editor_ssh.configuration(["atlas-test-last"])

    def test_launcher_executes_real_ssh_with_unchanged_remote_command(self):
        args = ["--ssh", "/usr/bin/ssh", "--", "personal", "echo --ssh sensitive"]
        with patch("slurm_atlas.ssh.legacy_editor_ssh.os.execv") as execute:
            editor_ssh.main(args)
        execute.assert_called_once_with(
            "/usr/bin/ssh", ["/usr/bin/ssh", "personal", "echo --ssh sensitive"]
        )
