"""Complete recovery points and their environment references, separate from partial saves."""

import copy


def environment(state, workspace, writer=None):
    saved = state["workspaces"][workspace]
    host = state.get("hosts", {}).get((writer or "").removeprefix("host-"), {})
    job = state.get("jobs", {}).get(writer, {})
    image = host.get("compute_image") or job.get("image") or saved["image"]
    revisions = state["images"].get(image, {})
    revision = (
        host.get("compute_revision") or job.get("revision") or revisions.get("current")
    )
    return {
        "image": image,
        "revision": revision,
        "image_ref": host.get("compute_ref")
        or revisions.get("revisions", {}).get(revision, {}).get("image"),
        "host_image": host.get("server_image"),
        "host_ref": host.get("image"),
    }


def retained(saved, include_partial=False):
    rows = [
        saved.get("complete_checkpoint"),
        *reversed(saved.get("checkpoint_history", [])),
    ]
    if include_partial:
        rows.insert(0, saved.get("partial_backup"))
    if (
        include_partial
        and not saved.get("complete_checkpoint")
        and not saved.get("checkpoint_history")
    ):
        legacy = [
            {
                "id": saved.get("head"),
                "time": saved.get("backup", {}).get("last_success", 0),
            },
            *saved.get("history", []),
        ]
        rows.extend(
            {
                "id": "legacy-" + row["id"],
                "head": row["id"],
                "time": row.get("time", 0),
                "complete": False,
                "image": saved["image"],
                "revision": None,
                "image_ref": None,
                "omissions": [
                    "Legacy backup completeness and environment are unverified"
                ],
            }
            for row in legacy
            if row.get("id")
        )
    seen, result = set(), []
    for row in rows:
        if row and row["id"] not in seen:
            seen.add(row["id"])
            result.append(copy.deepcopy(row))
    return result


def record(state, workspace, point):
    saved = state["workspaces"][workspace]
    if not point["complete"]:
        saved["partial_backup"] = copy.deepcopy(point)
        return
    previous = saved.get("complete_checkpoint")
    policy = saved["policy"]
    boundary = saved.get("last_checkpoint_archive", point["time"])
    changed = previous and any(
        previous.get(k) != point.get(k) for k in ("head", "image_ref", "host_ref")
    )
    if (
        changed
        and policy.get("archive_enabled", True)
        and point["time"] - boundary >= policy["archive_interval"]
    ):
        saved.setdefault("checkpoint_history", []).append(copy.deepcopy(previous))
        saved["last_checkpoint_archive"] = point["time"]
    saved.setdefault("last_checkpoint_archive", point["time"])
    keep = max(0, policy["versions"] - 1)
    saved["checkpoint_history"] = (
        saved.get("checkpoint_history", [])[-keep:] if keep else []
    )
    saved["complete_checkpoint"] = copy.deepcopy(point)
    saved.pop("partial_backup", None)


def heads(state):
    result = set()
    for saved in state["workspaces"].values():
        result.update(
            point["head"] for point in retained(saved, True) if point.get("head")
        )
        recovery = saved.get("recovery", {})
        if recovery.get("state") not in (None, "COMPLETED", "ABORTED"):
            if recovery.get("checkpoint", {}).get("head"):
                result.add(recovery["checkpoint"]["head"])
            if recovery.get("previous_head"):
                result.add(recovery["previous_head"])
    return result


def image_pins(state):
    result = set()
    for saved in state["workspaces"].values():
        for point in retained(saved, True):
            if point.get("image_ref"):
                result.add(point["image_ref"])
            if point.get("host_ref"):
                result.add(point["host_ref"])
        recovery = saved.get("recovery", {})
        if recovery.get("state") not in (None, "COMPLETED", "ABORTED"):
            result.update(
                ref
                for ref in (
                    recovery.get("checkpoint", {}).get("image_ref"),
                    recovery.get("checkpoint", {}).get("host_ref"),
                    recovery.get("target_image_ref"),
                )
                if ref
            )
    return result
