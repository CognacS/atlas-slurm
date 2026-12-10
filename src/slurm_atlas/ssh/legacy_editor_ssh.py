"""Keep VS Code's SSH configuration queries offline; verify @last on connection."""

import argparse
import json
import os
import sys

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.access import alias, atomic_text, ssh_home

# OpenSSH options whose next argument is a value, unless attached to the flag.
VALUE_OPTIONS = frozenset("BbcDEeFIiJLlmOoPpQRSWw")
FLAG_OPTIONS = frozenset("46AaCfGgKkMNnqsTtVvXxYy")


def invocation(arguments):
    """Find the destination without mistaking option values or remote commands."""
    index, query = 0, False
    without_config = []
    while index < len(arguments):
        word = arguments[index]
        if word == "--":
            without_config.extend(arguments[index:])
            return (
                arguments[index + 1] if index + 1 < len(arguments) else None,
                query,
                without_config,
            )
        if not word.startswith("-") or word == "-":
            return word, query, without_config + arguments[index:]
        flags = word[1:]
        for offset, option in enumerate(flags):
            if option in VALUE_OPTIONS:
                attached = offset + 1 < len(flags)
                if option == "F":
                    if offset:
                        without_config.append("-" + flags[:offset])
                else:
                    without_config.append(word)
                if not attached:
                    index += 1
                    if index >= len(arguments):
                        return None, query, arguments
                    if option != "F":
                        without_config.append(arguments[index])
                break
            if option not in FLAG_OPTIONS:
                return None, query, arguments  # Let OpenSSH diagnose unknown syntax.
            query = query or option == "G"
        else:
            without_config.append(word)
        index += 1
    return None, query, arguments


def configuration(arguments):
    destination, query, arguments_without_config = invocation(arguments)
    if not destination:
        return arguments
    hostname = destination.rsplit("@", 1)[-1]
    if not hostname.startswith("atlas-") or not hostname.endswith(
        ("-last", "-lastint")
    ):
        return arguments
    candidates = []
    for settings in (ssh_home() / ".ssh/atlas-last").glob("*/settings.json"):
        choices = json.loads(settings.read_text())
        if hostname == alias(
            choices["project"],
            "lastint" if choices.get("_job_reference") == "@lastint" else "last",
        ):
            candidates.append(settings)
    if not candidates:
        return arguments
    if len(candidates) != 1:
        raise AtlasError("Several accounts registered this latest-job SSH alias")
    settings = candidates[0]
    managed = ssh_home() / ".ssh/atlas" / ("last-" + settings.parent.name + ".conf")
    if managed.exists() and "# Atlas connection-time resolver" in managed.read_text():
        return arguments
    if query:
        # -G only prints configuration. It must not authorize keys, perform
        # network I/O or block the editor's extension host event loop.
        target = settings.parent / "preview.conf"
        atomic_text(
            target,
            f"Host {hostname}\n  HostName 127.0.0.1\n  User atlas\n  Port 2222\n",
        )
    else:
        from slurm_atlas.ssh.latest import prepare

        # VS Code pipes its installer into SSH. Internal setup connections must
        # see EOF, not consume bytes intended for the final remote shell. Guard
        # the descriptor too: redirecting sys.stdin alone does not affect child
        # processes that inherit fd 0.
        original_input = os.dup(0)
        try:
            with open(os.devnull, "rb") as empty:
                os.dup2(empty.fileno(), 0)
            prepare(settings)
        finally:
            os.dup2(original_input, 0)
            os.close(original_input)
        target = settings.parent / "target.conf"
    return ["-F", str(target), *arguments_without_config]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh", required=True)
    parser.add_argument("--editor-config")
    args, remainder = parser.parse_known_args(argv)
    # The shell launcher separates our own options from OpenSSH's arguments.
    if remainder[:1] == ["--"]:
        remainder = remainder[1:]
    try:
        if args.editor_config:
            from slurm_atlas.ssh.legacy_editor_settings import refresh_ssh_config

            refresh_ssh_config(args.editor_config)
        arguments = configuration(remainder)
        os.execv(args.ssh, [args.ssh, *arguments])
    except Exception as exc:
        message = str(exc) if isinstance(exc, AtlasError) else type(exc).__name__
        print("atlas: SSH connection failed: " + message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
