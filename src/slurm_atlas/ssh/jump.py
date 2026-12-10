"""Restrict the existing CPU host's ProxyJump access to owned live allocations."""

import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.access import atomic_text
from slurm_atlas.ssh.endpoints import verify_endpoint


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
    from slurm_atlas.backend.core import authenticated_username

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
                "protocol": 1,
                "pid": os.getpid(),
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
    from slurm_atlas.backend.core import Core
    from slurm_atlas.storage.catalogue import Catalogue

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
    package = str(Path(__file__).parents[2])
    code = (
        "import sys; sys.path.insert(0,"
        + repr(package)
        + "); from slurm_atlas.ssh.jump import serve; serve(sys.argv[1],sys.argv[2])"
    )
    subprocess.Popen(
        [sys.executable, "-I", "-c", code, project, key],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _healthy_status(private, expected):
    try:
        value = json.loads((private / ".ssh/atlas-jump-status.json").read_text())
        pid = value.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return False
        os.kill(pid, 0)
        return (
            value.get("protocol") == 1
            and 0 <= time.time() - value["updated"] <= 15
            and expected in value.get("destinations", [])
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _monitor_command(command, project, key):
    """Recognize only Atlas monitor bootstraps for this project and host."""
    arguments = command.rstrip(b"\0").split(b"\0")
    if len(arguments) < 5 or arguments[-4] != b"-c":
        return False
    if arguments[-2:] != [project.encode(), key.encode()]:
        return False
    bootstrap = arguments[-3]
    return bootstrap.endswith(b"; serve(sys.argv[1],sys.argv[2])") and any(
        statement in bootstrap
        for statement in (
            b"from slurm_atlas.ssh.jump import serve",
            b"from slurm_atlas.interactive_jump import serve",
        )
    )


def ensure_local(project, key, endpoint):
    """Reuse a healthy singleton; initialize/repair only the private monitor."""
    import pwd

    private = Path(pwd.getpwuid(os.getuid()).pw_dir)
    expected = destination(endpoint)
    if _healthy_status(private, expected):
        return {"ready": True}
    # Old hosts may run an earlier monitor without a protocol/PID status. Stop
    # only a matching Atlas monitor, never an SSH server or a workload process.
    try:
        status = json.loads((private / ".ssh/atlas-jump-status.json").read_text())
    except (OSError, ValueError):
        status = {}
    if status.get("protocol") != 1:
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                if path.stat().st_uid != os.getuid():
                    continue
                if _monitor_command(path.read_bytes(), project, key):
                    update_sshd(private, [])
                    os.kill(int(path.parent.name), signal.SIGTERM)
            except (OSError, ValueError):
                continue
    launch(project, key)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _healthy_status(private, expected):
            return {"ready": True}
        time.sleep(0.25)
    raise AtlasError(
        "The CPU host has not confirmed forwarding admission; inspect the interactive job"
    )


def ensure_jump(service, key, record, endpoint):
    """One cached control RPC replaces repeated source uploads and SSH queries."""
    from slurm_atlas.hosts.control import call

    return call(
        service.core,
        service.config["project"],
        key,
        record,
        "jump",
        {"project": service.config["project"], "host": key, "endpoint": endpoint},
        timeout=60,
    )
