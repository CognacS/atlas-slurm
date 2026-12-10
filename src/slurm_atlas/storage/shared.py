"""Explicit live shared workspaces; never substitute artifact copies silently."""

import json
from pathlib import Path, PurePosixPath
import re

from slurm_atlas.common.errors import AtlasError

MOUNT = "/workspace"


def storage_config(claim, workspace):
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", claim or ""):
        raise AtlasError("Specify a valid existing shared PVC name")
    if not re.fullmatch(r"[a-f0-9]{32}", workspace):
        raise AtlasError("Invalid workspace identity")
    return {
        "kind": "shared",
        "claim": claim,
        "mount": MOUNT,
        "root": str(PurePosixPath(MOUNT) / "workspaces" / workspace),
    }


def verify_claim(raw, claim):
    """Require deployed RWX/Bound evidence; workflow lifetime is checked separately."""
    candidates = ((raw.get("status") or {}).get("k8s") or {}).get("sharedPvs") or []
    if isinstance(candidates, dict):
        candidates = candidates.get("sharedPvs", list(candidates.values()))
    candidate = next(
        (
            p
            for p in candidates
            if isinstance(p, dict) and (p.get("metadata") or {}).get("name") == claim
        ),
        None,
    )
    if candidate is None:
        raise AtlasError(
            "Core did not expose the shared claim; cannot verify durable shared storage"
        )
    metadata, spec = candidate.get("metadata") or {}, candidate.get("spec") or {}
    if spec.get("volumeMode", "Filesystem") != "Filesystem":
        raise AtlasError(
            "Shared workspaces require a filesystem volume, not raw block storage"
        )
    if "ReadWriteMany" not in (spec.get("accessModes") or []):
        raise AtlasError("Remote hosts require ReadWriteMany storage across nodes")
    if metadata.get("ownerReferences") or metadata.get("deletionTimestamp"):
        raise AtlasError(
            "Shared claim is owned by a disposable resource or being deleted"
        )
    if (candidate.get("status") or {}).get("phase") != "Bound":
        raise AtlasError("Shared claim is not Bound")
    return True


def prepare(config, workspace, initialize=False):
    mount, root = Path(config["mount"]), Path(config["root"])
    if not mount.is_mount():
        raise AtlasError(
            "Expected shared storage is not mounted; refusing an ephemeral substitute"
        )
    if not root.resolve().is_relative_to(mount.resolve()):
        raise AtlasError("Shared workspace escapes its mount")
    marker = root / ".atlas-workspace-id"
    if marker.is_symlink():
        raise AtlasError("Shared workspace marker cannot be a symbolic link")
    if initialize:
        root.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("x") as stream:
                json.dump({"workspace": workspace, "claim": config["claim"]}, stream)
        except FileExistsError:
            pass
    try:
        identity = json.loads(marker.read_text())
    except (OSError, ValueError):
        raise AtlasError(
            "Shared workspace has not been initialized by its login host"
        ) from None
    if identity != {"workspace": workspace, "claim": config["claim"]}:
        raise AtlasError("Shared workspace identity does not match the submission")
    return root


def execution_directory(root, directory):
    path = Path(directory)
    if not path.is_absolute():
        path = Path(root) / path
    if not path.resolve().is_relative_to(Path(root).resolve()) or not path.is_dir():
        raise AtlasError(
            "Execution directory must be an existing directory inside this workspace"
        )
    return str(path)


def active_operations(state, workspace):
    return [
        record
        for record in state["writers"].values()
        if record.get("workspace") == workspace and record.get("file_operation")
    ]


def backup_allowed(state, workspace, writer):
    saved = state["workspaces"][workspace]
    owner = saved.get("active_host")
    if not owner or writer == "host-" + owner:
        return True
    host = state.get("hosts", {}).get(owner, {})
    return saved.get("file_backup_writer") == writer and host.get("state") == "STOPPED"
