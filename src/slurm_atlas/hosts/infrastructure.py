"""Identify managed infrastructure by recorded identities, never display names."""

import shlex

from slurm_atlas.common.errors import AtlasError


def records(state):
    result = {}
    for key, host in state.get("hosts", {}).items():
        name = host.get("name") or key
        result[key] = {"kind": "host", "name": name}
        if host.get("native_id"):
            result[host["native_id"]] = {"kind": "host", "name": name}
        for field in ("owner_run", "volume_pipeline"):
            if host.get(field):
                result[host[field]] = {"kind": "volume", "name": name}
    # Storage can outlive every host. Its keeper is still infrastructure.
    for workspace in state.get("workspaces", {}).values():
        storage = workspace.get("storage") or {}
        if storage.get("owner_run"):
            result.setdefault(storage["owner_run"], {"kind": "volume", "name": None})
    storage = state.get("storage") or {}
    if storage.get("owner_run"):
        result.setdefault(storage["owner_run"], {"kind": "volume", "name": None})
    return result


def reject_cancel(record, project):
    name = record.get("name")
    command = ["atlas", "--project", project, "host"]
    if record["kind"] == "host":
        command.extend(["stop", name])
        detail = (
            "Managed login hosts cannot be cancelled with scancel. Use "
            + shlex.join(command)
        )
    elif name:
        command.extend(["release-volume", name])
        detail = (
            "Managed volume keepers cannot be cancelled with scancel. "
            "Use atlas status and the host lifecycle commands; "
            + shlex.join(command)
            + " is only for intentionally releasing the volume after stopping its host"
        )
    else:
        detail = "Managed volume keepers cannot be cancelled with scancel. Use atlas status and atlas host lifecycle commands"
    raise AtlasError(detail)
