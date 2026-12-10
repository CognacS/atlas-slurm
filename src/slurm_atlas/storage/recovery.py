"""Explicit checkpoint selection and fenced replacement-volume recovery."""

import copy
import sys

from slurm_atlas.storage.checkpoints import retained
from slurm_atlas.backend.core import authenticated_username
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.service import TERMINAL
from slurm_atlas.storage.catalogue import identity


def choose(saved, requested, include_partial=False):
    points = retained(saved, include_partial)
    if not points:
        raise AtlasError("No retained recovery checkpoints are available")
    if requested:
        found = [point for point in points if point["id"] == requested]
        if len(found) != 1:
            raise AtlasError("Choose a retained checkpoint ID from atlas backup list")
        return found[0]
    if not sys.stdin.isatty():
        raise AtlasError(
            "Recovery requires explicit --checkpoint ID in noninteractive use"
        )
    from datetime import datetime, timezone

    for number, point in enumerate(points, 1):
        stamp = datetime.fromtimestamp(point["time"], timezone.utc).isoformat()
        label = (
            "complete"
            if point["complete"]
            else "PARTIAL: " + str(len(point.get("omissions", []))) + " known omissions"
        )
        print(f"{number}. {point['id']}  {stamp}  {label}")
    selection = input("Checkpoint number or full ID (required): ").strip()
    if selection.isdigit() and 1 <= int(selection) <= len(points):
        return points[int(selection) - 1]
    if not selection:
        raise AtlasError("No checkpoint selected")
    return choose(saved, selection, include_partial)


def _native_stopped(core, project, native):
    if not native:
        return False
    try:
        return (
            core.get(f"/api/v1/-/{project}/runs/{native}")
            .get("status", {})
            .get("state")
            in TERMINAL
        )
    except Exception as exc:
        raise AtlasError(
            "Cannot verify old resource termination; recovery remains blocked"
        ) from exc


def command(args, core, choices):
    from slurm_atlas.hosts.sessions import lookup
    from slurm_atlas.storage.shared import active_operations

    service, old_key, host = lookup(args, core, choices)
    workspace = host["workspace"]
    snapshot = service.catalogue.read()
    saved = snapshot["workspaces"][workspace]
    pending = saved.get("recovery", {})
    if pending.get("state") == "RESTORING":
        point = pending["checkpoint"]
        if args.checkpoint and args.checkpoint != point["id"]:
            raise AtlasError(
                "Another checkpoint recovery is in progress; finish it before choosing another"
            )
        pending = retarget(
            args, core, choices, service, workspace, host, pending, snapshot
        )
        return resume(args, core, choices, service, workspace, host, pending)
    point = choose(saved, args.checkpoint, args.include_partial)
    owner = authenticated_username(core)
    old_storage = saved.get("storage", {})
    # A running/unknown owner is not evidence that its volume is permanently lost.
    if old_storage.get("owner_run") and not _native_stopped(
        core, choices["project"], old_storage["owner_run"]
    ):
        raise AtlasError(
            "The old volume owner is still running; temporary unavailability must not trigger replacement. Reconnect or inspect its storage first"
        )
    affected = [
        (key, job)
        for key, job in snapshot["jobs"].items()
        if job.get("workspace") == workspace and job.get("state") not in TERMINAL
    ]
    for key, job in affected:
        if job.get("owner") != owner:
            raise AtlasError(
                "Another user's job still references this workspace; ask its owner to stop it"
            )
        if not _native_stopped(core, choices["project"], job.get("native_id")):
            if not args.stop_jobs:
                raise AtlasError(
                    "Job "
                    + key
                    + " still uses the old workspace; stop it or pass --stop-jobs"
                )
            service.cancel(key, force=True)
            if not _native_stopped(core, choices["project"], job.get("native_id")):
                raise AtlasError(
                    "Cancellation requested; retry recovery after the job is confirmed stopped"
                )
    if not host.get("native_deleted") and not _native_stopped(
        core, choices["project"], host.get("native_id")
    ):
        raise AtlasError(
            "The old host is not confirmed stopped; stop it before recovery"
        )
    if active_operations(snapshot, workspace):
        raise AtlasError(
            "A file transfer is active or uncertain; reconcile it before recovery"
        )
    image = args.image or point.get("image") or saved["image"]
    revision = args.image_revision or (
        snapshot["images"].get(image, {}).get("current")
        if args.image
        else point.get("revision")
    )
    entry = snapshot["images"].get(image, {}).get("revisions", {}).get(revision)
    if (
        not entry
        or entry.get("retiring")
        or snapshot["images"].get(image, {}).get("deleting")
        or (
            not args.image_revision
            and not args.image
            and entry.get("image") != point.get("image_ref")
        )
    ):
        raise AtlasError(
            "The original checkpoint image is unavailable; explicitly select --image/--image-revision. No replacement was created"
        )
    if any(
        key != workspace and other["image"] == image and other["name"] == saved["name"]
        for key, other in snapshot["workspaces"].items()
    ):
        raise AtlasError("The selected image already has a workspace with this name")
    server_choices = {}
    if not args.image and not args.image_revision and point.get("host_ref"):
        server_image = point.get("host_image")
        server_revision = next(
            (
                key
                for key, value in snapshot["images"]
                .get(server_image, {})
                .get("revisions", {})
                .items()
                if value.get("image") == point["host_ref"]
            ),
            None,
        )
        if not server_revision:
            raise AtlasError(
                "The checkpoint's host environment is unavailable; explicitly select an alternative image"
            )
        server_choices = {
            "_recovery_server_image": server_image,
            "_recovery_server_revision": server_revision,
        }
    if not host.get("native_deleted"):
        raw = core.get(f"/api/v1/-/{choices['project']}/runs/{host['native_id']}")
        if raw.get("status", {}).get("state") == "ERROR":
            # A failed Deployment may restart. Remove the owned service using
            # the ordinary host lifecycle before admitting replacement storage.
            from slurm_atlas.hosts.sessions import host_command
            from slurm_atlas.cli.app import parser

            host_command(
                parser().parse_args(["host", "stop", host["name"]]), core, choices
            )
    from slurm_atlas.hosts.environment import DEFAULT_SIZE

    operation = identity()

    def fence(state):
        current = state["workspaces"][workspace]
        if active_operations(state, workspace):
            raise AtlasError("A file transfer appeared; retry recovery")
        if current.get("recovery", {}).get("state") == "RESTORING":
            raise AtlasError("Another recovery already started; resume that operation")
        if any(
            current.get("storage", {}).get(field) != old_storage.get(field)
            for field in ("claim", "owner_run")
        ):
            raise AtlasError("Workspace storage changed; inspect it before recovery")
        if point["id"] not in {
            p["id"] for p in retained(current, args.include_partial)
        }:
            raise AtlasError("Checkpoint is no longer retained; choose again")
        if any(
            job.get("workspace") == workspace
            and job.get("state") not in TERMINAL
            and key not in {key for key, _ in affected}
            for key, job in state["jobs"].items()
        ):
            raise AtlasError("A new job appeared; retry recovery")
        for key, _ in affected:
            job = state["jobs"].get(key)
            if job and job.get("state") not in TERMINAL:
                # Native termination was confirmed above. Keep the accounting
                # record instead of discarding it when retiring its writer.
                job.update(state="STOPPED", fenced=True, recovery=operation)
            state["writers"].pop(key, None)
        for key, writer in list(state["writers"].items()):
            if writer.get("workspace") == workspace:
                state["writers"].pop(key)
        current["recovery"] = {
            "id": operation,
            "state": "RESTORING",
            "checkpoint": copy.deepcopy(point),
            "previous_storage": copy.deepcopy(old_storage),
            "previous_image": current["image"],
            "previous_head": current["head"],
            "target_image": image,
            "target_revision": revision,
            "target_image_ref": entry["image"],
            "server_choices": server_choices,
            "volume_size": args.session_volume or DEFAULT_SIZE,
        }
        current["image"] = image
        current["head"] = point["head"]
        current["storage"]["verified"] = False
        state["hosts"][old_key].update(state="STOPPED")

    service.catalogue.change(fence)
    pending = service.catalogue.read()["workspaces"][workspace]["recovery"]
    return resume(args, core, choices, service, workspace, host, pending)


def retarget(args, core, choices, service, workspace, host, pending, snapshot):
    """An explicit alternative may repair a failed pull after its host stops."""
    image = args.image or pending["target_image"]
    revision = args.image_revision or (
        snapshot["images"].get(image, {}).get("current")
        if args.image
        else pending["target_revision"]
    )
    if (image, revision) == (pending["target_image"], pending["target_revision"]):
        return pending
    entry = snapshot["images"].get(image, {}).get("revisions", {}).get(revision)
    if not entry or entry.get("retiring") or snapshot["images"][image].get("deleting"):
        raise AtlasError("The explicitly selected recovery image is unavailable")
    if not host.get("native_deleted"):
        if not host.get("native_id"):
            raise AtlasError(
                "Unacknowledged host creation must be reconciled before changing recovery images"
            )
        raw = core.get(f"/api/v1/-/{choices['project']}/runs/{host['native_id']}")
        if raw.get("status", {}).get("state") not in ("STOPPED", "COMPLETED"):
            raise AtlasError("Stop the current recovery host before changing its image")

    def update(state):
        from slurm_atlas.storage.shared import active_operations

        saved = state["workspaces"][workspace]
        current = saved.get("recovery", {})
        if current.get("id") != pending["id"] or current.get("state") != "RESTORING":
            raise AtlasError("Recovery changed; inspect its current status")
        if active_operations(state, workspace) or any(
            job.get("workspace") == workspace and job.get("state") not in TERMINAL
            for job in state["jobs"].values()
        ):
            raise AtlasError(
                "Jobs or file operations still use this recovery workspace"
            )
        if any(
            key != workspace
            and other["image"] == image
            and other["name"] == saved["name"]
            for key, other in state["workspaces"].items()
        ):
            raise AtlasError(
                "The selected image already has a workspace with this name"
            )
        selected = state["images"].get(image, {}).get("revisions", {}).get(revision)
        if (
            not selected
            or selected.get("image") != entry["image"]
            or selected.get("retiring")
        ):
            raise AtlasError("The selected recovery image changed or is being removed")
        current.update(
            target_image=image,
            target_revision=revision,
            target_image_ref=entry["image"],
            server_choices={},
        )
        saved["image"] = image
        for record in state.get("hosts", {}).values():
            if (
                record.get("native_id") == host.get("native_id")
                and record.get("workspace") == workspace
            ):
                record["state"] = "STOPPED"
        return copy.deepcopy(current)

    return service.catalogue.change(update)


def resume(args, core, choices, service, workspace, host, pending):
    from slurm_atlas.hosts.sessions import simple_start
    from slurm_atlas.hosts.environment import DEFAULT_SIZE
    from slurm_atlas.cli.app import parser

    if (
        host.get("recovery_id") == pending["id"]
        and host.get("state") == "STOPPED"
        and not host.get("native_id")
        and not host.get("native_deleted")
    ):
        raise AtlasError(
            "Unacknowledged recovery host creation must be reconciled before resubmission"
        )
    point = pending["checkpoint"]
    saved = service.catalogue.read()["workspaces"][workspace]
    storage = saved.get("storage", {})
    previous = pending.get("previous_storage", {})
    new_claim = storage.get("claim") and storage.get("claim") != previous.get("claim")
    start_args = parser().parse_args(["host", "start", host["name"]])
    owner_stopped = bool(
        new_claim
        and storage.get("owner_run")
        and _native_stopped(core, choices["project"], storage["owner_run"])
    )
    if not new_claim or owner_stopped:
        # Stored sizes are bytes. Bare CLI quantities mean MiB, so re-parsing a
        # byte count as a command argument would inflate the request by 2**20.
        start_args.session_volume = pending.get("volume_size", DEFAULT_SIZE)
    next_choices = {
        **choices,
        "image": pending["target_image"],
        "revision": pending["target_revision"],
        "workspace": service.catalogue.read()["workspaces"][workspace]["name"],
        "_workspace_override": True,
        **pending.get("server_choices", {}),
    }
    result = simple_start(start_args, core, next_choices)

    def complete(state):
        saved = state["workspaces"][workspace]
        current = saved.get("recovery", {})
        active = state.get("hosts", {}).get(saved.get("active_host"), {})
        if (
            current.get("id") != pending["id"]
            or active.get("state") != "READY"
            or active.get("recovery_id") != pending["id"]
            or active.get("recovered_checkpoint") != point["id"]
        ):
            raise AtlasError(
                "The selected recovery is not confirmed ready; inspect atlas host status"
            )
        current["state"] = "COMPLETED"

    # An interrupted or unacknowledged start leaves RESTORING and all its pins
    # intact. Only the exact restored checkpoint's READY host can complete it.
    service.catalogue.change(complete)
    return {**result, "recovered_checkpoint": point["id"], "workloads_restarted": False}
