"""Package the CLI's runtime source, never the user's application source."""

import base64
import io
import json
from pathlib import Path
import zipfile


def archive(paths):
    """Identical library contents must have identical bytes and cache keys."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
        for name, path in sorted(paths):
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.compress_type = zipfile.ZIP_DEFLATED
            member.external_attr = 0o600 << 16
            output.writestr(member, path.read_bytes())
    return buffer.getvalue()


def runtime_archive():
    """Return deterministic runner code, excluding build/CLI dependencies."""
    root = Path(__file__).parents[1]
    return archive(
        ("slurm_atlas/" + path.relative_to(root).as_posix(), path)
        for path in root.rglob("*.py")
        if path.relative_to(root).as_posix() not in ("cli/app.py", "backend/build.py")
    )


def control_archive():
    """Full private control package; never include the user's application."""
    root = Path(__file__).parents[1]
    return archive(
        ("slurm_atlas/" + path.relative_to(root).as_posix(), path)
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    )


def source(config):
    """Produce the self-contained Python entry point injected by Core.

    This carries runner code and job settings, not credentials. The remote SDK
    obtains storage credentials from the job's normal Atlas environment.
    """
    payload = base64.b64encode(runtime_archive()).decode()
    settings = base64.b64encode(json.dumps(config).encode()).decode()
    return f'''"""Atlas-generated entry point for a job or an in-allocation step."""
import base64
import json
from pathlib import Path
import sys
import tempfile

with tempfile.TemporaryDirectory(prefix="atlas-code-") as temporary:
    archive = Path(temporary) / "runtime.zip"
    archive.write_bytes(base64.b64decode({payload!r}))
    sys.path.insert(0, str(archive))
    from slurm_atlas.jobs.runner import run, step

    if sys.argv[1:2] == ["--atlas-step"]:
        exit_code = step(sys.argv[2:])
    else:
        configuration = json.loads(base64.b64decode({settings!r}))
        if sys.argv[1:2] == ["--atlas-interactive"]:
            from slurm_atlas.ssh.server import serve as interactive_service
            exit_code = interactive_service(configuration)
        elif configuration.get("role") == "host":
            from slurm_atlas.hosts.runtime import serve
            exit_code = serve(configuration)
        elif configuration.get("role") == "files":
            from slurm_atlas.storage.live_files import run as file_request
            exit_code = file_request(configuration)
        else:
            exit_code = run(configuration)

raise SystemExit(exit_code)
'''
