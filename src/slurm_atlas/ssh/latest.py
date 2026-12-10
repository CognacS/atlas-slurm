"""Resolve the project-scoped @last SSH target before OpenSSH reads its options."""

import argparse
import json
import os
from pathlib import Path
import sys

from slurm_atlas.backend.core import Core, authenticated_username
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.access import alias, atomic_text, ssh_home, slot
from slurm_atlas.jobs.interactive import connect, install_alias
from slurm_atlas.jobs.ids import last_submitted
from slurm_atlas.jobs.service import Service


def register(service, reference="@last"):
    """Install a stable alias without requiring an allocation to be running yet."""
    from slurm_atlas.ssh.access import migrate_managed_commands

    if os.name == "nt":
        raise AtlasError("Automatic Atlas SSH targets require Linux, macOS or WSL")
    migrate_managed_commands()
    project = service.config["project"]
    owner = authenticated_username(service.core)
    suffix = "lastint" if reference == "@lastint" else "last"
    name = alias(project, suffix)
    directory = ssh_home() / ".ssh" / "atlas-last"
    if directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link latest-job SSH directory")
    directory = directory / slot(project, owner, suffix + "-job", service.core)
    if directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link latest-job SSH directory")
    settings = directory / "settings.json"
    choices = {"project": project, "_ssh_owner": owner, "_job_reference": reference}
    if service.config.get("remote_host"):
        choices["remote_host"] = service.config["remote_host"]
    atomic_text(settings, json.dumps(choices))
    from slurm_atlas.ssh.dynamic import configuration

    private = identity_file(directory)
    text = configuration(settings, name, private)
    path = install_alias("last-" + directory.name + ".conf", text)
    return {"alias": name, "config": path}


def identity_file(directory):
    """Concurrent registrations must never prompt to overwrite an SSH key."""
    import fcntl
    import subprocess

    private = directory / "id_ed25519"
    lock = directory / ".identity.lock"
    if private.is_symlink() or lock.is_symlink():
        raise AtlasError("Refusing a symbolic-link SSH identity or lock")
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if not private.exists():
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(private)],
                check=True,
                timeout=15,
                stdin=subprocess.DEVNULL,
            )
            private.chmod(0o600)
    return private


def prepare(settings):
    """Publish one coherent, verified target; a failed refresh cannot use it."""
    settings = Path(settings)
    if settings.is_symlink() or settings.parent.is_symlink():
        raise AtlasError("Refusing symbolic-link latest-job SSH settings")
    choices = json.loads(settings.read_text())
    os.environ["ATLAS_CONFIG_FILE"] = str(settings)
    from slurm_atlas.backend.context import scoped

    core = scoped(Core())
    if authenticated_username(core) != choices["_ssh_owner"]:
        raise AtlasError("The latest-job SSH target belongs to another Atlas account")
    service = Service(core, choices)
    reference = choices.get("_job_reference", "@last")
    key = (
        last_submitted(service, interactive=True)
        if reference == "@lastint"
        else last_submitted(service)
    )
    # Reuse ownership checks, native endpoint verification, per-job identities,
    # strict host-key pins and jump-host authorization from normal connections.
    target = connect(service, key)
    text = Path(target["config"]).read_text()
    name = alias(choices["project"], "lastint" if reference == "@lastint" else "last")
    header = "Host " + target["alias"] + "\n"
    if not text.startswith(header):
        raise AtlasError("Unexpected verified job SSH configuration")
    text = text.replace(header, "Host " + name + "\n", 1)
    # The private invocation already carries the correctly quoted jump command.
    # Use it here too: OpenSSH's implicit ProxyJump may mishandle paths with spaces.
    proxy = next(
        (
            part.removeprefix("ProxyCommand=")
            for part in target["ssh"]
            if part.startswith("ProxyCommand=")
        ),
        "none",
    )
    lines = text.splitlines(keepends=True)
    lines.insert(
        1, "  ControlMaster no\n  ControlPath none\n  ProxyCommand " + proxy + "\n"
    )
    atomic_text(settings.parent / "target.conf", "".join(lines))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("settings")
    args = parser.parse_args(argv)
    try:
        prepare(args.settings)
    except Exception as exc:
        # Match exec's stdout is not a user interface. Keep errors on stderr,
        # without exposing SDK payloads, credentials or arbitrary exception text.
        message = str(exc) if isinstance(exc, AtlasError) else type(exc).__name__
        print("atlas: Cannot connect to @last: " + message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
