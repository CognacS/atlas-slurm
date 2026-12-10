"""Remote SSH registration needs no hand editing, including JSONC settings."""

import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import slurm_atlas.ssh.legacy_editor_settings as editor
from slurm_atlas.common.errors import AtlasError


class EditorSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.path = self.home / "settings.json"
        self.paths = patch(
            "slurm_atlas.ssh.legacy_editor_settings.settings_paths",
            return_value=[self.path],
        )
        self.paths.start()
        self.addCleanup(self.paths.stop)
        self.remote = patch(
            "slurm_atlas.common.config.remote_interface", return_value=False
        )
        self.remote_mock = self.remote.start()
        self.addCleanup(self.remote.stop)
        self.launcher = patch(
            "slurm_atlas.ssh.legacy_editor_settings.ssh_launcher",
            return_value="/private/atlas-ssh",
        )
        self.launcher.start()
        self.addCleanup(self.launcher.stop)
        self.configuration = patch(
            "slurm_atlas.ssh.legacy_editor_settings.ssh_configuration",
            return_value="/private/editor-config",
        )
        self.configuration.start()
        self.addCleanup(self.configuration.stop)

    def load(self):
        return json.loads(editor.clean_jsonc(self.path.read_text()))

    def test_first_registration_creates_all_required_settings(self):
        self.assertEqual(editor.configure("atlas-project-last"), [str(self.path)])
        values = self.load()
        self.assertEqual(values["remote.SSH.path"], "/private/atlas-ssh")
        self.assertEqual(
            values["remote.SSH.serverInstallPath"],
            {"atlas-project-last": "/home/atlas"},
        )
        self.assertEqual(
            values["remote.SSH.remotePlatform"], {"atlas-project-last": "linux"}
        )
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_comments_nested_settings_and_other_hosts_are_preserved(self):
        original = """// User settings
{
  // Keep this explanation.
  "url": "https://example.com/a, }", /* braces {,} are comments */
  "editor.fontSize": 14,
  "remote.SSH.useLocalServer": true, // keep inline comment
  "remote.SSH.serverInstallPath": {
    // Other hosts have their own directory.
    "other-host": "/custom/server", // keep trailing comma
  },
  "remote.SSH.remotePlatform": {"other-host": "windows"},
  "nested": {"remote.SSH.useLocalServer": true,},
}
"""
        self.path.write_text(original)
        editor.configure("atlas-project-last")
        updated = self.path.read_text()
        for fragment in (
            "// Keep this explanation.",
            "/* braces {,} are comments */",
            "// keep inline comment",
            '"other-host": "/custom/server", // keep trailing comma',
            '"nested": {"remote.SSH.useLocalServer": true,}',
        ):
            self.assertIn(fragment, updated)
        values = self.load()
        self.assertEqual(values["url"], "https://example.com/a, }")
        self.assertEqual(
            values["remote.SSH.serverInstallPath"]["other-host"], "/custom/server"
        )
        self.assertEqual(values["remote.SSH.remotePlatform"]["other-host"], "windows")
        backup = self.path.with_name("settings.json.atlas-backup")
        self.assertEqual(backup.read_text(), original)
        self.assertEqual(editor.configure("atlas-project-last"), [])
        editor.configure("atlas-another-job")
        self.assertEqual(backup.read_text(), original)
        self.assertEqual(len(self.load()["remote.SSH.serverInstallPath"]), 3)

    def test_strings_escaping_and_bom_are_preserved(self):
        self.path.write_text(
            '\ufeff{"text": "a\\" /* not a comment */ // tail", "paths": ["a, }",],}'
        )
        editor.configure("atlas-test")
        self.assertTrue(self.path.read_text().startswith("\ufeff"))
        self.assertEqual(self.load()["paths"], ["a, }"])
        self.assertEqual(self.load()["text"], 'a" /* not a comment */ // tail')

    def test_comment_only_empty_object(self):
        self.path.write_text("{ /* retain this */\n}")
        editor.configure("atlas-test")
        self.assertIn("/* retain this */", self.path.read_text())
        self.assertEqual(self.load()["remote.SSH.path"], "/private/atlas-ssh")

    def test_malformed_settings_are_never_overwritten(self):
        for original in ('{"broken":', "[]", '{"remote.SSH.serverInstallPath": "bad"}'):
            with self.subTest(original=original):
                self.path.write_text(original)
                with self.assertRaises(AtlasError):
                    editor.configure("atlas-test")
                self.assertEqual(self.path.read_text(), original)

    def test_symlink_settings_are_not_modified(self):
        target = self.home / "dotfiles.json"
        target.write_text("{}")
        self.path.symlink_to(target)
        with self.assertRaisesRegex(AtlasError, "symbolic-link"):
            editor.configure("atlas-test")
        self.assertEqual(target.read_text(), "{}")

    def test_host_does_not_create_desktop_preferences(self):
        self.remote_mock.return_value = True
        self.assertEqual(editor.configure("atlas-test"), [])
        self.assertFalse(self.path.exists())

    def test_null_install_path_becomes_a_map(self):
        self.path.write_text('{"remote.SSH.serverInstallPath": null}')
        editor.configure("atlas-test")
        self.assertEqual(
            self.load()["remote.SSH.serverInstallPath"]["atlas-test"], "/home/atlas"
        )

    def test_native_paths_for_macos_linux_windows_and_portable(self):
        self.paths.stop()
        with (
            patch("pathlib.Path.home", return_value=self.home),
            patch.dict(os.environ, {}, clear=True),
        ):
            for platform, relative in (
                ("darwin", "Library/Application Support/Code/User/settings.json"),
                ("linux", ".config/Code/User/settings.json"),
                ("win32", "AppData/Roaming/Code/User/settings.json"),
            ):
                with self.subTest(platform=platform), patch("sys.platform", platform):
                    self.assertEqual(editor.settings_paths(), [self.home / relative])
            with patch.dict(
                os.environ, {"VSCODE_PORTABLE": str(self.home / "portable")}
            ):
                self.assertEqual(
                    editor.settings_paths(),
                    [self.home / "portable/user-data/User/settings.json"],
                )
            with (
                patch("sys.platform", "linux"),
                patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / "custom")}),
            ):
                self.assertEqual(
                    editor.settings_paths(),
                    [self.home / "custom/Code/User/settings.json"],
                )

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH is required")
    def test_generated_launcher_is_offline_for_queries_and_preserves_other_hosts(self):
        self.launcher.stop()
        self.configuration.stop()
        settings = self.home / ".ssh/atlas-last/slot/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"project": "test"}))
        with patch("slurm_atlas.ssh.access.ssh_home", return_value=self.home):
            launcher = editor.ssh_launcher(self.path, shutil.which("ssh"))
            again = editor.ssh_launcher(self.path, launcher)
            editor.ssh_configuration(launcher)
        self.assertEqual(launcher, again)
        environment = dict(os.environ, HOME=str(self.home))
        query = subprocess.run(
            [launcher, "-G", "atlas-test-last"],
            env=environment,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(query.returncode, 0, query.stderr)
        self.assertIn("hostname 127.0.0.1", query.stdout)
        personal = self.home / "personal.conf"
        personal.write_text("Host personal\n HostName example.org\n Port 2200\n")
        other = subprocess.run(
            [launcher, "-G", "-F", str(personal), "personal"],
            env=environment,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertIn("hostname example.org", other.stdout)
        self.assertIn("port 2200", other.stdout)

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH is required")
    def test_editor_config_never_executes_dynamic_matches_and_keeps_user_hosts(self):
        self.configuration.stop()
        settings = self.home / ".ssh/atlas-last/slot/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"project": "test"}))
        managed = self.home / ".ssh/atlas"
        managed.mkdir()
        marker = self.home / "NETWORK-SETUP-WAS-EXECUTED"
        (managed / "last-slot.conf").write_text(
            'Host atlas-test-last\nMatch originalhost atlas-test-last exec "touch '
            + str(marker)
            + '"\n HostName wrong.invalid\nHost *\n'
        )
        (managed / "host.conf").write_text("Host atlas-cpu\n HostName cpu.example\n")
        source = self.home / ".ssh/config"
        original = (
            'Include "'
            + str(managed / "*.conf")
            + '"\nHost personal\n HostName example.org\n Port 2200\n'
        )
        source.write_text(original)
        launcher = self.home / ".ssh/editor/ssh"
        with patch("slurm_atlas.ssh.access.ssh_home", return_value=self.home):
            target = editor.ssh_configuration(str(launcher))
            for host, hostname in (
                ("atlas-test-last", "127.0.0.1"),
                ("personal", "example.org"),
                ("atlas-cpu", "cpu.example"),
            ):
                result = subprocess.run(
                    ["ssh", "-G", "-F", target, host],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("hostname " + hostname, result.stdout)
            self.assertFalse(marker.exists())
            self.assertEqual(source.read_text(), original)
            source.write_text(original.replace("example.org", "updated.example"))
            editor.refresh_ssh_config(launcher.parent)
        self.assertIn("updated.example", Path(target).read_text())
        self.assertEqual(Path(target).stat().st_mode & 0o777, 0o600)

    def test_existing_insiders_and_codium_settings_are_used(self):
        self.paths.stop()
        with (
            patch("pathlib.Path.home", return_value=self.home),
            patch("sys.platform", "linux"),
            patch.dict(os.environ, {}, clear=True),
        ):
            expected = []
            for name in ("Code - Insiders", "VSCodium"):
                path = self.home / ".config" / name / "User/settings.json"
                path.parent.mkdir(parents=True)
                expected.append(path)
            self.assertEqual(editor.settings_paths(), expected)
