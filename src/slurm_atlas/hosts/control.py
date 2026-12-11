"""Versioned control RPC over existing authenticated SSH, with private code caching."""

import base64
import hashlib
import json
from importlib import metadata
from pathlib import Path
import shlex
import subprocess

import slurm_atlas.common.bundle as bundle
from slurm_atlas.common.errors import AtlasError

PROTOCOL = 1

# This bootstrap uses only the standard library until the requested package is
# installed. No credential or workload source is embedded in the command line.
BOOTSTRAP = r"""
import base64, hashlib, io, json, os, pathlib, pwd, shutil, sys, tempfile, zipfile
import resource
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
payload = json.load(sys.stdin)
if payload.get('protocol') != 1:
    raise SystemExit('Unsupported Atlas control protocol')
digest = payload['digest']
if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
    raise SystemExit('Invalid control package digest')
private = pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir)
parent = private / '.local/lib/slurm-atlas-control'
if parent.is_symlink():
    raise SystemExit('Invalid control package directory')
parent.mkdir(parents=True, mode=0o700, exist_ok=True)
folder = parent / digest
if folder.is_symlink():
    raise SystemExit('Invalid cached control package')
if not folder.is_dir():
    if not payload.get('code'):
        print(json.dumps({'need_code': True}))
        raise SystemExit(78)
    raw = base64.b64decode(payload['code'], validate=True)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise SystemExit('Invalid control package checksum')
    staged = pathlib.Path(tempfile.mkdtemp(prefix='.install-', dir=parent))
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for name in archive.namelist():
                path = pathlib.PurePosixPath(name)
                if path.is_absolute() or '..' in path.parts or path.parts[:1] != ('slurm_atlas',):
                    raise RuntimeError('Invalid control package path')
            archive.extractall(staged)
        try:
            os.rename(staged, folder)
        except OSError:
            if not folder.is_dir():
                raise
    finally:
        if staged.exists():
            shutil.rmtree(staged)
# Source-only updates must not silently run against a different dependency
# contract. Environment changes require an explicit host image replacement.
from importlib import metadata
def compute_requirements(requirements):
    import re
    # Desktop browser/vault dependencies moved from extras to defaults in 0.1.
    # They do not change the host's compute/control dependency contract.
    desktop = {'playwright', 'keyring', 'filelock'}
    return sorted(r for r in requirements if 'extra ==' not in r
                  and re.match(r'[A-Za-z0-9_.-]+', r).group().lower() not in desktop)
installed = compute_requirements(metadata.requires('slurm-atlas') or [])
if installed != compute_requirements(payload.get('requirements') or []):
    print(json.dumps({'error': 'Host dependencies differ; explicitly replace the host environment before updating its CLI'}))
    raise SystemExit(1)
sys.path.insert(0, str(folder))
from slurm_atlas.hosts.control import execute
try:
    from contextlib import redirect_stdout
    with redirect_stdout(sys.stderr):
        from slurm_atlas.hosts.control import install_commands
        install_commands()
        result = execute(payload['action'], payload['request'])
    print(json.dumps({'result': result}))
except Exception as exc:
    from slurm_atlas.common.errors import AtlasError
    print(json.dumps({'error': str(exc) if isinstance(exc, AtlasError) else type(exc).__name__}))
    raise SystemExit(1)
"""


def call(core, project, key, host, action, request, *, timeout=180):
    """Retry only an acknowledged cache miss, never an uncertain operation."""
    from slurm_atlas.hosts.sessions import connection_files
    from slurm_atlas.ssh.transport import proxy_tunnel

    archive = bundle.control_archive()
    payload = {
        "protocol": PROTOCOL,
        "digest": hashlib.sha256(archive).hexdigest(),
        "requirements": sorted(
            r for r in metadata.requires("slurm-atlas") or [] if "extra ==" not in r
        ),
        "action": action,
        "request": request,
    }
    for sending_code in (False, True):
        if sending_code:
            payload["code"] = base64.b64encode(archive).decode()
        try:
            with proxy_tunnel(core, project, host["native_id"]) as port:
                ssh, alias = connection_files(
                    host, key, core, project, address="127.0.0.1", port=port
                )
                completed = subprocess.run(
                    [
                        *ssh,
                        "-T",
                        "-o",
                        "BatchMode=yes",
                        alias,
                        shlex.join(
                            ["/opt/atlas-runtime/bin/python", "-I", "-c", BOOTSTRAP]
                        ),
                    ],
                    input=json.dumps(payload).encode(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                )
        except AtlasError:
            raise
        except Exception as exc:
            raise AtlasError(
                "Host operation was not acknowledged ("
                + type(exc).__name__
                + "); inspect its state before retrying"
            ) from None
        try:
            response = json.loads(completed.stdout)
        except (ValueError, UnicodeError):
            raise AtlasError(
                "Host operation was not acknowledged; inspect its state before retrying"
            ) from None
        if not isinstance(response, dict):
            raise AtlasError("Host operation returned an invalid acknowledgement")
        if (
            completed.returncode == 78
            and response == {"need_code": True}
            and not sending_code
        ):
            continue
        if completed.returncode or "error" in response:
            raise AtlasError(
                "Host operation failed: " + response.get("error", "SSHError")
            )
        if "result" not in response:
            raise AtlasError("Host operation returned an invalid acknowledgement")
        return response["result"]
    raise AtlasError("Host control package could not be installed")


def execute(action, request):
    """Only fixed application operations are accepted, never arbitrary modules."""
    if action == "interactive":
        from slurm_atlas.hosts.interactive_control import execute as interactive

        result = interactive(request)
        if result.get("error"):
            raise AtlasError(result["error"])
        return result["value"]
    if action == "monitoring":
        from slurm_atlas.monitoring.host_agent import bootstrap

        return bootstrap(request)
    if action == "jump":
        from slurm_atlas.ssh.jump import ensure_local

        return ensure_local(request["project"], request["host"], request["endpoint"])
    if action == "transfer":
        from slurm_atlas.storage.transfers import remote

        return remote(request)
    if action == "update":
        return install_commands()
    raise AtlasError("Unsupported host control operation")


def install_commands():
    """Point future CLI processes at one coherent private source version."""
    import os
    import pwd
    from slurm_atlas.ssh.access import atomic_text

    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    package = str(Path(__file__).parents[2])
    updated = []
    for name in (
        "atlas",
        "sbatch",
        "srun",
        "salloc",
        "squeue",
        "sinfo",
        "sacct",
        "sstat",
        "scontrol",
        "scancel",
    ):
        path = home / ".local/bin" / name
        if not path.is_file() or path.is_symlink():
            continue
        previous = path.read_text()
        if "slurm_atlas" not in previous:
            raise AtlasError("Refusing to replace an unmanaged host command")
        lines = previous.splitlines(keepends=True)
        lines = [line for line in lines if not line.startswith("export PYTHONPATH=")]
        lines.insert(
            1,
            "export PYTHONPATH="
            + shlex.quote(package)
            + "${PYTHONPATH:+:$PYTHONPATH}\n",
        )
        atomic_text(path, "".join(lines))
        path.chmod(0o700)
        updated.append(name)
    from slurm_atlas.hosts.user_home import refresh_login_home

    changed_profiles = refresh_login_home(home)
    return {"updated": updated, "login_profiles_updated": changed_profiles}


def ensure_current(core, project, key, host):
    """Refresh once per local code/host generation, outside the SSH byte stream."""
    from slurm_atlas.hosts.sessions import private_directory
    from slurm_atlas.ssh.access import atomic_text

    marker = private_directory(key) / "control-version.json"
    expected = {
        "code": hashlib.sha256(bundle.control_archive()).hexdigest(),
        "host_key": host.get("host_key"),
        "native_id": host.get("native_id"),
    }
    if marker.is_symlink():
        raise AtlasError("Refusing a symbolic-link host control marker")
    try:
        if json.loads(marker.read_text()) == expected:
            return
    except (OSError, ValueError):
        pass
    call(core, project, key, host, "update", {}, timeout=120)
    atomic_text(marker, json.dumps(expected))
