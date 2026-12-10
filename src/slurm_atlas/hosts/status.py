"""Read-only lifecycle states for the selected managed host and volume keeper."""

from types import SimpleNamespace

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.hosts.sessions import lookup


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
    # Report the native lifecycle directly. Connectivity and mount probes can
    # fail independently of a running service and belong in diagnostics.
    health = state.capitalize() if state else "Unknown"
    details = "Atlas host service" if state else "Atlas host state unavailable"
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
        health, details = "Unknown", "Atlas volume keeper state unavailable"
    else:
        health, details = keeper_state.capitalize(), "Atlas volume keeper service"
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


def overview(args, core, choices):
    """Project/authentication overview; a login host remains optional."""
    import time
    from slurm_atlas.backend.core import authenticated_username
    from slurm_atlas.jobs.service import Service
    from slurm_atlas.cli.app import parser
    from slurm_atlas.monitoring.auth import login_command

    service = Service(core, choices)
    state = service.catalogue.read()
    rows = [
        {
            "component": "Core authentication",
            "status": "Connected",
            "details": authenticated_username(core),
        }
    ]
    try:
        result = status_info(args, core, choices)
        rows.extend(result["components"])
    except AtlasError:
        result = {
            "project": choices["project"],
            "workspace": "/".join(
                (choices.get("image") or "-", choices.get("workspace") or "main")
            ),
        }
        rows.append(
            {
                "component": "Login host",
                "status": "Not verified" if state.get("hosts") else "Not configured",
                "details": "Optional; inspect atlas host status or run atlas host start",
            }
        )
    try:
        login = login_command(
            parser().parse_args(
                ["--project", choices["project"], "login", "--status", "--no-browser"]
            ),
            core,
        )
        rows.append(
            {
                "component": "Monitoring",
                "status": login.get("monitoring", "Unknown"),
                "details": (
                    "Grafana session available"
                    if login.get("monitoring") == "authenticated"
                    else "Use atlas login to complete missing sessions"
                ),
            }
        )
    except Exception as exc:
        rows.append(
            {
                "component": "Monitoring",
                "status": "Unavailable",
                "details": type(exc).__name__ + "; run atlas login",
            }
        )
    saved = next(
        (
            w
            for w in state["workspaces"].values()
            if w["image"] == choices.get("image")
            and w["name"] == choices.get("workspace", "main")
        ),
        {},
    )
    point = saved.get("complete_checkpoint")
    if point:
        age = max(0, int(time.time() - point["time"]))
        details = (
            "Latest complete checkpoint " + point["id"] + "; age " + str(age) + "s"
        )
    else:
        details = "No complete checkpoint recorded; older backups: atlas backup list --include-partial"
    rows.append(
        {
            "component": "Workspace backup",
            "status": "Complete" if point else "Not recorded",
            "details": details,
        }
    )
    return {**result, "components": rows}
