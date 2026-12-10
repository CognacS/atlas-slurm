"""Run inside the built host image as its normal non-root user.

This integration check creates only temporary user environments. It is not part
of local unittest discovery because the local machine need not have these tools.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError(
            args[0] + " failed: " + (result.stderr or result.stdout)[-2000:]
        )
    return result.stdout.strip()


def check():
    if os.getuid() == 0:
        raise RuntimeError("The image must be checked as its normal non-root user")
    tools = ("pip", "uv", "conda", "mamba", "micromamba", "poetry", "pipx")
    versions = {}
    with tempfile.TemporaryDirectory(prefix="atlas-tools-check-") as temporary:
        # Mimic a writable persistent home without touching a real workspace.
        previous_home = os.environ.get("HOME")
        os.environ["HOME"] = temporary
        try:
            for tool in tools:
                if not shutil.which(tool):
                    raise RuntimeError("Missing package manager: " + tool)
                versions[tool] = command(tool, "--version").splitlines()[0]
            if os.path.realpath(shutil.which("python3")) != os.path.realpath(
                sys._base_executable
            ):
                raise RuntimeError(
                    "Package-manager installation replaced the base Python"
                )
            environments = {}
            for manager in ("conda", "mamba", "micromamba"):
                name = "atlas-check-" + manager
                command(manager, "create", "--offline", "--yes", "--name", name)
                prefix = Path(temporary) / ".conda/envs" / name
                if not prefix.is_dir():
                    raise RuntimeError(
                        manager + " did not create its named environment under HOME"
                    )
                environments[manager] = True
            prefix = Path(temporary) / "uv-env"
            command("uv", "venv", "--python", shutil.which("python3"), str(prefix))
            command(
                str(prefix / "bin/python"),
                "-c",
                "import sys; assert sys.prefix != sys.base_prefix",
            )
            shell = '. /opt/conda/etc/profile.d/conda.sh; conda activate atlas-check-conda; printf "%s" "$CONDA_PREFIX"'
            activated = command("/bin/bash", "--noprofile", "-c", shell)
            if activated != str(Path(temporary) / ".conda/envs/atlas-check-conda"):
                raise RuntimeError(
                    "Conda activation did not select the user environment"
                )
            command("/opt/atlas-tools/bin/python", "-m", "pip", "check")
            command("/opt/atlas-runtime/bin/python", "-m", "pip", "check")
            return {
                "ok": True,
                "uid": os.getuid(),
                "versions": versions,
                "named_user_environments": environments,
                "uv_environment": True,
                "conda_activation": True,
                "atlas_runtime_dependencies": "consistent",
            }
        finally:
            if previous_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = previous_home


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
