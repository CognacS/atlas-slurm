"""Restrict the existing CPU host's ProxyJump access to owned live allocations."""

import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .errors import AtlasError
from .host_access import atomic_text
from .interactive_endpoints import verify_endpoint


def destination(endpoint):
    address = endpoint["address"]
    return ("[" + address + "]" if ":" in address else address) + ":2222"


def forwarding_config(original, endpoints):
    lines = [
        line
        for line in original.splitlines()
        if not line.lower().startswith("permitopen ")
    ]
    allowed = [
        "127.0.0.1:*",
        "localhost:*",
        *sorted({destination(e) for e in endpoints}),
    ]
    return "\n".join([*lines, "PermitOpen " + " ".join(allowed), ""])


def refresh(core, catalogue, project, key, private):
    from .core import authenticated_username

    state = catalogue.read()
    host = state.get("hosts", {}).get(key)
    owner = authenticated_username(core)
    if (
        not host
        or host.get("owner") != owner
        or host.get("state") != "READY"
        or host.get("cancel")
    ):
        return False
    endpoints = []
    for job in state.get("jobs", {}).values():
        if (
            job.get("owner") != owner
            or job.get("cancel")
            or job.get("fenced")
            or job.get("state") != "RUNNING"
        ):
            continue
        if job.get("interactive", {}).get("jump_host") != key:
            continue
        if (
            job.get("started")
            and time.time() >= job["started"] + job["request"]["seconds"]
        ):
            continue
        try:
            endpoints.append(verify_endpoint(core, project, job))
        except Exception:
            # Missing native state closes forwarding admission rather than
            # trusting cached addresses that might have been recycled.
            continue
    update_sshd(private, endpoints)
    atomic_text(
        private / ".ssh/atlas-jump-status.json",
        json.dumps(
            {
                "updated": time.time(),
                "destinations": [destination(e) for e in endpoints],
            }
        ),
    )
    return True


def update_sshd(private, endpoints):
    path = private / ".ssh/sshd_config"
    if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.getuid():
        raise AtlasError("Expected the owned host's private SSH server configuration")
    original = path.read_text()
    updated = forwarding_config(original, endpoints)
    if updated == original:
        return
    pid = int((private / ".ssh/sshd.pid").read_text())
    if pid <= 1:
        raise AtlasError("Invalid SSH master PID")
    command = Path(f"/proc/{pid}/cmdline").read_bytes()
    if str(path).encode() not in command:
        raise AtlasError("SSH master does not match this host's private configuration")
    # Validate a complete staged config before changing the running service.
    staged = path.with_name("sshd_config.interactive")
    atomic_text(staged, updated)
    subprocess.run(["/usr/sbin/sshd", "-t", "-f", str(staged)], check=True, timeout=10)
    atomic_text(path, updated)
    os.kill(pid, signal.SIGHUP)


def serve(project, key):
    import pwd
    from .core import Core
    from .workspace import Catalogue

    private = Path(pwd.getpwuid(os.getuid()).pw_dir)
    lock = private / ".ssh/atlas-jump.lock"
    if lock.is_symlink():
        raise AtlasError("Refusing a symbolic-link jump service lock")
    with lock.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        core = Core()
        catalogue = Catalogue(core.objects(project))
        while True:
            try:
                if not refresh(core, catalogue, project, key, private):
                    break
            except Exception:
                # Remove previously admitted destinations if monitoring fails.
                update_sshd(private, [])
            time.sleep(3)
        update_sshd(private, [])


def launch(project, key):
    """Start a singleton private monitor without restarting the login host."""
    package = str(Path(__file__).parent.parent)
    code = (
        "import sys; sys.path.insert(0,"
        + repr(package)
        + "); from slurm_atlas.interactive_jump import serve; serve(sys.argv[1],sys.argv[2])"
    )
    subprocess.Popen(
        [sys.executable, "-I", "-c", code, project, key],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def ensure_jump(service, key, record, endpoint):
    """Refresh only the private monitor code over the existing authenticated SSH."""
    import base64
    import hashlib
    import shlex
    from .bundle import runtime_archive
    from .remote_sessions import connection_files
    from .ssh_transport import proxy_tunnel

    archive = runtime_archive()
    digest = hashlib.sha256(archive).hexdigest()[:16]
    code = (
        """import base64, os, pathlib, sys
private=pathlib.Path('/home/atlas/.local/lib/slurm-atlas-jump')
private.mkdir(mode=0o700,parents=True,exist_ok=True)
path=private / NAME
if not path.exists():
    path.write_bytes(base64.b64decode(PAYLOAD))
    path.chmod(0o600)
sys.path.insert(0,str(path))
from slurm_atlas.interactive_jump import launch
launch(PROJECT,KEY)
""".replace("NAME", repr(digest + ".zip"))
        .replace("PROJECT", repr(service.config["project"]))
        .replace("KEY", repr(key))
        .replace("PAYLOAD", repr(base64.b64encode(archive).decode()))
    )
    with proxy_tunnel(
        service.core, service.config["project"], record["native_id"]
    ) as port:
        ssh, alias = connection_files(
            record,
            key,
            service.core,
            service.config["project"],
            address="127.0.0.1",
            port=port,
        )
        completed = subprocess.run(
            [
                *ssh,
                "-T",
                "-o",
                "BatchMode=yes",
                alias,
                shlex.join(["/opt/atlas-runtime/bin/python", "-I", "-"]),
            ],
            input=code,
            text=True,
            capture_output=True,
            timeout=30,
        )
        if completed.returncode:
            raise AtlasError("Could not initialize the owned host's jump service")
    # Confirm admission rather than printing connection instructions prematurely.
    expected = destination(endpoint)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with proxy_tunnel(
            service.core, service.config["project"], record["native_id"]
        ) as port:
            ssh, alias = connection_files(
                record,
                key,
                service.core,
                service.config["project"],
                address="127.0.0.1",
                port=port,
            )
            query = "import json; print(json.load(open('/home/atlas/.ssh/atlas-jump-status.json')))"
            result = subprocess.run(
                [
                    *ssh,
                    "-T",
                    alias,
                    shlex.join(["/opt/atlas-runtime/bin/python", "-I", "-c", query]),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if result.returncode == 0 and expected in result.stdout:
                return
        time.sleep(1)
    raise AtlasError(
        "The CPU host has not confirmed forwarding admission; inspect the interactive job and reconnect"
    )
