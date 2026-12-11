"""One dispatcher for atlas COMMAND and the interactive atlas> shell."""

from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path
import sys

import slurm_atlas.common.config as config
from slurm_atlas.storage.file_commands import file_operation
from slurm_atlas.jobs.io import follow
from slurm_atlas.jobs.inspection import inspect_jobs, resource_info, job_action
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.script import option_parser, parse_request, Request, quantity
from slurm_atlas.jobs.service import Service
from slurm_atlas.storage.lifecycle import image_handler, workspace_handler


JOB_REFERENCE_HELP = (
    "Full job UID, unique prefix (at least five characters), or @last/@lastint"
)


# Keep a stable table schema even when there are no job rows to infer it from.
QUEUE_COLUMNS = {
    "id": "JOBID",
    "partition": "PARTITION",
    "name": "NAME",
    "user": "USER",
    "state": "ST",
    "time": "TIME",
    "time_limit": "TIME_LIMIT",
    "nodes": "NODES",
    "gpus": "GPUS",
    "nodelist_reason": "NODELIST(REASON)",
    "project": "PROJECT",
}


ACCOUNTING_COLUMNS = {
    "id": "JOBID",
    "name": "JOBNAME",
    "partition": "PARTITION",
    "user": "USER",
    "state": "STATE",
    "elapsed": "ELAPSED",
    "time_limit": "TIMELIMIT",
    "exitcode": "EXITCODE",
    "gpus": "GPUS",
    "project": "PROJECT",
}


STATISTICS_COLUMNS = {
    "id": "JOBID",
    "name": "JOBNAME",
    "user": "USER",
    "cpu": "CPU(CORES)",
    "memory": "MEM",
    "gpus": "GPUS",
    "gpu_util": "GPU-UTIL",
    "gpu_memory": "GPU-MEM",
    "age": "AGE",
    "project": "PROJECT",
}


SINFO_COLUMNS = {
    "partition": "PARTITION",
    "avail": "AVAIL",
    "timelimit": "TIMELIMIT",
    "available": "AVAILABLE",
    "quota": "QUOTA",
    "gpu_idle": "GPU-IDLE",
    "gpu_total": "GPU-TOTAL",
}


_DEPRECATIONS = set()


def deprecated(name, message):
    if name not in _DEPRECATIONS:
        _DEPRECATIONS.add(name)
        print("atlas: " + message, file=sys.stderr)


def parser():
    remote = config.remote_interface()
    p = argparse.ArgumentParser(
        prog="atlas",
        description="Slurm-style jobs and durable Atlas workspaces",
        epilog="Getting started: run atlas login first. Security guidance: docs/reference/security.md in the source repository.",
    )
    from importlib.metadata import version

    p.add_argument(
        "--version", action="version", version="atlas " + version("slurm-atlas")
    )
    p.add_argument("--json", action="store_true")
    p.add_argument("--project")
    p.add_argument("--image")
    p.add_argument("--workspace")
    sub = p.add_subparsers(dest="command")
    login = sub.add_parser(
        "login", help="Authenticate Core and monitoring, or reuse saved sessions"
    )
    login.add_argument(
        "--host",
        nargs="?",
        const="login",
        help="Connect local monitoring and this host; otherwise use the selected workspace's ready host",
    )
    login.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    login.add_argument(
        "--status",
        action="store_true",
        help="Check connections without opening a browser",
    )
    login.add_argument(
        "--no-browser",
        action="store_true",
        help="Require existing sessions (for automation)",
    )
    login.add_argument(
        "--storage",
        choices=["keyring", "plaintext"],
        help="Credential storage; plaintext requires explicit opt-in",
    )
    login.add_argument(
        "--timeout", type=int, default=300, help="Browser login timeout in seconds"
    )
    sub.add_parser(
        "logout",
        help="Remove all locally managed Grafana sessions; SDK credentials remain",
    )
    sub.choices["logout"].add_argument(
        "--host",
        nargs="?",
        const="login",
        help="Clear a login host's in-memory monitoring session",
    )
    status = sub.add_parser(
        "status", help="Check the managed login host and volume keeper"
    )
    status.add_argument("name", nargs="?")
    status.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    init = sub.add_parser("init")
    init.add_argument("name", nargs="?")
    init.add_argument("--create", action="store_true")
    build = sub.add_parser("build")
    build.add_argument("context", nargs="?")
    build.add_argument("-f", "--file")
    build.add_argument("-t", "--tag")
    build.add_argument("--template", choices=["python", "cuda"])
    for name in ["sbatch", "srun", "salloc"]:
        q = sub.add_parser(name, parents=[option_parser()], allow_abbrev=False)
        if name == "srun":
            q.add_argument(
                "--pty",
                action="store_true",
                help="Run a command in an interactive allocation through SSH",
            )
        if name == "salloc":
            q.add_argument(
                "--no-shell",
                action="store_true",
                help="Keep the allocation for SSH/VS Code without launching a submit-host shell",
            )
        if name == "sbatch":
            output = q.add_mutually_exclusive_group()
            output.add_argument(
                "--parsable", action="store_true", help="Print only the job ID"
            )
            output.add_argument(
                "--json",
                action="store_true",
                default=argparse.SUPPRESS,
                help="Print the submission receipt as JSON",
            )
        q.add_argument("workload", nargs=argparse.REMAINDER)
    job = sub.add_parser("job", help="Connect to an owned interactive allocation")
    jobs = job.add_subparsers(dest="action", required=True)
    connect = jobs.add_parser("connect")
    connect.add_argument("id", help=JOB_REFERENCE_HELP)
    connect.add_argument(
        "--ssh-config",
        action="store_true",
        help="Register an SSH/VS Code target on this machine",
    )
    for name in ["squeue", "sacct", "sstat", "sinfo"]:
        q = sub.add_parser(name, add_help=name != "squeue")
        q.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name in ("squeue", "sinfo"):
            q.add_argument(
                "-S",
                "--sort",
                metavar="FIELDS",
                help="Comma-separated Slurm codes or column names; prefix - for descending (use --sort=-FIELD)",
            )
        if name == "squeue":
            q.add_argument(
                "--full-ids",
                action="store_true",
                help="Show full job UIDs instead of unique prefixes (minimum five characters)",
            )
            q.add_argument("--help", action="help", help="Show this help message")
            q.add_argument(
                "-h", "--noheader", action="store_true", help="Omit the column header"
            )
            q.add_argument(
                "--refresh-access",
                action="store_true",
                help="Recheck cached project permission denials",
            )
        if name == "sinfo":
            from slurm_atlas.monitoring.capacity import DEFAULT_MAX_AGE

            q.description = "Tenant queue quotas and cluster-wide GPU inventory. AVAIL reports fresh valid monitoring. N/A means unknown; AVAILABLE does not guarantee admission."
            q.add_argument(
                "--type",
                help="Filter GPU model, gpu, or the legacy cpu capability view",
            )
            q.add_argument(
                "--capabilities",
                action="store_true",
                help="Show the previous SDK capability/usage view",
            )
            q.add_argument(
                "--max-age",
                type=float,
                default=DEFAULT_MAX_AGE,
                metavar="SECONDS",
                help="Maximum monitoring sample age (default: %(default)s seconds)",
            )
        else:
            q.add_argument(
                "-j",
                "--jobs",
                required=name == "sstat",
                help=JOB_REFERENCE_HELP + "; comma-separated references accepted",
            )
            if name == "squeue":
                q.description = "Active jobs from readable Core projects and unit monitoring. N/A means unknown; UNK rows account for unidentified GPU use."
                q.add_argument(
                    "-t",
                    "--states",
                    "--state",
                    dest="state",
                    help="Comma-separated Slurm short or full states",
                )
                q.add_argument(
                    "-n", "--name", help="Filter job names (comma-separated)"
                )
                q.add_argument(
                    "-u",
                    "--user",
                    help="Filter displayed or original owner names (comma-separated)",
                )
                q.add_argument(
                    "-p",
                    "--partition",
                    help="Filter queue/model partitions (comma-separated)",
                )
                q.add_argument(
                    "--project",
                    default=argparse.SUPPRESS,
                    help="Restrict to one project",
                )
            elif name == "sacct":
                q.description = "Job history for your account by default. Core records are combined with retained CLI outcomes; no monitoring login is needed."
                owners = q.add_mutually_exclusive_group()
                owners.add_argument(
                    "-a",
                    "--allusers",
                    action="store_true",
                    help="Show all owners in readable projects",
                )
                owners.add_argument(
                    "-u", "--user", help="Filter owner names (comma-separated)"
                )
                q.add_argument(
                    "-s",
                    "--state",
                    "--states",
                    dest="state",
                    help="Filter current/final states, short or full forms",
                )
                q.add_argument("--name", help="Filter job names (comma-separated)")
                q.add_argument(
                    "-r", "--partition", help="Filter partitions (comma-separated)"
                )
                q.add_argument(
                    "-n",
                    "--noheader",
                    action="store_true",
                    help="Omit the column header",
                )
                q.add_argument(
                    "--project",
                    default=argparse.SUPPRESS,
                    help="Restrict to one project",
                )
            else:
                q.description = "Measured usage for your running jobs. GPU-UTIL sums assigned-device percentages and can exceed 100%."
                q.add_argument(
                    "-n",
                    "--noheader",
                    action="store_true",
                    help="Omit the column header",
                )
                q.add_argument(
                    "--project",
                    default=argparse.SUPPRESS,
                    help="Restrict to one project",
                )
    q = sub.add_parser(
        "scontrol",
        help="Show readable job details from Core/history and unit monitoring",
    )
    q.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    q.add_argument("--project", default=argparse.SUPPRESS)
    q.add_argument("show", choices=["show"])
    q.add_argument("kind", choices=["job"])
    q.add_argument("id", help=JOB_REFERENCE_HELP)
    q = sub.add_parser("scancel")
    q.add_argument("ids", nargs="+", metavar="JOB_ID", help=JOB_REFERENCE_HELP)
    q.add_argument(
        "--project", default=argparse.SUPPRESS, help="Restrict lookup to one project"
    )
    q.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    q.add_argument(
        "-Q", "--quiet", action="store_true", help="Ignore already-finished jobs"
    )
    q.add_argument(
        "--force",
        action="store_true",
        help="Request native stop; unsaved workspace changes may be lost",
    )
    storage = sub.add_parser(
        "storage", help="Register an independent project RWX volume"
    )
    storage.add_argument("action", choices=["show", "use"])
    storage.add_argument("claim", nargs="?")
    storage.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for session_kind in ("host", "vscode"):
        q = sub.add_parser(
            session_kind,
            help="SSH login hosts"
            if session_kind == "host"
            else "Deprecated browser-editor compatibility commands",
        )
        q.set_defaults(
            name=None,
            claim=None,
            server_image=None,
            identity=None,
            session_volume=None,
            dockerfile=None,
            context=".",
            no_ssh_config=False,
            wait_timeout=180,
            with_vscode=False,
            force=False,
            cpus=1,
            mem=2 * 1024**3,
            address=None,
            ssh_port=None,
            jump=None,
            port=8080,
            print_only=False,
        )
        actions = q.add_subparsers(dest="action", required=True)
        for action in (
            "start",
            "list",
            "status",
            "connect",
            "editor",
            "stop",
            "doctor",
            "backup",
            "ssh-config",
            "release-volume",
            "upload",
            "download",
            "recover",
        ):
            h = actions.add_parser(action)
            h.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
            if action in ("upload", "download"):
                h.add_argument("source")
                h.add_argument("destination")
                h.add_argument("--host", dest="name")
                h.add_argument("-r", "--recursive", action="store_true")
                h.add_argument("--force", action="store_true")
            else:
                h.add_argument("name", nargs="?")
            if action == "start":
                h.add_argument(
                    "--claim", help="Existing independently retained RWX claim"
                )
                h.add_argument(
                    "--server-image", help="Advanced compatible SSH server image"
                )
                h.add_argument(
                    "--identity", help="Existing private key with matching .pub file"
                )
                h.add_argument(
                    "--session-volume",
                    type=quantity,
                    help="New volume size; default 100 GiB, existing volumes are not resized",
                )
                h.add_argument("--dockerfile", help="Build this environment Dockerfile")
                h.add_argument("--context", default=".")
                h.add_argument("--wait-timeout", type=float, default=180)
                h.add_argument("--cpus", type=int, default=1)
                h.add_argument("--mem", type=quantity, default=2 * 1024**3)
                h.add_argument(
                    "--with-vscode",
                    action="store_true",
                    help="Deprecated: enable a browser editor in a compatible custom image",
                )
            if action in ("start", "ssh-config"):
                h.add_argument("--no-ssh-config", action="store_true")
            if action in ("connect", "editor", "ssh-config"):
                h.add_argument("--address")
                h.add_argument("--ssh-port", type=int)
                h.add_argument("--jump")
                h.add_argument("--print-only", action="store_true")
            if action == "editor":
                h.add_argument("--port", type=int, default=8080)
            if action == "stop":
                h.add_argument("--force", action="store_true")
            if action == "recover":
                h.add_argument("--checkpoint")
                h.add_argument("--include-partial", action="store_true")
                h.add_argument("--stop-jobs", action="store_true")
                h.add_argument("--image-revision")
                h.add_argument("--session-volume", type=quantity)
    b = sub.add_parser("backup", help="Workspace backups, checkpoints and sync history")
    backups = b.add_subparsers(dest="action", required=True)
    for action in ("status", "save", "list", "configure", "cleanup"):
        bq = backups.add_parser(action)
        bq.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if action == "save":
            bq.add_argument("--no-wait", action="store_true")
            bq.add_argument("--timeout", type=float, default=600)
        if action == "list":
            bq.add_argument("--include-partial", action="store_true")
        if action == "configure":
            bq.add_argument("--save-interval", type=int)
            bq.add_argument("--versions", type=int)
            bq.add_argument("--interval", type=int)
            bq.add_argument("--log-days", type=int)
            bq.add_argument(
                "--auto-save",
                action=argparse.BooleanOptionalAction,
                default=None,
                help="Enable/disable automatic historical checkpoint retention",
            )
        if action == "cleanup":
            bq.add_argument("--keep", type=int)
    d = sub.add_parser(
        "doctor", help="Read-only preflight diagnostics, usable before init"
    )
    d.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    q = sub.add_parser("image")
    q.add_argument("action_or_name", nargs="?", default="list")
    q.add_argument("name", nargs="?")
    q.add_argument("--revision")
    q = sub.add_parser("workspace")
    q.add_argument("action_or_name", nargs="?", default="list")
    q.add_argument("name", nargs="?")
    q.add_argument("destination", nargs="?")
    q.add_argument("--to-image")
    q = sub.add_parser("file")
    fs = q.add_subparsers(dest="file_command", required=True)
    f = fs.add_parser("cd", help="Change the virtual workspace directory")
    f.add_argument("path", nargs="?", default="/")
    fs.add_parser("pwd", help="Print the virtual workspace directory")
    for name in ["ls", "tree", "stat", "cat", "tail", "mkdir", "rm"]:
        f = fs.add_parser(name)
        if name in ("ls", "tree"):
            f.add_argument("path", nargs="?", default=".")
        else:
            f.add_argument("path")
        if name == "ls":
            f.add_argument(
                "-l", "--long", action="store_true", help="Detailed file listing"
            )
        f.add_argument("-r", "--recursive", action="store_true")
        f.add_argument("-f", "--follow", action="store_true")
        f.add_argument("--job", help=JOB_REFERENCE_HELP)
        f.add_argument("-n", "--lines", type=int, default=10)
    f = fs.add_parser("find", help="Find workspace paths by name and type")
    f.add_argument("path", nargs="?", default=".")
    f.add_argument("--name", "-name", default="*")
    f.add_argument("--type", "-type", choices=["f", "d", "l"])
    f = fs.add_parser("du", help="Logical regular-file bytes from workspace metadata")
    f.add_argument("path", nargs="?", default=".")
    f.add_argument("-s", "--summarize", action="store_true")
    for name in ["upload", "download", "cp", "mv"]:
        f = fs.add_parser(name)
        f.add_argument("source")
        f.add_argument("destination")
        f.add_argument("-r", "--recursive", action="store_true")
        f.add_argument("--force", action="store_true")
    f = fs.add_parser("conflicts")
    f.add_argument(
        "action", nargs="?", default="list", choices=["list", "show", "resolve"]
    )
    f.add_argument("path", nargs="?")
    f.add_argument("--variant")
    f.add_argument("--delete", action="store_true")
    f.add_argument("--keep-both", action="store_true")
    f.add_argument("--upload")
    f = fs.add_parser("snapshots")
    f.add_argument("action", choices=["list", "restore", "cleanup", "configure"])
    f.add_argument("id", nargs="?")
    f.add_argument("--in-place", action="store_true")
    f.add_argument("--name")
    f.add_argument("--keep", type=int, default=0)
    f.add_argument("--versions", type=int)
    f.add_argument("--interval", type=int)
    f.add_argument("--save-interval", type=int)
    f.add_argument("--final-retry", type=int)
    f.add_argument("--disable", action="store_true")
    f.add_argument("--enable", action="store_true")
    for name in ("init", "build", "image", "workspace", "logout", "file"):
        sub.choices[name].add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Machine-readable result",
        )
    for file_parser in fs.choices.values():
        file_parser.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Machine-readable result",
        )
    if remote:
        from slurm_atlas.cli.commands import REMOTE

        allowed = REMOTE
        for name in set(sub.choices) - allowed:
            del sub.choices[name]
        sub._choices_actions[:] = [
            action for action in sub._choices_actions if action.dest in allowed
        ]
        p.description = "Slurm commands for this Atlas login host"
    from slurm_atlas.cli.commands import help_groups

    p.epilog = (p.epilog or "") + "\n\n" + help_groups(remote)
    p.formatter_class = argparse.RawDescriptionHelpFormatter
    p.atlas_commands = tuple(sub.choices)
    p.atlas_file_commands = () if remote else tuple(fs.choices)
    return p


def request(args, script=None):
    data = parse_request(
        script, name=Path(args.workload[0]).name if args.workload else args.command
    ).to_dict()
    for field in dataclasses.fields(Request):
        if hasattr(args, field.name):
            data[field.name] = getattr(args, field.name)
    gpu = []
    for option in ["gres", "gpus"]:
        if hasattr(args, option):
            gpu.extend(["--" + option, getattr(args, option)])
    if gpu:
        parsed = parse_request(None, gpu)
        data.update(gpus=parsed.gpus, gpu_type=parsed.gpu_type)
    r = Request(**data)
    if r.nodes != 1 or r.tasks != 1 or r.cpus < 1 or r.memory < 1 or r.gpus < 0:
        raise AtlasError("Invalid resources; only one node/task supported")
    return r


def display(value, json_mode=False, columns=None, no_header=False):
    if json_mode:
        print(json.dumps(value, indent=2, default=str))
        return
    if isinstance(value, dict):
        from slurm_atlas.cli.output import details

        details(value)
        return
    rows = list(value)
    if not rows and columns is None:
        print("No records.")
        return
    keys = (
        list(columns)
        if columns
        else list(dict.fromkeys(k for row in rows for k in row))
    )
    labels = columns or {key: key.upper() for key in keys}
    widths = {
        key: min(
            60, max([len(labels[key]), *(len(str(row.get(key, ""))) for row in rows)])
        )
        for key in keys
    }
    if not no_header:
        print("  ".join(labels[key].ljust(widths[key]) for key in keys))
    for row in rows:
        print("  ".join(str(row.get(key, "")).ljust(widths[key]) for key in keys))


def file_handler(args, core, choices):
    return file_operation(Service(core, choices), args)


# Internal command extension point; parser registration supplies syntax/help.
COMMAND_HANDLERS = {
    "file": file_handler,
    "image": image_handler,
    "workspace": workspace_handler,
    "sinfo": resource_info,
    "squeue": inspect_jobs,
    "sacct": inspect_jobs,
    "sstat": inspect_jobs,
    "scancel": job_action,
    "scontrol": job_action,
}


def dispatch(a, core):
    from slurm_atlas.backend.context import scoped

    core = scoped(core)
    from slurm_atlas.cli.commands import REMOTE, WITHOUT_PROJECT

    if config.remote_interface() and a.command not in REMOTE:
        raise AtlasError(
            "This login host provides Slurm commands; use the local CLI for setup and file utilities"
        )
    from slurm_atlas.cli.sorting import selected_order, sort_rows

    order = selected_order(a)
    if a.command == "init":
        from slurm_atlas.cli.projects import initialize

        return initialize(a, core)
    if a.command == "doctor":
        from slurm_atlas.hosts.diagnostics import doctor

        return doctor(core)
    try:
        choices = config.read()
    except AtlasError:
        if a.command not in WITHOUT_PROJECT:
            raise
        choices = {}
    if a.image and a.image != choices.get("image"):
        choices.pop("revision", None)
        if not a.workspace:
            choices["workspace"] = choices.get("workspace_choices", {}).get(
                a.image, "main"
            )
    if a.project and a.project != choices.get("project"):
        choices.update(image=None, workspace="main", workspace_choices={})
        choices.pop("revision", None)
    choices["_workspace_override"] = bool(a.workspace)
    for key in ["project", "image", "workspace"]:
        if getattr(a, key, None):
            choices[key] = getattr(a, key)
    from slurm_atlas.jobs.ids import expand_last

    latest_ssh = a.command == "job" and a.id in ("@last", "@lastint") and a.ssh_config
    if not latest_ssh:
        a = expand_last(a, core, choices)
    if a.command == "file":
        deprecated(
            "file",
            "file commands are deprecated; use host connect for a native terminal, host upload/download for transfers, and backup for checkpoints",
        )
    if a.command == "vscode" or (a.command == "host" and a.action == "editor"):
        deprecated(
            "browser",
            "browser-editor commands are deprecated; use the managed SSH target with your preferred client",
        )
    if a.command == "backup":
        from slurm_atlas.storage.backups import command as backup_command

        return backup_command(a, core, choices)
    if a.command == "status":
        from slurm_atlas.hosts.status import overview

        return overview(a, core, choices)
    if a.command == "storage":
        from slurm_atlas.storage.commands import storage_command

        return storage_command(a, core, choices)
    if a.command in ("host", "vscode"):
        from slurm_atlas.hosts.sessions import host_command

        result = host_command(a, core, choices)
        if (
            a.action == "start"
            and isinstance(result, dict)
            and result.get("state") == "READY"
        ):
            from slurm_atlas.monitoring.host_login import after_start

            result["monitoring"] = after_start(core, choices, a.name or "login")
        return result
    if a.command in COMMAND_HANDLERS:
        result = COMMAND_HANDLERS[a.command](a, core, choices)
        if order:
            collection = "jobs" if a.command == "squeue" else "partitions"
            result[collection] = sort_rows(result[collection], order)
        return result
    service = Service(core, choices)
    if a.command == "job":
        from slurm_atlas.jobs.interactive import attach, connect

        if a.ssh_config:
            if latest_ssh:
                from slurm_atlas.ssh.latest import register

                target = (
                    register(service, a.id) if a.id == "@lastint" else register(service)
                )
            else:
                target = connect(service, a.id, install=True)
            if a.json:
                return {
                    "ssh_alias": target["alias"],
                    "ssh_config": target["config"],
                    "workspace": target.get("workspace"),
                }
            print("SSH target configured: " + target["alias"])
            print("SSH: ssh " + target["alias"])
            print("Use this SSH target in your preferred SSH-compatible editor.")
            return None
        return attach(service, a.id, [])
    if a.command in ("salloc", "srun"):
        import os

        if a.command == "salloc" or a.pty or os.environ.get("ATLAS_ALLOCATION_ID"):
            from slurm_atlas.jobs.interactive import run_allocation

            if a.command == "srun" and not a.workload:
                raise AtlasError("srun requires a command")
            return run_allocation(a, service, request(a))
    if a.command == "build":
        name = a.tag or choices.get("image")
        if not name:
            raise AtlasError("First build requires -t NAME")
        defaults = choices.get("builds", {}).get(name, {})
        context = a.context or defaults.get("context", ".")
        dockerfile = a.file or defaults.get("dockerfile", "Dockerfile")
        template = (
            a.template
            if a.template is not None
            else (None if a.file else defaults.get("template"))
        )
        revision, image = service.build(context, dockerfile, name, template)
        if choices["project"] == config.read()["project"]:
            config.select_image(name)
            saved = config.read()
            saved.setdefault("builds", {})[name] = {
                "context": str(Path(context).resolve()),
                "dockerfile": str(Path(dockerfile).resolve()),
                "template": template,
            }
            config.write(saved)
        return {"image": name, "revision": revision, "reference": image}
    if a.command in ("sbatch", "srun"):
        if not a.workload:
            raise AtlasError("Specify a script/command")
        script = Path(a.workload[0]).read_text() if a.command == "sbatch" else None
        key = service.submit(
            request(a, script),
            script=script,
            argv=a.workload if script is None else None,
            script_args=a.workload[1:] if script else (),
        )
        if a.command == "srun":
            print(f"srun: job {key} submitted", file=sys.stderr)
            return follow(service, key)
        if a.parsable:
            print(key)
            return None
        return {"job_id": key, "state": "SUBMITTED"}
    raise AtlasError("Unknown command")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        from slurm_atlas.cli.input import command_reader, continuation_text
        from slurm_atlas.cli.completion import shell_arguments

        read_command = command_reader()
        while True:
            try:
                try:
                    c = config.read()
                    selection = "/".join(
                        c.get(key) or "-" for key in ("project", "image", "workspace")
                    )
                    prompt = "atlas " + selection + "> "
                except AtlasError:
                    prompt = "atlas> "
                line = read_command(prompt)
                while continuation_text(line)[1]:
                    # Non-terminal input arrives one physical line at a time.
                    line += "\n" + read_command("...> ")
                line, _ = continuation_text(line)
                if line.strip() in ("exit", "quit"):
                    return 0
                if line.strip():
                    main(shell_arguments(line))
            except EOFError:
                return 0
            except KeyboardInterrupt:
                print()
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
    try:
        args = parser().parse_args(argv)
        from slurm_atlas.cli.sorting import selected_order

        selected_order(
            args
        )  # Reject invalid table sorting before Core setup/network calls.
        # Also cover a global --json, which argparse's subcommand group cannot see.
        if args.command == "sbatch" and args.json and args.parsable:
            raise AtlasError("Choose either --json or --parsable")
        from slurm_atlas.backend.core import Core

        if args.command == "logout":
            from slurm_atlas.monitoring.auth import logout_command

            if args.host:
                from slurm_atlas.monitoring.host_login import logout

                result = logout(args, Core())
            else:
                result = logout_command()
        elif args.command == "login":
            from slurm_atlas.monitoring.auth import login_command

            from digitalhub.utils.exceptions import ClientError

            try:
                core = Core()
            except ClientError:
                raise AtlasError(
                    "Configure the Core SDK endpoint/profile first; see docs/guides/authentication.md"
                ) from None
            from slurm_atlas.cli.auth_display import LoginDisplay

            login_display = LoginDisplay(status=args.status, json_mode=args.json)
            result = login_command(args, core, progress=login_display.progress)
        elif args.command == "doctor":
            from slurm_atlas.hosts.diagnostics import doctor

            try:
                core = Core()
            except Exception:
                core = None
            result = doctor(core)
        else:
            result = dispatch(args, Core())
        if isinstance(result, int):
            return result
        if result is not None:
            if args.command == "status" and not args.json:
                from slurm_atlas.cli.output import text

                print("Project:   " + text(result["project"]))
                print("Workspace: " + text(result["workspace"]) + "\n")
                display(
                    result["components"],
                    columns={
                        "component": "COMPONENT",
                        "status": "STATUS",
                        "details": "DETAILS",
                    },
                )
            elif args.command == "sbatch" and not args.json:
                print("Submitted batch job " + result["job_id"])
            elif args.command == "login" and not args.json:
                login_display.render(result)
            elif args.command == "sinfo" and not args.json and "partitions" in result:
                rows = [
                    {
                        key: row.get(key) if row.get(key) is not None else "N/A"
                        for key in SINFO_COLUMNS
                    }
                    for row in result["partitions"]
                ]
                display(rows, columns=SINFO_COLUMNS)
                for warning in result["warnings"]:
                    print("atlas: " + warning, file=sys.stderr)
            elif args.command == "file" and not args.json:
                from slurm_atlas.cli.output import file_result

                file_result(args, result, display)
            elif args.command == "scancel":
                if args.json:
                    display(result, json_mode=True)
                else:
                    for job in result["jobs"]:
                        if not job["ok"]:
                            # Quote user-supplied IDs to keep terminal controls inert.
                            label = json.dumps(job["requested_id"], ensure_ascii=True)
                            print(
                                f"atlas: scancel {label}: {job['error']}",
                                file=sys.stderr,
                            )
                return 0 if all(job["ok"] for job in result["jobs"]) else 1
            elif args.command == "scontrol" and not args.json:
                from slurm_atlas.jobs.details import render_job

                render_job(result)
                for warning in result["warnings"]:
                    print("atlas: " + warning, file=sys.stderr)
            elif args.command in ("squeue", "sacct", "sstat"):
                columns = {
                    "squeue": QUEUE_COLUMNS,
                    "sacct": ACCOUNTING_COLUMNS,
                    "sstat": STATISTICS_COLUMNS,
                }[args.command]
                if args.json:
                    display(result, json_mode=True)
                else:
                    rows = [
                        {
                            key: row.get(key) if row.get(key) is not None else "N/A"
                            for key in columns
                        }
                        for row in result["jobs"]
                    ]
                    if args.command == "squeue" and not args.full_ids:
                        from slurm_atlas.jobs.ids import display_ids

                        short = display_ids(result["jobs"])
                        rows = [
                            {**row, "id": short.get(row["id"], row["id"])}
                            for row in rows
                        ]
                    display(rows, columns=columns, no_header=args.noheader)
                    for warning in result["warnings"]:
                        print("atlas: " + warning, file=sys.stderr)
            else:
                display(result, args.json)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)
    except (AtlasError, OSError, ValueError, KeyError) as exc:
        print("atlas: " + str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        from digitalhub.utils.exceptions import UnauthorizedError

        if isinstance(exc, UnauthorizedError):
            print(
                "atlas: Authentication required. Run atlas login first.",
                file=sys.stderr,
            )
            return 2
        print(
            "atlas: Backend operation failed ("
            + type(exc).__name__
            + "); check connectivity and SDK profile.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
