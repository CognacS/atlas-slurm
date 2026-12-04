"""Workflow-held RWX storage for accounts without standalone PVC provisioning.

The workflow owns the claim: this is session storage, with S3 checkpoints for
recovery. Every acknowledged native ID is recorded before the next API call.
"""

import base64
import time

from .errors import AtlasError


def create_volume(core, project, key, size, record, timeout=240):
    """Retain a native workflow volume with an allocation-free suspend node."""
    from digitalhub.stores.client.http.request import BackendReq

    def create(entity, body):
        body["project"] = project
        return core.http.execute_request(
            BackendReq.from_http(
                "POST", f"/api/v1/-/{project}/{entity}", json=body, timeout=30
            )
        )

    name = "hv-" + key[:12]
    # A standard Argo suspend node retains the workflow without a long-running
    # delegated Core Job. CPU/RAM for SSH and the editor belong to the separate
    # reserved host service; there is no idle compute keeper to expire.
    source = """from hera.workflows import Workflow, Suspend

def pipeline():
    with Workflow(entrypoint="hold") as workflow:
        Suspend(name="hold")
    return workflow
"""
    workflow = create(
        "workflows",
        {
            "name": name,
            "kind": "hera",
            "metadata": {"name": name, "project": project},
            "spec": {
                "source": {
                    "source": "volume.py",
                    "handler": "pipeline",
                    "lang": "python",
                    "base64": base64.b64encode(source.encode()).decode(),
                }
            },
        },
    )
    reference = f"hera://{project}/{name}:{workflow['id']}"
    record(volume_workflow=workflow["id"])
    for phase in ("build", "pipeline"):
        spec = {
            "workflow": reference,
            "profile": "cpu",
            "resources": {"cpu": "100m", "mem": "256Mi"},
        }
        if phase == "pipeline":
            spec["volumes"] = [
                {
                    "volume_type": "persistent_volume_claim",
                    "name": "workspace",
                    "mount_path": "/workspace",
                    "spec": {"size": str(size)},
                }
            ]
        task = create("tasks", {"kind": "hera+" + phase, "spec": spec})
        run = create(
            "runs",
            {
                "kind": "hera+" + phase + ":run",
                "spec": {
                    "workflow": reference,
                    "task": f"hera+{phase}://{project}/{task['id']}",
                },
            },
        )
        record(**{"volume_" + phase: run["id"]})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = core.get(f"/api/v1/-/{project}/runs/{run['id']}")
            status = raw.get("status") or {}
            state = status.get("state")
            if phase == "build" and state == "COMPLETED":
                break
            if state in ("COMPLETED", "ERROR", "STOPPED"):
                raise AtlasError(
                    f"Volume {phase} ended as {state}; inspect host status"
                )
            if phase == "pipeline":
                # Core0.16 publishes this map without kind/status fields. The
                # attached host separately verifies the actual Bound claim.
                for pvc in ((status.get("k8s") or {}).get("pvc") or {}).values():
                    metadata, spec = pvc.get("metadata") or {}, pvc.get("spec") or {}
                    labels = metadata.get("labels") or {}
                    if (
                        labels.get("dhcore/run") == run["id"]
                        and labels.get("dhcore/project") == project
                        and "ReadWriteMany" in spec.get("accessModes", [])
                        and spec.get("volumeMode", "Filesystem") == "Filesystem"
                        and metadata.get("name")
                    ):
                        record(claim=metadata["name"])
                        return metadata["name"], run["id"]
            time.sleep(2)
        else:
            raise AtlasError(
                "Volume startup is still uncertain; inspect host status before retrying"
            )
    raise AtlasError("Volume workflow did not expose a claim")


def require_volume(core, project, storage):
    """A session claim is usable only while its explicitly recorded owner runs."""
    if storage.get("owner_run"):
        raw = core.get(f"/api/v1/-/{project}/runs/{storage['owner_run']}")
        if (raw.get("status") or {}).get("state") != "RUNNING":
            raise AtlasError(
                "Session volume owner is not running; submissions are blocked. "
                "Recover from the last S3 backup in a new host session."
            )


def stop_volume(core, project, native):
    """Stop native workflow runs without requiring a local Hera runtime plugin."""
    from digitalhub.stores.client.http.request import BackendReq

    raw = core.get(f"/api/v1/-/{project}/runs/{native}")
    if (raw.get("status") or {}).get("state") in ("STOPPED", "COMPLETED", "ERROR"):
        return
    return core.http.execute_request(
        BackendReq.from_http(
            "POST", f"/api/v1/-/{project}/runs/{native}/stop", timeout=30
        )
    )
