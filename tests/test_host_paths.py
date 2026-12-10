"""Readable aliases preserve canonical data, account isolation and shell behavior."""

import json
import os
from pathlib import Path
import subprocess
import shlex
import tempfile
import unittest

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.hosts.paths import aliases
from slurm_atlas.hosts.user_home import (
    location,
    install_shell,
    install_terminal_settings,
)


class ReadableHostTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.mount = Path(self.temporary.name).resolve() / "mounted files"
        self.root = self.mount / "workspaces" / ("a" * 32)
        self.root.mkdir(parents=True)
        self.storage = {"root": str(self.root), "mount": str(self.mount)}
        self.owner = "scognolato@fbk.eu"
        self.private = Path(self.temporary.name) / "private"

    def paths(self, owner=None):
        return aliases(self.storage, "atlas-default", "work", owner or self.owner)

    def test_readable_paths_reuse_existing_canonical_home_and_workspace(self):
        canonical = Path(location(self.root, self.owner))
        canonical.mkdir(parents=True)
        (canonical / ".gitconfig").write_text("preserved")
        workspace, home = self.paths()
        self.assertEqual(workspace, self.mount / "atlas-default/work")
        self.assertEqual(home, workspace / "home/scognolato")
        self.assertEqual(home.resolve(), canonical)
        self.assertEqual(home.joinpath(".gitconfig").read_text(), "preserved")
        (home / "from-readable").write_text("same files")
        self.assertEqual((canonical / "from-readable").read_text(), "same files")
        self.assertEqual(workspace.resolve(), self.root)
        self.assertEqual(self.paths(), (workspace, home))
        self.assertFalse(os.path.isabs(os.readlink(self.root / "home/scognolato")))

    def test_sanitized_user_collisions_do_not_share_homes(self):
        _, one = self.paths("alice@fbk.eu")
        _, two = self.paths("alicefbkeu")
        self.assertNotEqual(one, two)
        self.assertNotEqual(one.resolve(), two.resolve())
        self.assertEqual(self.paths("alicefbkeu")[1], two)

    def test_existing_user_file_or_symlink_is_preserved(self):
        parent = self.mount / "atlas-default"
        parent.mkdir()
        (parent / "work").write_text("user-owned")
        workspace, _ = self.paths()
        self.assertNotEqual(workspace, parent / "work")
        self.assertEqual((parent / "work").read_text(), "user-owned")
        self.assertEqual(workspace.resolve(), self.root)
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        (self.root / "home/scognolato").unlink()
        (self.root / "home/scognolato").symlink_to(outside, target_is_directory=True)
        _, home = self.paths()
        self.assertNotEqual(home.resolve(), outside)
        self.assertEqual(list(outside.iterdir()), [])

    def test_conflicting_image_directory_symlink_is_not_followed(self):
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        (self.mount / "atlas-default").symlink_to(outside, target_is_directory=True)
        workspace, _ = self.paths()
        self.assertEqual(workspace.resolve(), self.root)
        self.assertEqual(list(outside.iterdir()), [])

    def test_escaping_workspace_is_rejected(self):
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        with self.assertRaises(AtlasError):
            aliases({**self.storage, "root": str(outside)}, "image", "work", self.owner)

    def shell(self, interactive=True):
        workspace, home = self.paths()
        canonical = Path(location(self.root, self.owner))
        (canonical / "repo").mkdir(exist_ok=True)
        (canonical / ".bashrc").write_text("export USER_SETTING=preserved\n")
        (canonical / ".bash_profile").write_text(
            "cd " + shlex.quote(str(self.root)) + "\n"
        )
        install_shell(
            self.private,
            home,
            self.root,
            appearance={
                "owner": self.owner,
                "host": "login",
                "project": "testing-jobs",
                "workspace": str(workspace),
            },
        )
        return workspace, home, canonical

    def test_interactive_shell_uses_readable_home_prompt_and_title(self):
        workspace, home, canonical = self.shell()
        result = subprocess.run(
            [
                "/bin/bash",
                "--noprofile",
                "-ic",
                'printf "%s\\n" "$HOME" "$PWD" "$PS1" "$USER_SETTING"',
            ],
            cwd=canonical / "repo",
            env={
                "HOME": str(canonical),
                "PATH": "/usr/bin:/bin",
                "TERM": "xterm-256color",
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], str(home))
        self.assertEqual(lines[1], str(home / "repo"))
        self.assertIn("scognolato@login:", lines[2])
        self.assertIn("Atlas · testing-jobs · login", lines[2])
        self.assertEqual(lines[3], "preserved")
        profile = (canonical / ".bash_profile").read_text()
        self.assertIn('cd -- "$HOME"\n', profile)
        self.assertNotIn("cd " + shlex.quote(str(self.root)) + "\n", profile)

    def test_login_profile_starts_in_home_and_keeps_custom_shell_settings(self):
        _, home, canonical = self.shell()
        profile = canonical / ".bash_profile"
        with profile.open("a") as stream:
            stream.write("export CUSTOM_LOGIN_SETTING=preserved\n")
        result = subprocess.run(
            [
                "/bin/bash",
                "--noprofile",
                "-c",
                '. "$HOME/.bash_profile"; printf "%s\\n" "$PWD" "$CUSTOM_LOGIN_SETTING"',
            ],
            cwd=self.private,
            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(home), "preserved"])

    def test_running_host_profile_migration_preserves_custom_commands(self):
        from slurm_atlas.hosts.user_home import refresh_login_home

        workspace, home, canonical = self.shell()
        profile = canonical / ".bash_profile"
        custom = 'export CUSTOM_SETTING=keep\ncd "$HOME/repository"\n'
        profile.write_text("cd " + shlex.quote(str(workspace)) + "\n" + custom)
        (self.private / ".ssh").mkdir(exist_ok=True)
        (self.private / ".ssh/environment").write_text("HOME=" + str(home) + "\n")
        changed = refresh_login_home(self.private)
        self.assertEqual(len(changed), 1)
        self.assertEqual(profile.read_text(), 'cd -- "$HOME"\n' + custom)
        self.assertEqual(refresh_login_home(self.private), [])

    def test_noninteractive_shell_does_not_emit_title_or_change_directory(self):
        _, _, canonical = self.shell()
        result = subprocess.run(
            ["/bin/bash", "-c", '. "$HOME/.bashrc"; printf "%s" "$PWD"'],
            cwd=self.root,
            env={"HOME": str(canonical), "PATH": "/usr/bin:/bin", "TERM": "xterm"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout, str(self.root))
        self.assertNotIn("\x1b", result.stdout)

    def test_actual_job_archive_can_import_readable_paths_without_cli_modules(self):
        import sys
        from slurm_atlas.common.bundle import runtime_archive

        archive = Path(self.temporary.name) / "runtime.zip"
        archive.write_bytes(runtime_archive())
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); from slurm_atlas.hosts.paths import aliases; from slurm_atlas.common.user_names import owner_display; assert owner_display('scognolato@fbk.eu') == 'scognolato'",
                str(archive),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_title_sequence_is_emitted_at_an_interactive_prompt_only(self):
        _, _, canonical = self.shell()
        for term in ("xterm-256color", "dumb"):
            with self.subTest(term=term):
                result = subprocess.run(
                    ["/bin/bash", "--noprofile", "-i"],
                    input="exit\n",
                    cwd=self.root,
                    env={
                        "HOME": str(canonical),
                        "PATH": "/usr/bin:/bin",
                        "TERM": term,
                        "COLUMNS": "1000",
                    },
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                self.assertEqual(result.returncode, 0)
                self.assertIn("scognolato@login:", result.stdout)
                if term == "dumb":
                    self.assertNotIn("\x1b]0;", result.stdout)
                else:
                    self.assertIn(
                        "\x1b]0;Atlas · testing-jobs · login\x07", result.stdout
                    )

    def test_terminal_settings_do_not_follow_a_parent_into_shared_storage(self):
        data = self.private / ".vscode-server/data"
        data.parent.mkdir(parents=True)
        shared = self.root / "editor-data"
        shared.mkdir()
        data.symlink_to(shared, target_is_directory=True)
        path = data / "Machine/settings.json"
        self.assertIn(str(path), install_terminal_settings(self.private))
        self.assertEqual(list(shared.iterdir()), [])

    def test_terminal_settings_merge_preserves_other_preferences_and_backup(self):
        path = self.private / ".vscode-server/data/Machine/settings.json"
        path.parent.mkdir(parents=True)
        original = '{"editor.fontSize": 14}\n'
        path.write_text(original)
        self.assertEqual(install_terminal_settings(self.private), [])
        settings = json.loads(path.read_text())
        self.assertEqual(settings["editor.fontSize"], 14)
        self.assertEqual(settings["terminal.integrated.tabs.title"], "${sequence}")
        self.assertEqual(
            path.with_name("settings.json.atlas-backup").read_text(), original
        )
        install_terminal_settings(self.private)
        self.assertEqual(
            path.with_name("settings.json.atlas-backup").read_text(), original
        )

    def test_jsonc_settings_are_retained_for_manual_configuration(self):
        path = self.private / ".vscode-server/data/Machine/settings.json"
        path.parent.mkdir(parents=True)
        original = '{\n// preserve this comment\n"editor.fontSize": 14\n}'
        path.write_text(original)
        self.assertIn(str(path), install_terminal_settings(self.private))
        self.assertEqual(path.read_text(), original)
