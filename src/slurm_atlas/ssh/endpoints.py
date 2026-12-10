"""Bind private SSH endpoints to their exact native Atlas compute run."""

import ipaddress

from slurm_atlas.common.errors import AtlasError

TERMINAL = {"COMPLETED", "ERROR", "STOPPED", "CANCELLED", "TIMEOUT"}


def verify_endpoint(core, project, record):
    from slurm_atlas.ssh.keys import valid_public_key

    endpoint = record.get("interactive", {}).get("endpoint")
    if not endpoint:
        raise AtlasError("Interactive allocation is not ready yet")
    address = str(ipaddress.ip_address(endpoint["address"]))
    if endpoint.get("port") != 2222 or endpoint.get("user") != "atlas":
        raise AtlasError("Unexpected interactive SSH endpoint")
    valid_public_key(endpoint.get("host_key"))
    raw = core.get(f"/api/v1/-/{project}/runs/{record['native_id']}")
    if (raw.get("status") or {}).get("state") in TERMINAL:
        raise AtlasError("Interactive allocation has ended")
    # Only pod addresses reported by Core for this exact run are eligible. Node
    # ports, catalogue-supplied arbitrary hosts and stale/restarted pods are not.
    pods = ((raw.get("status") or {}).get("k8s") or {}).get("pods") or []
    addresses = {(pod.get("status") or {}).get("podIP") for pod in pods}
    if address not in addresses:
        raise AtlasError("Interactive endpoint no longer matches its native Atlas job")
    return endpoint
