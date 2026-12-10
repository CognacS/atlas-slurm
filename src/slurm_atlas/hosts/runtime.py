"""Dedicated login-host runtime. It does not install the allocation srun shim."""

import os
from pathlib import Path
import signal
import subprocess
import time

import slurm_atlas.common.config as config
from slurm_atlas.common.config import private_text
from slurm_atlas.backend.core import Core
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.runner import object_store
from slurm_atlas.storage.shared import verify_claim
from slurm_atlas.storage.live_backup import initialize, SharedBackup
from slurm_atlas.storage.catalogue import Catalogue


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
        from slurm_atlas.storage.session import require_volume

        require_volume(core, settings["project"], settings["storage"])
        root = initialize(catalogue, settings["storage"], workspace)
        writer, _ = catalogue.begin(workspace, "host-" + key)
        catalogue.change(
            lambda state: state["workspaces"][workspace].update(
                storage={**settings["storage"], "verified": True}
            )
        )
        recovery = catalogue.read()["workspaces"][workspace].get("recovery", {})
        update(
            storage_initialized=True,
            **(
                {
                    "recovery_id": recovery["id"],
                    "recovered_checkpoint": recovery["checkpoint"]["id"],
                }
                if recovery.get("state") == "RESTORING"
                else {}
            ),
        )
        backup = SharedBackup(catalogue, workspace, root, writer)
        backup.start()
        home = Path.home()
        working_home, working_root = home, root
        if settings.get("persistent_home"):
            from slurm_atlas.hosts.paths import aliases

            working_root, working_home = aliases(
                settings["storage"],
                settings["image"],
                settings["workspace_name"],
                settings["owner"],
            )
        from slurm_atlas.jobs.environment import ensure_default

        default_environment = (
            ensure_default(catalogue, workspace, root, working_home)
            if settings.get("persistent_home")
            else None
        )
        # HOME may be shared, but SDK refreshes and native SSH identities are not.
        from digitalhub.stores.client.common.config import get_client_config

        sdk_configuration = str(get_client_config().config_ini_path)
        session_configuration = home / ".config/slurm-atlas/session.json"
        session_configuration.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        session_configuration.parent.chmod(0o700)
        config.write(
            {
                "project": settings["project"],
                "image": settings["image"],
                "workspace": settings["workspace_name"],
                "remote_host": key,
                **(
                    {"revision": settings["revision"]}
                    if settings.get("revision")
                    else {}
                ),
            },
            session_configuration,
        )
        (home / ".ssh").mkdir(mode=0o700, exist_ok=True)
        (home / ".ssh").chmod(0o700)
        private_text(home / ".ssh/authorized_keys", settings["public_key"] + "\n")
        import shlex
        import sys

        path = ":".join(
            (
                str(home / ".local/bin"),
                str(working_home / ".local/bin"),
                os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "/opt/atlas-runtime/bin",
            )
        )
        private_text(
            home / ".ssh/environment",
            ssh_environment(dict(os.environ))
            + "PATH="
            + path
            + "\nATLAS_CONFIG_FILE="
            + str(session_configuration)
            + "\nDOTENV_WRITE=false\nDH_CONFIG="
            + sdk_configuration
            + "\nHOME="
            + str(working_home)
            + "\nVSCODE_AGENT_FOLDER="
            + str(home / ".vscode-server")
            + "\n",
        )
        for name in (
            "sbatch",
            "srun",
            "salloc",
            "squeue",
            "sinfo",
            "sacct",
            "sstat",
            "scontrol",
            "scancel",
            "atlas",
        ):
            executable = home / ".local/bin" / name
            private_text(
                executable,
                '#!/bin/sh\ncase "$(pwd -P)/" in '
                + shlex.quote(str(root) + "/")
                + "*) ;; *) cd "
                + shlex.quote(str(working_root))
                + " || exit 1 ;; esac\nexec "
                + shlex.quote(sys.executable)
                + " -m slurm_atlas "
                + (name if name != "atlas" else "")
                + ' "$@"\n',
            )
            executable.chmod(0o700)
        startup = (
            "export PATH="
            + shlex.quote(path)
            + "\ncd "
            + shlex.quote(str(working_home))
            + "\n"
        )
        private_text(home / ".bash_profile", startup)
        private_text(home / ".bashrc", "export PATH=" + shlex.quote(path) + "\n")
        if working_home != home:
            # Seed standard shell files once, preserving later user edits.
            defaults = {
                ".bash_profile": '[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"\ncd -- "$HOME"\n',
                ".bashrc": "# Persistent user shell configuration.\n",
            }
            for name, content in defaults.items():
                destination = working_home / name
                try:
                    with destination.open("x") as stream:
                        stream.write(content)
                except FileExistsError:
                    pass
        if working_home != home:
            from slurm_atlas.hosts.user_home import install_shell

            install_shell(
                home,
                working_home,
                root,
                environment=default_environment,
                appearance={
                    "owner": settings["owner"],
                    "host": record.get("name", "login"),
                    "project": settings["project"],
                    "workspace": str(working_root),
                },
            )
            from slurm_atlas.hosts.user_home import install_terminal_settings

            skipped_settings = install_terminal_settings(home)
            update(
                workspace_path=str(working_root),
                home_path=str(working_home),
                terminal_settings_manual=skipped_settings,
            )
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
            "HOME": str(working_home),
            "DH_CONFIG": sdk_configuration,
            "DOTENV_WRITE": "false",
            "VSCODE_AGENT_FOLDER": str(home / ".vscode-server"),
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
                        "--user-data-dir",
                        str(home / ".code-server-private"),
                        "--extensions-dir",
                        str(working_home / ".local/share/code-server/extensions"),
                        str(working_root),
                    ],
                    cwd=working_root,
                    env=server_environment,
                    stdout=subprocess.DEVNULL,
                    stderr=None,
                )
            )
        if settings.get("transport") == "websocket":
            children.append(
                subprocess.Popen(
                    [sys.executable, "-m", "slurm_atlas.ssh.transport"],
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
            failed = [
                Path(str(child.args[0])).name + ":" + str(child.returncode)
                for child in children
                if child.poll() is not None
            ]
            raise AtlasError(
                "SSH/editor process failed to start ("
                + ", ".join(failed)
                + "); inspect native logs"
            )
        # Record public identity only. No private keys, runtime tokens or cookies
        # are emitted in logs or stored in the shared catalogue.
        update(
            state="READY",
            host_key=public_key,
            vscode=bool(settings.get("vscode")),
            started=time.time(),
            backup_protocol=2,
        )
        from slurm_atlas.ssh.jump import launch as launch_jump

        launch_jump(settings["project"], key)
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
                backup.request(last_request)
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
                from slurm_atlas.storage.shared import active_operations

                active.extend(active_operations(catalogue.read(), workspace))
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
