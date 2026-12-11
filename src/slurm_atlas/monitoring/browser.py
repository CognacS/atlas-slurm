"""Prepare the isolated login browser without changing system packages."""

from pathlib import Path
import subprocess
import sys

from slurm_atlas.common.errors import AtlasError


def ensure_chromium(browser_type):
    """Download the browser required by this Playwright version only if missing.

    Call only when interactive login actually needs a browser. Saved-session and
    status paths must stay offline with respect to browser installation.
    Playwright manages its own cache and concurrent installer locking.
    """
    executable = Path(browser_type.executable_path)
    if executable.is_file():
        return
    print("atlas: Installing Chromium for login...", file=sys.stderr, flush=True)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "--no-shell", "chromium"],
            stdin=subprocess.DEVNULL,
            stdout=sys.stderr,
            stderr=sys.stderr,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise AtlasError(
            "Chromium installation could not finish; check internet access and disk space, then rerun atlas login"
        ) from None
    if result.returncode or not executable.is_file():
        raise AtlasError(
            "Chromium installation failed; check the download output and rerun atlas login. "
            "Linux browser-library setup is described in docs/guides/installation.md"
        )
