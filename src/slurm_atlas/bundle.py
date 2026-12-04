"""Package the CLI's runtime source, never the user's application source."""

import base64
import io
import json
from pathlib import Path
import zipfile


def source(config):
    """Produce the self-contained Python entry point injected by Core.

    This carries runner code and job settings, not credentials. The remote SDK
    obtains storage credentials from the job's normal Atlas environment.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in Path(__file__).parent.glob("*.py"):
            if path.name not in ("cli.py", "build.py"):
                archive.writestr("slurm_atlas/" + path.name, path.read_bytes())
    payload = base64.b64encode(buffer.getvalue()).decode()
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
    from slurm_atlas.runner import run, step

    if sys.argv[1:2] == ["--atlas-step"]:
        exit_code = step(sys.argv[2:])
    else:
        configuration = json.loads(base64.b64decode({settings!r}))
        if configuration.get("role") == "host":
            from slurm_atlas.remote_runtime import serve
            exit_code = serve(configuration)
        else:
            exit_code = run(configuration)

raise SystemExit(exit_code)
'''
