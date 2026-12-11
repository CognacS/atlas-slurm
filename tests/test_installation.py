"""Installer behavior without changing user tools, Python or shell profiles."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from slurm_atlas import __version__
from slurm_atlas.cli.app import main

INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class VersionTests(unittest.TestCase):
    def test_version_needs_neither_project_nor_core_configuration(self):
        with (
            patch(
                "slurm_atlas.backend.core.Core", side_effect=AssertionError("offline")
            ),
            patch("sys.stdout", new_callable=io.StringIO) as out,
        ):
            self.assertEqual(main(["--version"]), 0)
        self.assertEqual(out.getvalue(), "atlas " + __version__ + "\n")


@unittest.skipIf(os.name == "nt", "Installer targets POSIX and WSL")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="atlas installer ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "commands"
        self.bin.mkdir()
        # Exercise installer behavior consistently even in root-run test containers.
        identity = self.bin / "id"
        identity.write_text("#!/bin/sh\necho 1000\n")
        identity.chmod(0o700)
        self.environment = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.defpath,
            "TEST_INSTALL_ROOT": str(self.root),
        }
        # Fake only uv's external installation boundary. The actual installer
        # executes in sh, including quoting, failures and post-install setup.
        uv = self.bin / "uv"
        uv.write_text(
            "#!"
            + sys.executable
            + "\n"
            + """
import json, os, pathlib, sys
root = pathlib.Path(os.environ['TEST_INSTALL_ROOT'])
args = sys.argv[1:]
with (root / 'calls').open('a') as f:
    f.write(json.dumps(args) + '\\n')
if args[:2] == ['tool', 'dir']:
    print(root / ('tool bin' if '--bin' in args else 'tool envs'))
elif args[:2] == ['tool', 'install']:
    if os.environ.get('TEST_UV_FAIL'):
        raise SystemExit(4)
    python = root / 'tool envs/slurm-atlas/bin/python'
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text('#!/bin/sh\\nprintf "%s\\\\n" "$*" > "$TEST_INSTALL_ROOT/browser"\\nexit "${TEST_BROWSER_FAIL:-0}"\\n')
    python.chmod(0o700)
    atlas = root / 'tool bin/atlas'
    atlas.parent.mkdir(parents=True, exist_ok=True)
    atlas.write_text('#!/bin/sh\\necho "atlas 0.1.0"\\n')
    atlas.chmod(0o700)
"""
        )
        uv.chmod(0o700)

    def run_installer(self, *args, **env):
        return subprocess.run(
            ["/bin/sh", str(INSTALLER), *args],
            env={**self.environment, **env},
            capture_output=True,
            text=True,
            timeout=10,
        )

    def calls(self):
        return [
            json.loads(line) for line in (self.root / "calls").read_text().splitlines()
        ]

    def test_install_handles_spaces_and_prepares_browser_in_tool_environment(self):
        source = str(self.root / "release wheel.whl")
        result = self.run_installer("--source", source)
        self.assertEqual(result.returncode, 0, result.stderr)
        install = self.calls()[0]
        self.assertEqual(install[-1], source)
        self.assertIn("--managed-python", install)
        self.assertNotIn("--force", install)
        self.assertEqual(
            (self.root / "browser").read_text().strip(),
            "-m playwright install --no-shell chromium",
        )
        self.assertIn(["tool", "update-shell"], self.calls())
        self.assertIn("atlas 0.1.0", result.stdout)

    def test_failed_install_does_not_report_success_or_download_browser(self):
        result = self.run_installer(TEST_UV_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Installed command:", result.stdout)
        self.assertFalse((self.root / "browser").exists())

    def test_browser_failure_is_actionable_and_not_reported_as_success(self):
        result = self.run_installer(TEST_BROWSER_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Chromium installation failed", result.stderr)
        self.assertNotIn("Installed command:", result.stdout)

    def test_update_can_skip_browser_and_profile_changes(self):
        result = self.run_installer("update", "--skip-browser", "--no-path")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "browser").exists())
        self.assertNotIn(["tool", "update-shell"], self.calls())
        self.assertIn("--reinstall-package", self.calls()[0])

    def test_uninstall_removes_only_the_uv_tool(self):
        sentinel = self.root / "user-data"
        sentinel.write_text("keep")
        result = self.run_installer("uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [["tool", "uninstall", "slurm-atlas"]])
        self.assertEqual(sentinel.read_text(), "keep")

    def test_refuses_privileged_installation_without_touching_tools(self):
        (self.bin / "id").write_text("#!/bin/sh\necho 0\n")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("without sudo", result.stderr)
        self.assertFalse((self.root / "calls").exists())

    def test_help_and_invalid_arguments_do_not_install_anything(self):
        self.assertEqual(self.run_installer("--help").returncode, 0)
        for args in (("--source",), ("--unknown",)):
            with self.subTest(args=args):
                self.assertNotEqual(self.run_installer(*args).returncode, 0)
        self.assertFalse((self.root / "calls").exists())
