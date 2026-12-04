"""Dedicated login-host runtime. It does not install the allocation srun shim."""

import os
from pathlib import Path
import signal
import subprocess
import time

from . import config
from .config import private_text
from .core import Core
from .errors import AtlasError
from .runner import object_store
from .shared_workspace import verify_claim
from .shared_backup import initialize, SharedBackup
from .workspace import Catalogue


def ssh_environment(environment):
    # Native runtime credentials are already supplied by Atlas. They remain
    # private in the host's ephemeral home, never in the shared working folder.
    from digitalhub.stores.client.common.enums import CredentialsVars, ConfigurationVars

    allowed = {
        item.value
        for group in (CredentialsVars, ConfigurationVars)
        for item in group
        if item.value.startswith(("DHCORE_", "AWS_", "S3_", "OAUTH2_"))
        or item.value == "DH_PROJECTS"
    }
    return "".join(
        key + "=" + value + "\n"
        for key, value in environment.items()
        if key in allowed
        and isinstance(value, str)
        and not any(c in value for c in "\r\n")
    )


def ssh_configuration(home, user):
    return "\n".join(
        (
            "Port 2222",
            "ListenAddress 0.0.0.0",
            f"HostKey {home}/.ssh/host_ed25519",
            f"AuthorizedKeysFile {home}/.ssh/authorized_keys",
            "PasswordAuthentication no",
            "KbdInteractiveAuthentication no",
            "PubkeyAuthentication yes",
            "PermitRootLogin no",
            "UsePAM no",
            "StrictModes yes",
            "PermitUserEnvironment yes",
            "AllowTcpForwarding local",
            "GatewayPorts no",
            "X11Forwarding no",
            "PermitTunnel no",
            "PermitListen none",
            "PermitOpen 127.0.0.1:* localhost:*",
            f"AllowUsers {user}",
            f"PidFile {home}/.ssh/sshd.pid",
            "Subsystem sftp internal-sftp",
            "LogLevel ERROR",
            "",
        )
    )


def serve(settings):
    # The SDK may persist refreshed tokens in the private home. Prevent its
    # optional dotenv export from writing credentials into the working folder.
    os.umask(0o077)
    os.environ["DOTENV_WRITE"] = "false"
    core = Core()
    catalogue = Catalogue(object_store(settings))
    key, workspace = settings["id"], settings["workspace"]
    stopped = False
    children = []
    writer = None
    backup = None

    def stop(*unused):
        nonlocal stopped
        stopped = True

    for value in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(value, stop)

    def update(**values):
        catalogue.change(
            lambda state: state.setdefault("hosts", {}).get(key, {}).update(values)
        )

    try:
        # Submission acknowledgement is stored separately so a transient client
        # disconnect cannot make the runtime guess a different native run ID.
        deadline = time.monotonic() + 120
        while not stopped:
            record = catalogue.read().get("hosts", {}).get(key)
            if not record or record.get("cancel"):
                raise AtlasError("Host intent was cancelled before startup")
            native = record.get("native_id")
            if native:
                break
            if time.monotonic() >= deadline:
                raise AtlasError(
                    "Host acknowledgement unavailable; no duplicate host was started"
                )
            time.sleep(1)
        if stopped:
            return 130
        raw = core.get(f"/api/v1/-/{settings['project']}/runs/{native}")
        verify_claim(raw, settings["storage"]["claim"])
        from .session_storage import require_volume

        require_volume(core, settings["project"], settings["storage"])
        root = initialize(catalogue, settings["storage"], workspace)
        writer, _ = catalogue.begin(workspace, "host-" + key)
        catalogue.change(
            lambda state: state["workspaces"][workspace].update(
                storage={**settings["storage"], "verified": True}
            )
        )
        update(storage_initialized=True)
        backup = SharedBackup(catalogue, workspace, root, writer)
        backup.start()
        home = Path.home()
        session_configuration = home / ".config/slurm-atlas/session.json"
        config.write(
            {
                "project": settings["project"],
                "image": settings["image"],
                "workspace": settings["workspace_name"],
                "remote_host": key,
            },
            session_configuration,
        )
        (home / ".ssh").mkdir(mode=0o700, exist_ok=True)
        (home / ".ssh").chmod(0o700)
        private_text(home / ".ssh/authorized_keys", settings["public_key"] + "\n")
        import shlex
        import sys

        path = (
            str(home / ".local/bin")
            + ":/opt/atlas-runtime/bin:/usr/local/bin:/usr/bin:/bin"
        )
        private_text(
            home / ".ssh/environment",
            ssh_environment(dict(os.environ))
            + "PATH="
            + path
            + "\nATLAS_CONFIG_FILE="
            + str(session_configuration)
            + "\nDOTENV_WRITE=false\n",
        )
        for name in (
            "sbatch",
            "srun",
            "squeue",
            "sinfo",
            "sacct",
            "sstat",
            "scontrol",
            "scancel",
        ):
            executable = home / ".local/bin" / name
            private_text(
                executable,
                '#!/bin/sh\ncase "$PWD/" in '
                + shlex.quote(str(root) + "/")
                + "*) ;; *) cd "
                + shlex.quote(str(root))
                + " || exit 1 ;; esac\nexec "
                + shlex.quote(sys.executable)
                + " -m slurm_atlas "
                + name
                + ' "$@"\n',
            )
            executable.chmod(0o700)
        startup = (
            "export PATH=" + shlex.quote(path) + "\ncd " + shlex.quote(str(root)) + "\n"
        )
        private_text(home / ".bash_profile", startup)
        private_text(home / ".bashrc", "export PATH=" + shlex.quote(path) + "\n")
        host_key = home / ".ssh/host_ed25519"
        if not host_key.exists():
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(host_key)],
                check=True,
            )
        public_key = host_key.with_suffix(".pub").read_text().strip()
        sshd_config = home / ".ssh/sshd_config"
        private_text(sshd_config, ssh_configuration(home, settings["user"]))
        server_environment = {
            **os.environ,
            "PATH": path,
            "ATLAS_CONFIG_FILE": str(session_configuration),
        }
        if settings.get("vscode"):
            children.append(
                subprocess.Popen(
                    [
                        "code-server",
                        "--bind-addr",
                        "127.0.0.1:8080",
                        "--auth",
                        "none",
                        str(root),
                    ],
                    cwd=root,
                    env=server_environment,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        if settings.get("transport") == "websocket":
            children.append(
                subprocess.Popen(
                    [sys.executable, "-m", "slurm_atlas.ssh_transport"],
                    cwd=root,
                    env=server_environment,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        children.append(
            subprocess.Popen(
                ["/usr/sbin/sshd", "-D", "-e", "-f", str(sshd_config)], cwd=root
            )
        )
        time.sleep(0.5)
        if any(child.poll() is not None for child in children):
            raise AtlasError(
                "SSH/editor process failed to start; inspect the server image"
            )
        # Record public identity only. No private keys, runtime tokens or cookies
        # are emitted in logs or stored in the shared catalogue.
        update(
            state="READY",
            host_key=public_key,
            vscode=bool(settings.get("vscode")),
            started=time.time(),
        )
        volume_check = time.monotonic()
        drain_ticket = None
        last_request = None
        while not stopped:
            if any(child.poll() is not None for child in children):
                raise AtlasError("SSH/editor process exited")
            if time.monotonic() - volume_check >= 30:
                require_volume(core, settings["project"], settings["storage"])
                volume_check = time.monotonic()
            snapshot = catalogue.read()
            record = snapshot.get("hosts", {}).get(key, {})
            if snapshot["workspaces"][workspace].get("active_host") not in (None, key):
                raise AtlasError("Host was replaced; its SSH service is stopping")
            backup.interval = snapshot["workspaces"][workspace]["policy"][
                "save_interval"
            ]
            if record.get("backup_request") != last_request:
                last_request = record.get("backup_request")
                backup.request()
            if record.get("cancel"):
                active = []
                for job in catalogue.read()["jobs"].values():
                    if job.get("workspace") != workspace or job.get("state") in (
                        "COMPLETED",
                        "ERROR",
                        "STOPPED",
                        "CANCELLED",
                        "TIMEOUT",
                        "STARTUP_ERROR",
                        "WORKSPACE_CONFLICT",
                    ):
                        continue
                    if job.get("native_id"):
                        try:
                            native_job = core.get(
                                f"/api/v1/-/{settings['project']}/runs/{job['native_id']}"
                            )
                        except Exception:
                            # Losing a record/network access is not proof that
                            # its filesystem writer stopped. Keep draining.
                            active.append(job)
                            continue
                        if (native_job.get("status") or {}).get("state") in (
                            "COMPLETED",
                            "ERROR",
                            "STOPPED",
                        ):
                            continue
                    active.append(job)
                update(state="DRAINING", active_jobs=len(active))
                if not active and drain_ticket is None:
                    drain_ticket = backup.request()
                if (
                    not active
                    and drain_ticket is not None
                    and backup.succeeded(drain_ticket)
                ):
                    update(state="STOPPED", finished=time.time(), backup_complete=True)
                    core.stop(settings["project"], native)
                    return 0
            catalogue.renew(writer)
            time.sleep(2)
        update(state="STOPPED", finished=time.time())
        return 0
    except Exception as exc:
        import traceback

        locations = [
            f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
            for frame in traceback.extract_tb(exc.__traceback__)
        ]
        update(
            error_location=" -> ".join(locations),
            state="ERROR",
            error_type=type(exc).__name__,
            message=str(exc)
            if isinstance(exc, AtlasError)
            else "Host initialization failed; inspect runtime/image prerequisites",
        )
        return 1
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        if backup:
            backup.close()
        if writer:
            catalogue.finish(writer)
