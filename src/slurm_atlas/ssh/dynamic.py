"""Resolve fixed SSH aliases only when connecting, never during config discovery.

The proxy binds one verified allocation and its host key to the outer OpenSSH
process. KnownHostsCommand reads that binding after the handshake arrives, so
simultaneous connections cannot select each other's latest-job host keys.
"""

import argparse
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import shlex
import socket
import sys

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.ssh.access import alias, atomic_text


def configuration(settings, name, identity):
    settings = Path(settings)
    bootstrap = (
        "import sys; sys.path.insert(0, "
        + repr(str(Path(__file__).resolve().parents[2]))
        + "); from slurm_atlas.ssh.dynamic import main; raise SystemExit(main())"
    )
    helper = settings.parent / "known-hosts"
    command = shlex.join([sys.executable, "-c", bootstrap])
    # KnownHostsCommand invokes an executable directly; a shell script with exec
    # preserves the outer SSH parent PID, just like ProxyCommand's explicit exec.
    atomic_text(
        helper,
        "#!/bin/sh\nexec "
        + command
        + " known "
        + shlex.quote(str(settings))
        + ' "$@"\n',
    )
    helper.chmod(0o700)
    from slurm_atlas.jobs.interactive import ssh_quote

    proxy = "exec " + command + " proxy " + shlex.quote(str(settings))
    if any(ord(c) < 32 or ord(c) == 127 for c in proxy):
        raise AtlasError("Invalid SSH helper command")
    return "\n".join(
        [
            "# Atlas connection-time resolver; no Match exec.",
            "Host " + name,
            "  HostName 127.0.0.1",
            "  Port 2222",
            "  User atlas",
            "  IdentityFile " + ssh_quote(identity),
            "  IdentitiesOnly yes",
            "  HostKeyAlgorithms ssh-ed25519",
            "  StrictHostKeyChecking yes",
            "  HostKeyAlias " + name,
            "  UserKnownHostsFile /dev/null",
            "  GlobalKnownHostsFile /dev/null",
            "  CheckHostIP no",
            "  KnownHostsCommand " + ssh_quote(helper).replace("%", "%%") + " %I %K",
            "  ProxyCommand " + proxy.replace("%", "%%"),
            "  ForwardAgent no",
            "  ControlMaster no",
            "  ControlPath none",
            "  ServerAliveInterval 30",
            "Host *",
            "",
        ]
    )


def binding_path(settings):
    return Path(settings).parent / ("connection-" + str(os.getppid()) + ".json")


def known(settings, reason, offered):
    if reason == "ORDER":
        return  # The configured key algorithm is fixed; no lookup/network needed.
    record = json.loads(binding_path(settings).read_text())
    fields = record["key"].split()
    if len(fields) != 2 or fields[0] != "ssh-ed25519" or fields[1] != offered:
        raise AtlasError("The allocation host key does not match the verified binding")
    print(record["alias"] + " " + record["key"])


def proxy(settings):
    from slurm_atlas.backend.core import Core, authenticated_username
    from slurm_atlas.backend.context import scoped
    from slurm_atlas.jobs.service import Service
    from slurm_atlas.jobs.ids import last_submitted
    from slurm_atlas.jobs.interactive import connect
    from slurm_atlas.ssh.transport import stream_connection

    settings = Path(settings)
    if settings.is_symlink() or settings.parent.is_symlink():
        raise AtlasError("Refusing symbolic-link SSH resolver settings")
    choices = json.loads(settings.read_text())
    os.environ["ATLAS_CONFIG_FILE"] = str(settings)
    output = sys.stdout.buffer
    # IDEs pipe installer scripts into SSH. Setup subprocesses must see EOF,
    # leaving every installer byte for the final connection.
    original = os.dup(0)
    try:
        with open(os.devnull, "rb") as empty:
            os.dup2(empty.fileno(), 0)
        with redirect_stdout(sys.stderr):
            core = scoped(Core())
            if authenticated_username(core) != choices["_ssh_owner"]:
                raise AtlasError("The SSH alias belongs to another Atlas account")
            service = Service(core, choices)
            interactive = choices.get("_job_reference") == "@lastint"
            key = last_submitted(service, interactive=interactive)
            target = connect(
                service, key, identity_file=str(settings.parent / "id_ed25519")
            )
            endpoint = target["endpoint"]
            from slurm_atlas.hosts.sessions import public_host_key

            pin = " ".join(public_host_key(endpoint)[:2])
            name = alias(choices["project"], "lastint" if interactive else "last")
            atomic_text(
                binding_path(settings),
                json.dumps({"alias": name, "key": pin, "job": key}),
            )
            forwarding = next(
                (
                    p.removeprefix("ProxyCommand=")
                    for p in target["ssh"]
                    if p.startswith("ProxyCommand=")
                ),
                None,
            )
            if forwarding:
                forwarding = forwarding.replace("%h", endpoint["address"]).replace(
                    "%p", str(endpoint["port"])
                )
                argv = shlex.split(forwarding)
            else:
                argv = None
    finally:
        os.dup2(original, 0)
        os.close(original)
    if argv:
        os.execvp(argv[0], argv)
    else:
        with socket.create_connection(
            (endpoint["address"], endpoint["port"]), timeout=15
        ) as connection:
            connection.settimeout(None)
            stream_connection(connection, sys.stdin.buffer, output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("proxy", "known"))
    parser.add_argument("settings")
    parser.add_argument("reason", nargs="?")
    parser.add_argument("offered", nargs="?")
    args = parser.parse_args(argv)
    try:
        if args.action == "known":
            known(args.settings, args.reason, args.offered)
        else:
            proxy(args.settings)
        return 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, AtlasError) else type(exc).__name__
        print("atlas: SSH connection failed: " + message, file=sys.stderr)
        return 1
