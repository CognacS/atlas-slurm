"""Stable per-account SSH aliases, isolated from the user's other SSH entries."""

import hashlib
from pathlib import Path
import re
import shlex
import sys

from slurm_atlas.common.config import private_text
from slurm_atlas.common.errors import AtlasError


def ssh_home():
    """Keep host-side SSH identities outside the persistent shared HOME."""
    from slurm_atlas.common.config import remote_interface

    if remote_interface():
        import os
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    return Path.home()


def slot(project, owner, name="login", core=None):
    endpoint = ""
    if core is not None and hasattr(core, "dh"):
        values = core.dh.get_credentials_and_config()
        endpoint = values.get("DHCORE_ENDPOINT") or values.get("dhcore_endpoint") or ""
        if not isinstance(endpoint, str):
            endpoint = ""
    return hashlib.sha256(
        (endpoint + "\0" + project + "\0" + owner + "\0" + name).encode()
    ).hexdigest()[:32]


def alias(project, name="login"):
    value = "atlas-" + project + ("" if name == "login" else "-" + name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", value):
        raise AtlasError("Project/host name cannot form a safe SSH alias")
    return value


def atomic_text(path, value):
    """Publish a complete SSH file; readers must never see a truncated config."""
    import os
    import tempfile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise AtlasError("Refusing a symbolic-link managed SSH file")
    if path.exists() and path.read_text() == value:
        return
    fd, temporary = tempfile.mkstemp(prefix=".atlas-ssh-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def register(core, project, key, record, install=True):
    """Serialize managed aliases and preserve the user's existing SSH config."""
    import fcntl

    migrate_managed_commands()
    directory = Path.home() / ".ssh" / "atlas"
    if directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link managed SSH directory")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = directory / ".lock"
    if lock.is_symlink():
        raise AtlasError("Refusing a symbolic-link SSH configuration lock")
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        return _register(core, project, key, record, directory, install)


def _register(core, project, key, record, directory, install):
    from slurm_atlas.hosts.sessions import connection_files

    name = alias(project, record["name"])
    identifier = slot(project, record["owner"], record["name"], core)
    target = directory / (identifier + ".conf")
    config = directory.parent / "config"
    if install and config.is_symlink():
        raise AtlasError(
            "SSH config is a symbolic link; add the Include manually or use --no-ssh-config"
        )
    content = config.read_text() if config.exists() else ""
    unmanaged = set()
    for line in content.splitlines():
        fields = line.strip().split()
        if fields and fields[0].lower() == "host":
            unmanaged.update(fields[1:])
    previous = None
    if target.exists():
        previous = next(
            (
                line.split()[1]
                for line in target.read_text().splitlines()
                if line.startswith("Host ")
            ),
            None,
        )
    if previous and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", previous):
        name = previous
    elif name in unmanaged or any(
        "Host " + name in path.read_text().splitlines()
        for path in directory.glob("*.conf")
        if path != target
    ):
        name += "-" + identifier[:8]
    if name in unmanaged:
        raise AtlasError("SSH alias " + name + " is already managed outside Atlas")
    command = shlex.join(
        [
            sys.executable,
            "-m",
            "slurm_atlas.ssh.transport",
            "--project",
            project,
            "--host",
            record["name"],
            "--owner",
            record["owner"],
        ]
    ).replace("%", "%%")
    if any(ord(character) < 32 or ord(character) == 127 for character in command):
        raise AtlasError("Invalid control character in SSH command configuration")
    ssh, original = connection_files(record, key, core, project, proxy_command=command)
    text = (
        Path(ssh[2])
        .read_text()
        .replace("Host " + original + "\n", "Host " + name + "\n", 1)
    )
    atomic_text(target, text)
    include = 'Include "' + str(directory / "*.conf").replace("\\", "/") + '"'
    if install and include not in content.splitlines():
        backup = config.with_name("config.atlas-backup")
        if content and not backup.exists():
            private_text(backup, content)
        # Includes can contain Host blocks. Reset their matching context before
        # the user's original global options so unrelated hosts retain behavior.
        atomic_text(
            config, "# Atlas managed login hosts\n" + include + "\n\nHost *\n" + content
        )
    return {
        "ssh_alias": name,
        "ssh_config": str(target),
        "connect": "ssh " + name,
        "include": include,
    }


def migrate_managed_commands():
    """Repair generated pre-layout helpers without touching user SSH entries."""
    replacements = {
        "slurm_atlas.ssh_transport": "slurm_atlas.ssh.transport",
        "slurm_atlas.last_ssh": "slurm_atlas.ssh.latest",
        "slurm_atlas.editor_ssh": "slurm_atlas.ssh.legacy_editor_ssh",
    }
    base = ssh_home() / ".ssh"
    candidates = list((base / "atlas").glob("*.conf"))
    candidates.extend((base / "atlas-vscode").glob("*/ssh"))
    for path in candidates:
        if path.is_symlink() or path.parent.is_symlink():
            raise AtlasError("Refusing a symbolic-link managed SSH helper")
        previous = path.read_text()
        updated = previous
        for old, new in replacements.items():
            updated = updated.replace(old, new)
        if updated != previous:
            atomic_text(path, updated)
            if path.name == "ssh":
                path.chmod(0o700)
