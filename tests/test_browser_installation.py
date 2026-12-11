"""Lazy login-browser installation does not touch existing browsers or OS tools."""

import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.browser import ensure_chromium


class BrowserInstallationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.executable = Path(self.temporary.name) / "browser/chrome"
        self.browser = SimpleNamespace(executable_path=str(self.executable))

    def install(self, *args, **kwargs):
        self.executable.parent.mkdir()
        self.executable.touch()
        return SimpleNamespace(returncode=0)

    def test_existing_browser_is_reused_without_installation(self):
        self.install()
        with patch("slurm_atlas.monitoring.browser.subprocess.run") as download:
            ensure_chromium(self.browser)
        download.assert_not_called()

    def test_missing_browser_downloads_once_with_same_python_and_stderr_progress(self):
        with (
            patch(
                "slurm_atlas.monitoring.browser.subprocess.run",
                side_effect=self.install,
            ) as download,
            patch("sys.stderr", new_callable=io.StringIO) as error,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            ensure_chromium(self.browser)
            ensure_chromium(self.browser)
        download.assert_called_once()
        args, kwargs = download.call_args
        self.assertEqual(
            args[0],
            [sys.executable, "-m", "playwright", "install", "--no-shell", "chromium"],
        )
        self.assertIs(kwargs["stdout"], error)
        self.assertIs(kwargs["stderr"], error)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn("--with-deps", args[0])
        self.assertIn("Installing Chromium", error.getvalue())
        self.assertEqual(output.getvalue(), "")

    def test_failed_or_incomplete_download_is_actionable(self):
        for code in (0, 1):
            with (
                self.subTest(code=code),
                patch(
                    "slurm_atlas.monitoring.browser.subprocess.run",
                    return_value=SimpleNamespace(returncode=code),
                ),
                patch("sys.stderr", new_callable=io.StringIO),
                self.assertRaisesRegex(AtlasError, "rerun atlas login"),
            ):
                ensure_chromium(self.browser)

    def test_timeout_and_process_failure_do_not_expose_raw_details(self):
        for failure in (
            OSError("sensitive detail"),
            subprocess.TimeoutExpired("sensitive detail", 600),
        ):
            with (
                self.subTest(failure=type(failure).__name__),
                patch(
                    "slurm_atlas.monitoring.browser.subprocess.run", side_effect=failure
                ),
                patch("sys.stderr", new_callable=io.StringIO),
                self.assertRaises(AtlasError) as error,
            ):
                ensure_chromium(self.browser)
            self.assertIn("rerun atlas login", str(error.exception))
            self.assertNotIn("sensitive detail", str(error.exception))
