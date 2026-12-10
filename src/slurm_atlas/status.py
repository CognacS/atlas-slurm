"""Read-only health checks for the selected managed host and volume keeper."""

import json
import shlex
import subprocess
from types import SimpleNamespace

from .errors import AtlasError
from .remote_sessions import lookup, connection_files
from .shared_workspace import prepare
from .ssh_transport import proxy_tunnel


def live_mount(core, project, key, host, workspace, choices):
    """Use the existing host only; never start a helper to answer status."""
    storage = workspace.get("storage") or {}
    if choices.get("remote_host") == key:
        import socket

        try:
            with socket.create_connection(("127.0.0.1", 2222), timeout=2):
                pass
        except OSError:
            return False, None
        try:
            prepare(storage, host["workspace"])
            return True, True
        except (AtlasError, OSError):
            return True, False
    program = (
        "import json\nfrom slurm_atlas.shared_workspace import prepare\n"
        "mounted=False\ntry:\n    prepare("
        + repr(storage)
        + ","
        + repr(host["workspace"])
        + ")\n    mounted=True\n"
        "except Exception:\n    pass\nprint(json.dumps({'mounted':mounted}))\n"
    )
    try:
        with proxy_tunnel(core, project, host["native_id"]) as port:
            ssh, alias = connection_files(
                host, key, core, project, address="127.0.0.1", port=port
            )
            result = subprocess.run(
                [
                    *ssh,
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=10",
                    alias,
                    shlex.join(["/opt/atlas-runtime/bin/python", "-I", "-"]),
                ],
                input=program,
                capture_output=True,
                text=True,
                timeout=20,
            )
        if result.returncode:
            return False, None
        return True, bool(json.loads(result.stdout)["mounted"])
    except (AtlasError, OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return False, None


def native_state(core, project, native):
    if not native:
        return None
    try:
        return (
            core.get(f"/api/v1/-/{project}/runs/{native}")
            .get("status", {})
            .get("state")
        )
    except Exception:
        return None


def status_info(args, core, choices):
    service, key, host = lookup(
        SimpleNamespace(name=args.name or choices.get("remote_host") or "login"),
        core,
        choices,
    )
    workspace = service.catalogue.read()["workspaces"][host["workspace"]]
    project = choices["project"]
    state = native_state(core, project, host.get("native_id"))
    reachable, mounted = False, None
    if state == "RUNNING" and host.get("state") == "READY":
        reachable, mounted = live_mount(core, project, key, host, workspace, choices)
    if state is None:
        health, details = "Unknown", "Native host state could not be verified"
    elif state == "RUNNING" and reachable:
        health, details = (
            "Healthy",
            "Running; SSH reachable"
            if not choices.get("remote_host")
            else "Running; executing on this host",
        )
    elif state == "RUNNING":
        health, details = "Unreachable", "Native service running; SSH not verified"
    elif state in ("CREATED", "PENDING", "READY"):
        health, details = "Starting", "Waiting for the native service"
    elif state in ("COMPLETED", "STOPPED"):
        health, details = "Stopped", "Native host service stopped"
    else:
        health, details = "Unhealthy", "Native host state: " + state
    rows = [
        {
            "component": "Login host",
            "status": health,
            "details": details,
            "native_id": host.get("native_id"),
        }
    ]
    keeper = (
        (workspace.get("storage") or {}).get("owner_run")
        or host.get("owner_run")
        or host.get("volume_pipeline")
    )
    keeper_state = native_state(core, project, keeper)
    if not keeper:
        health, details = "Not required", "Workspace uses independently managed storage"
    elif keeper_state is None:
        health, details = "Unknown", "Volume keeper state could not be verified"
    elif keeper_state != "RUNNING":
        health, details = "Unhealthy", "Volume keeper is not running: " + keeper_state
    elif mounted is True:
        health, details = "Healthy", "Keeper running; shared workspace mount verified"
    elif mounted is False:
        health, details = (
            "Unhealthy",
            "Keeper running; workspace mount verification failed",
        )
    else:
        health, details = "Unknown", "Keeper running; workspace mount not verified"
    rows.append(
        {
            "component": "Volume keeper",
            "status": health,
            "details": details,
            "native_id": keeper,
        }
    )
    return {
        "project": project,
        "workspace": workspace["image"] + "/" + workspace["name"],
        "components": rows,
    }
