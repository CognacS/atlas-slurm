"""Private SSH service supervised by the ordinary job runner and its deadline."""

import os
from pathlib import Path
import pwd
import re
import signal
import shutil
import socket
import subprocess
import time

from slurm_atlas.common.config import private_text
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.runner import object_store
from slurm_atlas.storage.catalogue import Catalogue

PORT = 2222  # Same SSH application port as the login host, not a cluster limit.


def environment_file(environment):
    """OpenSSH resets its child's environment; preserve this job's activation.

    This file is private to the compute container, never in the shared HOME.
    Credentials here originate in this job, never in the submitting machine.
    """
    return "".join(
        name + "=" + value + "\n"
        for name, value in environment.items()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
        and isinstance(value, str)
        and not any(character in value for character in "\r\n\x00")
    )


def descendants(parent):
    """Track SSH sessions too: their process groups differ from the SSH master."""
    found = []
    try:
        children = Path(f"/proc/{parent}/task/{parent}/children").read_text().split()
    except OSError:
        return found
    for value in children:
        pid = int(value)
        found.extend(descendants(pid))
        found.append(pid)
    return found


def warn_terminals(master, message):
    """Best-effort notices on this SSH server's own pseudo-terminals only."""
    terminals = set()
    for pid in descendants(master):
        try:
            path = Path(f"/proc/{pid}/fd/0").resolve(strict=True)
            if path.parent == Path("/dev/pts") and path.name.isdecimal():
                terminals.add(path)
        except OSError:
            continue
    for path in terminals:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
            try:
                os.write(fd, ("\r\natlas: " + message + "\r\n").encode())
            finally:
                os.close(fd)
        except OSError:
            pass


def check_gpu_tools(request):
    """The managed GPU allocation must expose the runtime's NVIDIA utilities."""
    if not request.get("gpus"):
        return
    executable = shutil.which("nvidia-smi")
    if not executable:
        raise AtlasError(
            "GPU allocation is missing nvidia-smi; Atlas must expose NVIDIA compute and utility capabilities"
        )
    try:
        result = subprocess.run(
            [executable, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise AtlasError("nvidia-smi cannot query the GPU assigned by Atlas") from None
    if result.returncode or not result.stdout.strip():
        raise AtlasError("nvidia-smi cannot query the GPU assigned by Atlas")


def serve(settings):
    from slurm_atlas.hosts.runtime import ssh_configuration
    from slurm_atlas.ssh.keys import valid_public_key

    os.umask(0o077)
    check_gpu_tools(settings["request"])
    account = pwd.getpwuid(os.getuid())
    if account.pw_name != "atlas" or os.getuid() != 1000:
        raise AtlasError("Interactive images require the atlas account with UID 1000")
    if not Path("/usr/sbin/sshd").is_file():
        raise AtlasError(
            "Interactive images require OpenSSH server; use the managed host image"
        )
    private = Path(account.pw_dir)
    if private.resolve().is_relative_to(Path(settings["root"]).resolve()):
        raise AtlasError("The native SSH home must be outside shared storage")
    ssh = private / ".ssh"
    ssh.mkdir(mode=0o700, parents=True, exist_ok=True)
    ssh.chmod(0o700)
    catalogue = Catalogue(object_store(settings))
    key = settings["id"]
    host_key = ssh / "host_ed25519"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(host_key)],
        check=True,
        timeout=15,
    )
    configuration = ssh / "sshd_config"
    private_text(configuration, ssh_configuration(private, "atlas"))
    environment = dict(os.environ)
    environment["VSCODE_AGENT_FOLDER"] = str(private / ".vscode-server")
    # Login shells should begin in the submitted working directory. Persistent
    # user Bash files remain untouched; VS Code chooses its workspace explicitly.
    private_text(ssh / "environment", environment_file(environment))
    stopped = False

    def stop(*unused):
        nonlocal stopped
        stopped = True

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, stop)
    server = None
    exit_code = 0
    try:
        previous = None
        warned = set()
        deadline = time.monotonic() + 120
        while not stopped:
            record = catalogue.read()["jobs"].get(key)
            if not record or record.get("cancel") or record.get("fenced"):
                break
            completion = record.get("interactive", {}).get("completion")
            if completion is not None:
                if not isinstance(completion, int) or not 0 <= completion <= 255:
                    raise AtlasError("Invalid interactive completion status")
                exit_code = completion
                break
            clients = record.get("interactive", {}).get("clients", {})
            authorized = "".join(
                valid_public_key(value) + "\n" for value in clients.values()
            )
            if not authorized:
                raise AtlasError("Interactive allocation has no authorized SSH client")
            if authorized != previous:
                private_text(ssh / "authorized_keys", authorized)
                previous = authorized
                catalogue.change(
                    lambda state: state["jobs"][key]["interactive"].update(
                        authorized_clients=sorted(clients)
                    )
                )
            if server is None:
                server = subprocess.Popen(
                    ["/usr/sbin/sshd", "-D", "-e", "-f", str(configuration)],
                    cwd=Path.cwd(),
                )
                # Publish only after a real SSH listener has started.
                while time.monotonic() < deadline:
                    if server.poll() is not None:
                        raise AtlasError("Interactive SSH server failed to start")
                    try:
                        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise AtlasError("Interactive SSH server startup timed out")
                address = socket.gethostbyname(socket.gethostname())
                endpoint = {
                    "address": address,
                    "port": PORT,
                    "user": "atlas",
                    "host_key": host_key.with_suffix(".pub").read_text().strip(),
                    "runtime": os.environ["ATLAS_RUNTIME_DIR"],
                }
                catalogue.change(
                    lambda state: state["jobs"][key]["interactive"].update(
                        endpoint=endpoint
                    )
                )
            if server.poll() is not None:
                raise AtlasError("Interactive SSH server stopped unexpectedly")
            limit = record["request"]["seconds"]
            remaining = record["started"] + limit - time.time()
            for threshold in (300, 60):
                if (
                    limit > threshold
                    and 0 < remaining <= threshold
                    and threshold not in warned
                ):
                    warn_terminals(
                        server.pid,
                        f"Interactive allocation expires in about {max(1, round(remaining / 60))} minute(s); save your work.",
                    )
                    warned.add(threshold)
            time.sleep(1)
        return exit_code
    finally:
        if server is not None:
            # Capture descendants before stopping sshd; otherwise sessions can
            # be reparented and outlive their allocation's SSH master.
            children = descendants(server.pid)
            for pid in children:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            server.terminate()
            time.sleep(0.5)
            for pid in children:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        catalogue.change(
            lambda state: state.get("jobs", {})
            .get(key, {})
            .get("interactive", {})
            .pop("endpoint", None)
        )
