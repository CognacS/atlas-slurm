"""Persistent user files; native SDK credentials always use a private path."""

import hashlib
from pathlib import Path

from slurm_atlas.common.errors import AtlasError


def location(root, owner):
    identifier = hashlib.sha256(owner.encode()).hexdigest()[:16]
    return str(Path(root) / ".atlas-home" / identifier)


def prepare(root, home):
    root, home = Path(root), Path(home)
    if not home.resolve().is_relative_to(root.resolve()) or home.is_symlink():
        raise AtlasError("Persistent home must stay inside its shared workspace")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    return home


def install_shell(private_home, home, root, *, appearance=None, environment=None):
    """Restore CLI discovery in fresh VS Code shells without sharing secrets."""
    import os
    import shlex
    import tempfile
    from slurm_atlas.common.config import private_text

    private_home, home, root = Path(private_home), Path(home), Path(root)
    if not home.resolve().is_relative_to(root.resolve()):
        raise AtlasError("Shell configuration must stay inside the shared workspace")
    script = private_home / ".config/slurm-atlas/shell.sh"
    binary = shlex.quote(str(private_home / ".local/bin"))
    body = (
        "# Atlas host shell integration. No credentials are stored here.\n"
        + "_atlas_bin="
        + binary
        + "\n"
        + 'case ":${PATH-}:" in *":${_atlas_bin}:"*) ;; *) PATH="${_atlas_bin}${PATH:+:$PATH}" ;; esac\n'
        + "export PATH\nunset _atlas_bin\n"
        + "export ATLAS_CONFIG_FILE="
        + shlex.quote(str(script.parent / "session.json"))
        + "\n"
        + "export DH_CONFIG="
        + shlex.quote(str(private_home / ".dhcore.ini"))
        + "\n"
        + "export DOTENV_WRITE=false\n"
        + "export VSCODE_AGENT_FOLDER="
        + shlex.quote(str(private_home / ".vscode-server"))
        + "\n"
    )
    if appearance:
        body += shell_appearance(home, root, appearance)
    if environment:
        from slurm_atlas.jobs.environment import shell_activation

        body += shell_activation(root, environment)
    from slurm_atlas.ssh.access import atomic_text

    atomic_text(script, body)
    marker = "# Atlas host shell integration"
    quoted = shlex.quote(str(script))
    hook = marker + "\n[ ! -r " + quoted + " ] || . " + quoted + "\n\n"
    for name in (".bashrc", ".bash_profile"):
        path = home / name
        if path.is_symlink():
            raise AtlasError("Refusing a symbolic-link shell configuration")
        previous = path.read_text() if path.exists() else ""
        contents = previous
        if marker in previous.splitlines() and contents == previous:
            continue
        if marker not in previous.splitlines():
            contents = hook + contents
        backup = path.with_name(name + ".atlas-backup")
        if path.exists() and not backup.exists():
            private_text(backup, previous)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        fd, temporary = tempfile.mkstemp(prefix=".atlas-shell-", dir=home)
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w") as stream:
                # Install before common noninteractive early-return guards.
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    login_home(
        private_home, home, root, appearance.get("workspace") if appearance else None
    )


def login_home(private_home, home, root, workspace=None):
    """Replace only Atlas's exact generated login-cd lines, keeping user edits."""
    import shlex
    from slurm_atlas.common.config import private_text
    from slurm_atlas.ssh.access import atomic_text

    roots = {"cd " + shlex.quote(str(root))}
    if workspace:
        roots.add("cd " + shlex.quote(str(workspace)))
    changed = []
    for path in {Path(private_home) / ".bash_profile", Path(home) / ".bash_profile"}:
        if path.is_symlink():
            raise AtlasError("Refusing a symbolic-link login profile")
        if not path.is_file():
            continue
        previous = path.read_text()
        updated = "".join(
            'cd -- "$HOME"\n' if line.rstrip("\n") in roots else line
            for line in previous.splitlines(keepends=True)
        )
        if updated == previous:
            continue
        backup = path.with_name(path.name + ".atlas-backup")
        if not backup.exists():
            private_text(backup, previous)
        mode = path.stat().st_mode & 0o777
        atomic_text(path, updated)
        path.chmod(mode)
        changed.append(str(path))
    return changed


def refresh_login_home(private_home):
    """Migrate a running host using only its generated private shell settings."""
    import shlex

    private_home = Path(private_home)
    script = private_home / ".config/slurm-atlas/shell.sh"
    environment = private_home / ".ssh/environment"
    if not script.is_file() or not environment.is_file():
        return []
    values = {}
    for line in script.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith(("_atlas_root=", "_atlas_workspace=")):
            key, value = shlex.split(stripped)[0].split("=", 1)
            values[key] = value
    homes = [
        line.partition("=")[2]
        for line in environment.read_text().splitlines()
        if line.startswith("HOME=")
    ]
    if not homes or "_atlas_root" not in values:
        return []
    home, root = Path(homes[-1]), Path(values["_atlas_root"])
    if not home.resolve().is_relative_to(root.resolve()):
        raise AtlasError("Login home must remain in the host workspace")
    return login_home(private_home, home, root, values.get("_atlas_workspace"))


def shell_appearance(home, root, appearance):
    """Emit title escapes only from an interactive prompt, never command output."""
    import shlex
    from slurm_atlas.hosts.paths import readable_name
    from slurm_atlas.common.user_names import owner_display

    user = owner_display(appearance["owner"]) or "user"
    host = readable_name(appearance["host"], "login")
    project = readable_name(appearance["project"], "project")
    title = "Atlas · " + project + " · " + host
    prompt = user + "@" + host + r":\w\$ "
    root = Path(root).resolve()
    canonical_home = location(root, appearance["owner"])
    friendly_workspace = appearance["workspace"]
    return "\n".join(
        [
            "",
            "# Readable home, prompt and title for interactive host shells.",
            "case $- in *i*)",
            "  export HOME=" + shlex.quote(str(home)),
            "  # Define conda activate without activating or replacing the base Python.",
            "  [ ! -r /opt/conda/etc/profile.d/conda.sh ] || . /opt/conda/etc/profile.d/conda.sh",
            "  _atlas_canonical_home=" + shlex.quote(canonical_home),
            "  _atlas_root=" + shlex.quote(str(root)),
            "  _atlas_workspace=" + shlex.quote(friendly_workspace),
            "  case $PWD in",
            '    "$_atlas_canonical_home") cd -- "$HOME" ;;',
            '    "$_atlas_canonical_home"/*) cd -- "$HOME/${PWD#"$_atlas_canonical_home"/}" ;;',
            '    "$_atlas_root") cd -- "$_atlas_workspace" ;;',
            '    "$_atlas_root"/*) cd -- "$_atlas_workspace/${PWD#"$_atlas_root"/}" ;;',
            "  esac",
            "  unset _atlas_canonical_home _atlas_root _atlas_workspace",
            "  case ${TERM-} in",
            "    ''|dumb) PS1=" + shlex.quote(prompt) + " ;;",
            "    *) PS1=" + shlex.quote(r"\[\e]0;" + title + r"\a\]" + prompt) + " ;;",
            "  esac",
            "esac",
            "",
        ]
    )


def install_terminal_settings(private_home):
    """Use shell title sequences for this host's VS Code terminals only.

    Preserve existing settings and back up changed files. JSONC files are left
    intact rather than dropping user comments or guessing a partial parse.
    """
    import json
    from slurm_atlas.common.config import private_text

    skipped = []
    for relative in (
        ".vscode-server/data/Machine/settings.json",
        ".code-server-private/User/settings.json",
    ):
        path = Path(private_home) / relative
        if not path.parent.resolve().is_relative_to(Path(private_home).resolve()):
            skipped.append(str(path))
            continue
        if path.is_symlink():
            raise AtlasError("Refusing a symbolic-link terminal settings file")
        previous = path.read_text() if path.exists() else None
        try:
            settings = json.loads(previous) if previous else {}
        except ValueError:
            skipped.append(str(path))
            continue
        if not isinstance(settings, dict):
            skipped.append(str(path))
            continue
        if settings.get("terminal.integrated.tabs.title") == "${sequence}":
            continue
        if previous is not None:
            backup = path.with_name(path.name + ".atlas-backup")
            if not backup.exists():
                private_text(backup, previous)
        settings["terminal.integrated.tabs.title"] = "${sequence}"
        private_text(path, json.dumps(settings, indent=2) + "\n")
    return skipped
