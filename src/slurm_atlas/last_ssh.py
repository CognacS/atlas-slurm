"""Resolve the project-scoped @last SSH target before OpenSSH reads its options."""

import argparse
import json
import os
from pathlib import Path
import shlex
import sys

from .core import Core, authenticated_username
from .errors import AtlasError
from .host_access import alias, atomic_text, ssh_home, slot
from .interactive import connect, install_alias, ssh_quote
from .job_ids import last_submitted
from .service import Service


def register(service):
    """Install a stable alias without requiring an allocation to be running yet."""
    project = service.config["project"]
    owner = authenticated_username(service.core)
    name = alias(project, "last")
    directory = ssh_home() / ".ssh" / "atlas-last"
    if directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link latest-job SSH directory")
    directory = directory / slot(project, owner, "last-job", service.core)
    if directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link latest-job SSH directory")
    settings = directory / "settings.json"
    choices = {"project": project, "_ssh_owner": owner}
    if service.config.get("remote_host"):
        choices["remote_host"] = service.config["remote_host"]
    atomic_text(settings, json.dumps(choices))
    # Host wrappers may use a private source overlay. Pin that same installation,
    # rather than depending on VS Code's PATH, working directory or PYTHONPATH.
    bootstrap = (
        "import sys; sys.path.insert(0, "
        + repr(str(Path(__file__).resolve().parent.parent))
        + "); from slurm_atlas.last_ssh import main; raise SystemExit(main())"
    )
    command = shlex.join([sys.executable, "-c", bootstrap, str(settings)])
    if any(ord(c) < 32 or ord(c) == 127 for c in command):
        raise AtlasError("Invalid control character in SSH command configuration")
    # OpenSSH expands percent tokens and unquotes the Match exec argument before
    # passing it to the shell. Escape both layers; paths can contain spaces.
    command = command.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    text = (
        f"Host {name}\n"
        f'Match originalhost {name} exec "{command}"\n'
        f"  Include {ssh_quote(directory / 'target.conf')}\n"
        f"Host {name}\n"
        "  HostName atlas-no-live-allocation.invalid\n"
        "  ProxyCommand false\n"
        "  ControlMaster no\n"
        "  ControlPath none\n"
        "Host *\n"
    )
    path = install_alias("last-" + directory.name + ".conf", text)
    return {"alias": name, "config": path}


def prepare(settings):
    """Publish one coherent, verified target; a failed refresh cannot use it."""
    settings = Path(settings)
    if settings.is_symlink() or settings.parent.is_symlink():
        raise AtlasError("Refusing symbolic-link latest-job SSH settings")
    choices = json.loads(settings.read_text())
    os.environ["ATLAS_CONFIG_FILE"] = str(settings)
    core = Core()
    if authenticated_username(core) != choices["_ssh_owner"]:
        raise AtlasError("The latest-job SSH target belongs to another Atlas account")
    service = Service(core, choices)
    key = last_submitted(service)
    # Reuse ownership checks, native endpoint verification, per-job identities,
    # strict host-key pins and jump-host authorization from normal connections.
    target = connect(service, key)
    text = Path(target["config"]).read_text()
    name = alias(choices["project"], "last")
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
