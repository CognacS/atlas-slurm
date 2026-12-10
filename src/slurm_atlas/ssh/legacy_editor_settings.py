"""Automatic local Remote SSH settings, preserving JSONC comments and other hosts."""

import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.access import atomic_text

# VS Code appends its own .vscode-server directory to serverInstallPath.
SERVER_PARENT = "/home/atlas"
STRINGS_AND_COMMENTS = re.compile(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/')
TRAILING_COMMAS = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])')


def clean_jsonc(text):
    """Mask comments/commas without changing offsets used for surgical edits."""

    def mask(match):
        value = match.group()
        if value.startswith('"'):
            return value
        return "".join(c if c in "\r\n" else " " for c in value)

    clean = STRINGS_AND_COMMENTS.sub(mask, text)
    clean = TRAILING_COMMAS.sub(mask, clean)
    if clean.startswith("\ufeff"):
        clean = " " + clean[1:]
    return clean


def update_property(text, key, replacement):
    """Replace only one property's values; retain unrelated text verbatim."""
    clean = clean_jsonc(text)
    try:
        data = json.loads(clean)
    except ValueError as exc:
        raise AtlasError("Cannot update malformed VS Code settings") from exc
    if not isinstance(data, dict):
        raise AtlasError("VS Code settings must contain a JSON object")
    decoder = json.JSONDecoder()
    position = clean.index("{") + 1
    spans = []
    while True:
        while clean[position].isspace() or clean[position] == ",":
            position += 1
        if clean[position] == "}":
            break
        name, position = decoder.raw_decode(clean, position)
        position = clean.index(":", position) + 1
        while clean[position].isspace():
            position += 1
        start = position
        _, position = decoder.raw_decode(clean, position)
        if name == key:
            spans.append((start, position))
    if spans:
        # Duplicate keys must all agree after editing; don't leave an earlier
        # value that another JSONC consumer might interpret differently.
        for start, end in reversed(spans):
            text = text[:start] + replacement(text[start:end]) + text[end:]
        return text
    opening = clean.index("{") + 1
    entry = "\n    " + json.dumps(key) + ": " + replacement(None)
    return text[:opening] + entry + ("," if data else "") + "\n" + text[opening:]


def settings_paths():
    """Native desktop settings locations; no macOS-specific installation rule."""
    portable = os.environ.get("VSCODE_PORTABLE")
    if portable:
        return [Path(portable) / "user-data/User/settings.json"]
    if sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    existing = [
        base / name / "User/settings.json"
        for name in ("Code", "Code - Insiders", "VSCodium")
        if (base / name / "User").is_dir()
    ]
    return existing or [base / "Code/User/settings.json"]


def ssh_launcher(settings, preferred=None):
    """Wrap each editor's existing SSH executable, preserving other targets."""
    from slurm_atlas.ssh.access import ssh_home

    identifier = hashlib.sha256(str(settings).encode()).hexdigest()[:16]
    root = ssh_home() / ".ssh/atlas-vscode"
    directory = root / identifier
    if root.is_symlink() or directory.is_symlink():
        raise AtlasError("Refusing a symbolic-link VS Code SSH helper directory")
    path = directory / "ssh"
    saved = directory / "transport.json"
    if preferred and preferred != str(path):
        ssh = preferred
    elif saved.exists():
        if saved.is_symlink():
            raise AtlasError("Refusing symbolic-link SSH transport settings")
        ssh = json.loads(saved.read_text())["ssh"]
    else:
        ssh = shutil.which("ssh")
    if (
        not isinstance(ssh, str)
        or not Path(ssh).is_file()
        or not os.access(ssh, os.X_OK)
    ):
        raise AtlasError(
            "A working OpenSSH executable is required for VS Code connections"
        )
    bootstrap = (
        "import sys; sys.path.insert(0, "
        + repr(str(Path(__file__).resolve().parents[2]))
        + "); from slurm_atlas.ssh.legacy_editor_ssh import main; raise SystemExit(main())"
    )
    command = shlex.join(
        [
            sys.executable,
            "-c",
            bootstrap,
            "--ssh",
            ssh,
            "--editor-config",
            str(directory),
            "--",
        ]
    )
    atomic_text(saved, json.dumps({"ssh": ssh}))
    atomic_text(path, "#!/bin/sh\nexec " + command + ' "$@"\n')
    path.chmod(0o700)
    # Remote SSH can fall back to a local download and SCP. Route that transfer
    # through the same resolver instead of inferring a nonexistent sibling scp.
    scp = shutil.which("scp")
    if scp:
        transfer = directory / "scp"
        atomic_text(
            transfer,
            "#!/bin/sh\nexec " + shlex.join([scp, "-S", str(path)]) + ' "$@"\n',
        )
        transfer.chmod(0o700)
    return str(path)


def refresh_ssh_config(directory):
    """Keep VS Code's own parser away from network-backed Match exec entries."""
    from slurm_atlas.ssh.access import alias as host_alias, ssh_home

    directory = Path(directory)
    source = Path(json.loads((directory / "config-source.json").read_text())["source"])
    home = ssh_home()
    generated = []
    dynamic = set()
    for settings in sorted((home / ".ssh/atlas-last").glob("*/settings.json")):
        choices = json.loads(settings.read_text())
        managed = home / ".ssh/atlas" / ("last-" + settings.parent.name + ".conf")
        if (
            managed.exists()
            and "# Atlas connection-time resolver" in managed.read_text()
        ):
            continue
        name = host_alias(
            choices["project"],
            "lastint" if choices.get("_job_reference") == "@lastint" else "last",
        )
        generated.append(
            f"Host {name}\n  HostName 127.0.0.1\n  User atlas\n  Port 2222\n"
        )
        dynamic.add(home / ".ssh/atlas" / ("last-" + settings.parent.name + ".conf"))
    generated.append("Host *\n")
    previous = source.read_text() if source.exists() else ""
    for line in previous.splitlines(keepends=True):
        directive = line.lstrip().split(None, 1)
        if not directive or directive[0].lower() != "include":
            generated.append(line)
            continue
        words = shlex.split(line, comments=True)
        replacements = []
        changed = False
        for pattern in words[1:]:
            path = Path(pattern).expanduser()
            if not path.is_absolute():
                path = home / ".ssh" / path
            matches = [Path(match) for match in sorted(glob.glob(str(path)))]
            if any(match in dynamic for match in matches):
                changed = True
                replacements.extend(
                    str(match) for match in matches if match not in dynamic
                )
            else:
                replacements.append(pattern)
        if changed:
            generated.extend(
                "Include "
                + json.dumps(str(path).replace("\\", "/"), ensure_ascii=False)
                + "\n"
                for path in replacements
            )
        else:
            generated.append(line)
    target = directory / "config"
    atomic_text(target, "".join(generated))
    return str(target)


def ssh_configuration(launcher, preferred=None):
    """Preserve the user's source config; refresh a private editor-only view."""
    from slurm_atlas.ssh.access import ssh_home

    directory = Path(launcher).parent
    target = directory / "config"
    metadata = directory / "config-source.json"
    if preferred and preferred != str(target):
        source = str(Path(preferred).expanduser())
    elif metadata.exists():
        source = json.loads(metadata.read_text())["source"]
    else:
        source = str(ssh_home() / ".ssh/config")
    if Path(source) == target:
        raise AtlasError("The editor SSH configuration cannot include itself")
    atomic_text(metadata, json.dumps({"source": source}))
    return refresh_ssh_config(directory)


def configure(alias):
    """Configure registered desktop targets; hosts have no local editor to edit."""
    if config.remote_interface():
        return []
    changed = []
    for path in settings_paths():
        path = Path(path)
        if path.is_symlink():
            raise AtlasError("Refusing symbolic-link VS Code settings")
        previous = path.read_text(encoding="utf-8") if path.exists() else "{}\n"
        try:
            preferences = json.loads(clean_jsonc(previous))
        except ValueError as exc:
            raise AtlasError("Cannot update malformed VS Code settings") from exc
        if not isinstance(preferences, dict):
            raise AtlasError("VS Code settings must contain a JSON object")
        launcher = ssh_launcher(path, preferences.get("remote.SSH.path"))
        updated = update_property(
            previous, "remote.SSH.path", lambda _: json.dumps(launcher)
        )
        editor_config = ssh_configuration(
            launcher, preferences.get("remote.SSH.configFile")
        )
        updated = update_property(
            updated, "remote.SSH.configFile", lambda _: json.dumps(editor_config)
        )

        def install_path(value):
            if value is None or clean_jsonc(value).strip() == "null":
                value = "{}"
            return update_property(value, alias, lambda _: json.dumps(SERVER_PARENT))

        updated = update_property(updated, "remote.SSH.serverInstallPath", install_path)
        updated = update_property(
            updated,
            "remote.SSH.remotePlatform",
            lambda value: update_property(
                "{}"
                if value is None or clean_jsonc(value).strip() == "null"
                else value,
                alias,
                lambda _: '"linux"',
            ),
        )
        if updated == previous:
            continue
        backup = path.with_name(path.name + ".atlas-backup")
        if path.exists() and not backup.exists():
            atomic_text(backup, previous)
        atomic_text(path, updated)
        changed.append(str(path))
    return changed
