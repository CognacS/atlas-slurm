"""Bind a validated probe's running image digest to the requested registry image."""

import re

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.jobs.resources import image_repository

DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def probe_reference(snapshot, requested, native_id):
    """CRI can report an older repository alias for identical image contents.

    Trust neither that alias nor an arbitrary imageID elsewhere in the snapshot.
    Require the exact probe run label, the job's declared primary container, and
    the pod's requested image. Only then bind its qualified manifest digest to
    the requested repository. Bare config hashes are not registry manifest proof.
    """
    k8s = (snapshot.get("status") or {}).get("k8s") or {}
    job = k8s.get("job") or {}
    template = (job.get("spec") or {}).get("template") or {}
    containers = (template.get("spec") or {}).get("containers") or []
    primary = [
        container.get("name")
        for container in containers
        if container.get("image") == requested
    ]
    if len(primary) != 1 or not primary[0] or not native_id:
        raise AtlasError(
            "Validation probe did not declare the requested image in one primary container"
        )
    expected_digest = requested.partition("@")[2]
    references = set()
    for pod in k8s.get("pods") or []:
        labels = (pod.get("metadata") or {}).get("labels") or {}
        if labels.get("dhcore/run") != native_id:
            continue
        declared = {
            container.get("name"): container.get("image")
            for container in (pod.get("spec") or {}).get("containers") or []
        }
        if declared.get(primary[0]) != requested:
            continue
        for container in (pod.get("status") or {}).get("containerStatuses") or []:
            if container.get("name") != primary[0]:
                continue
            value = container.get("imageID") or container.get("image_id")
            if not isinstance(value, str) or "@" not in value:
                continue
            digest = value.rpartition("@")[2]
            if not DIGEST.fullmatch(digest):
                continue
            if expected_digest and expected_digest != digest:
                raise AtlasError(
                    "Validation probe content does not match the requested pinned image"
                )
            references.add(image_repository(requested) + "@" + digest)
    if len(references) != 1:
        raise AtlasError(
            "Validation probe did not provide one unambiguous immutable manifest digest"
        )
    return references.pop()
