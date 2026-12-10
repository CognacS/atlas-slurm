"""Image and workspace lifecycle commands, separate from argument parsing."""

import copy
import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.service import Service, TERMINAL


def image_handler(a, core, choices):
    """Inspect/select images or remove revisions after reserving them atomically."""
    service = Service(core, choices)
    state = service.catalogue.read()
    action = a.action_or_name
    if action == "list":
        return [
            {
                "name": name,
                "current": i["current"],
                "revisions": len(i["revisions"]),
            }
            for name, i in state["images"].items()
        ]
    if action == "use":
        if a.name not in state["images"]:
            raise AtlasError("No such image")
        if a.revision and a.revision not in state["images"][a.name]["revisions"]:
            raise AtlasError("Unknown image revision")
        if choices["project"] == config.read().get("project"):
            config.select_image(a.name, a.revision)
        return {
            "image": a.name,
            "revision": a.revision or state["images"][a.name]["current"],
        }
    if action in ("delete", "cleanup"):
        if action == "delete" and a.revision:
            raise AtlasError(
                "Use image cleanup NAME --revision REV for a single revision"
            )
        service.reconcile()

        def reserve(state):
            if a.name not in state["images"]:
                raise AtlasError("No such image")
            image = state["images"][a.name]
            protected = {
                j["revision"]
                for j in state["jobs"].values()
                if j["image"] == a.name and j.get("state") not in TERMINAL
            }
            from slurm_atlas.storage.checkpoints import image_pins

            pins = image_pins(state)
            protected.update(
                revision
                for revision, entry in image["revisions"].items()
                if entry.get("image") in pins
            )
            for host in state.get("hosts", {}).values():
                if host.get("state") in TERMINAL and host.get("state") != "ERROR":
                    continue
                if host.get("compute_image") == a.name and host.get("compute_revision"):
                    protected.add(host["compute_revision"])
                protected.update(
                    revision
                    for revision, entry in image["revisions"].items()
                    if host.get("image") == entry.get("image")
                )
            if action == "delete":
                if protected or any(
                    w["image"] == a.name for w in state["workspaces"].values()
                ):
                    raise AtlasError("Image has workspaces or active jobs")
                if any(
                    c["name"] == a.name and c.get("status") != "rejected"
                    for c in state.get("candidates", {}).values()
                ):
                    raise AtlasError("Image has an active build candidate")
                image["deleting"] = True
            chosen = [a.revision] if a.revision else list(image["revisions"])
            result = {}
            for revision in chosen:
                if revision not in image["revisions"]:
                    raise AtlasError("No such revision")
                if action != "delete" and (
                    revision == image["current"] or revision in protected
                ):
                    if a.revision:
                        raise AtlasError("Current/active revision is protected")
                    continue
                image["revisions"][revision]["retiring"] = True
                result[revision] = copy.deepcopy(image["revisions"][revision])
            return result

        records = service.catalogue.change(reserve)
        receipts = {}
        for revision, record in records.items():
            receipts[revision] = core.remove_image(choices["project"], record)
            service.catalogue.change(
                lambda state: state["images"][a.name]["revisions"].pop(revision, None)
            )
        if action == "delete":
            service.catalogue.change(lambda state: state["images"].pop(a.name, None))
            if (
                choices["project"] == config.read().get("project")
                and config.read().get("image") == a.name
            ):
                saved = config.read()
                saved.pop("image", None)
                saved.pop("revision", None)
                config.write(saved)
        return {
            "removed_revisions": list(records),
            "registry_cleanup": receipts,
            "physical_layer_reclamation": "not verified; Core0.16 cleanup is best-effort",
        }
    if action == "candidates":
        return state.get("candidates", {})
    return state["images"].get(a.name if action in ("info", "show") else action, {})


def workspace_handler(a, core, choices):
    """Select or manage named workspaces while preserving project-local choices."""
    service = Service(core, choices)
    if not choices.get("image"):
        raise AtlasError("Select/build an image first")
    local = config.read()
    update_local = choices["project"] == local.get("project") and choices[
        "image"
    ] == local.get("image")
    action = a.action_or_name
    if action == "list":
        return [
            {"id": key, **{k: w[k] for k in ["name", "image", "head"]}}
            for key, w in service.catalogue.read()["workspaces"].items()
        ]
    if action == "create":
        if not a.name:
            raise AtlasError("Specify workspace name")
        existing = service.catalogue.read()["workspaces"]
        if any(
            w["name"] == a.name and w["image"] == choices.get("image")
            for w in existing.values()
        ):
            raise AtlasError("Workspace exists")
        key = service.catalogue.workspace(a.name, choices.get("image"), True)
        if update_local:
            config.select_workspace(a.name)
        return {"id": key}
    if action == "use":
        service.catalogue.workspace(a.name, choices["image"])
        if update_local:
            config.select_workspace(a.name)
        return {"workspace": a.name}
    if action in ("copy", "move", "delete"):
        return {
            "id": service.workspace_operation(action, a.name, a.to_image, a.destination)
        }
    key = service.catalogue.workspace(
        a.name if action in ("info", "show") else action, choices["image"]
    )
    return {"id": key, **service.catalogue.read()["workspaces"][key]}
