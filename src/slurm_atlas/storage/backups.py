"""User-facing checkpoint operations over the existing artifact catalogue."""

import copy
import sys
import time

from slurm_atlas.storage.checkpoints import retained
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.service import Service
from slurm_atlas.storage.catalogue import identity


def selected(service):
    workspace = service.selected_workspace()
    return workspace, service.catalogue.read()["workspaces"][workspace]


def request_save(service, workspace, *, wait=True, timeout=600):
    if timeout <= 0:
        raise AtlasError("Backup timeout must be positive")
    token = identity()
    owner = authenticated_username(service.core)

    def request(state):
        saved = state["workspaces"][workspace]
        key = saved.get("active_host")
        host = state.get("hosts", {}).get(key, {})
        if (
            host.get("owner") != owner
            or host.get("state") != "READY"
            or host.get("cancel")
        ):
            raise AtlasError("A ready owned host is required; run atlas host start")
        if wait and host.get("backup_protocol", 1) < 2:
            raise AtlasError(
                "This host predates verified backup requests; explicitly replace it to enable them, or use backup save --no-wait"
            )
        host["backup_request"] = token

    service.catalogue.change(request)
    if not wait:
        return {"status": "Backup requested", "request": token, "completed": False}
    print("Saving workspace backup...", file=sys.stderr)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = service.catalogue.read()
        saved = state["workspaces"][workspace]
        backup = saved.get("backup", {})
        if backup.get("complete_request") == token:
            return {
                "status": "Backup complete",
                "checkpoint": saved.get("complete_checkpoint", {}).get("id"),
                "completed": True,
            }
        if backup.get("attempt_request") == token and backup.get("state") in (
            "PARTIAL",
            "FAILED",
        ):
            raise AtlasError(
                "Backup "
                + backup["state"].lower()
                + "; previous complete checkpoints were retained. Inspect atlas backup status"
            )
        host = state.get("hosts", {}).get(saved.get("active_host"), {})
        if host.get("state") in ("STOPPED", "ERROR"):
            raise AtlasError(
                "Host stopped before this backup completed; inspect atlas backup status"
            )
        time.sleep(1)
    raise AtlasError(
        "Backup has not completed within the timeout; inspect atlas backup status. The request remains recorded"
    )


def command(args, core, choices):
    service = Service(core, choices)
    workspace, saved = selected(service)
    if args.action == "status":
        backup = copy.deepcopy(saved.get("backup", {}))
        latest = saved.get("complete_checkpoint")
        return {
            "workspace": saved["name"],
            "state": backup.get("state", "Not saved"),
            "last_complete": backup.get("last_complete"),
            "complete_age_seconds": max(0, time.time() - latest["time"])
            if latest
            else None,
            "checkpoint": latest["id"] if latest else None,
            "last_duration_seconds": backup.get("last_duration"),
            "changing_files": backup.get("changing_files", 0),
            "error": backup.get("error_type"),
            "log_error": backup.get("log_error"),
            "policy": saved["policy"],
        }
    if args.action == "list":
        return [
            {
                "checkpoint": point["id"],
                "time": point["time"],
                "age_seconds": max(0, time.time() - point["time"]),
                "complete": point["complete"],
                "image": point.get("image"),
                "revision": point.get("revision"),
                "omissions": point.get("omissions", []),
            }
            for point in retained(saved, args.include_partial)
        ]
    if args.action == "save":
        return request_save(
            service, workspace, wait=not args.no_wait, timeout=args.timeout
        )
    if args.action == "configure":
        fields = {
            "save_interval": args.save_interval,
            "versions": args.versions,
            "archive_interval": args.interval,
            "log_days": args.log_days,
        }
        updates = {key: value for key, value in fields.items() if value is not None}
        if any(value < 1 for value in updates.values()):
            raise AtlasError("Backup intervals and retention values must be positive")
        if args.auto_save is not None:
            updates["archive_enabled"] = args.auto_save
        service.catalogue.change(
            lambda state: state["workspaces"][workspace]["policy"].update(updates)
        )
        return {"policy": service.catalogue.read()["workspaces"][workspace]["policy"]}
    if args.action == "cleanup":
        from slurm_atlas.storage.live_files import recover_finished

        recover_finished(service, workspace)
        keep = args.keep if args.keep is not None else saved["policy"]["versions"]
        if keep < 1:
            raise AtlasError("Retain at least the latest complete checkpoint")

        def cleanup(state):
            current = state["workspaces"][workspace]
            history = current.get("checkpoint_history", [])
            current["checkpoint_history"] = history[-(keep - 1) :] if keep > 1 else []
            # Keep the older artifact snapshot budget consistent, while complete
            # checkpoint pins remain independent and protected by collect().
            current["history"] = (
                current.get("history", [])[-(keep - 1) :] if keep > 1 else []
            )

        service.catalogue.change(cleanup)
        return {
            "retained_complete_checkpoints": len(
                retained(service.catalogue.read()["workspaces"][workspace])
            ),
            "removed_content_objects": service.catalogue.collect(),
        }
    raise AtlasError("Unknown backup operation")
