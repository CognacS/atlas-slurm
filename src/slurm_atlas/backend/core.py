"""DigitalHub Core0.16 boundary. No Kubernetes administrator access required."""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
from urllib.parse import urlparse

from slurm_atlas.common.errors import AtlasError, ProjectStateMissing
from slurm_atlas.storage.store import S3Objects
from slurm_atlas.jobs.resources import image_repository


def authenticated_username(core):
    """Use Core's authenticated identity, never an unverified local token claim."""
    user = core.get("/api/auth").get("username")
    if not isinstance(user, str) or not user:
        raise AtlasError("Core did not confirm an authenticated username")
    return user


class Core:
    def __init__(self):
        import digitalhub as dh
        from digitalhub.stores.client.factory import get_client

        self.dh, self.http = dh, get_client()._http_handler

    def get(self, path, **params):
        from digitalhub.stores.client.http.request import BackendReq

        return self.http.execute_request(
            BackendReq.from_http("GET", path, params=params, timeout=30)
        )

    def permission_cache(self):
        """Use the SDK's current authenticated identity for local permission hints."""
        from slurm_atlas.backend.permissions import DeniedProjects, credential_scope

        scope = credential_scope(
            self.dh.get_credentials_and_config(), self.dh.get_current_profile()
        )
        return DeniedProjects(scope) if scope else None

    def profiles(self):
        return self.get("/.well-known/k8s-profiles")

    def projects(self):
        return self.dh.list_projects()

    def project(self, name, create=False):
        if create:
            return self.dh.get_or_create_project(name)
        return self.dh.get_project(name)

    def objects(self, project, create=False):
        try:
            artifact = self.dh.get_artifact("slurm-atlas-state", project=project)
        except Exception as exc:
            # Never turn auth/network failures into a second authoritative catalogue.
            missing = (
                "404" in str(exc)
                or "No such" in str(exc)
                or str(exc) == "No object found."
            )
            if missing and not create:
                raise ProjectStateMissing(
                    "Cannot find project state; initialize the project or check access"
                ) from exc
            if not create or not missing:
                raise AtlasError(
                    "Cannot find project state; initialize the project or check access"
                ) from exc
            with tempfile.TemporaryDirectory() as folder:
                marker = Path(folder) / "state.json"
                marker.write_text('{"format":"slurm-atlas-v1"}\n')
                artifact = self.project(project).log_artifact(
                    name="slurm-atlas-state", source=str(marker)
                )
        # Concurrent first-time initialization may log multiple artifact versions.
        # Always choose the earliest root so all clients share one catalogue.
        versions = self.dh.get_artifact_versions("slurm-atlas-state", project=project)
        if versions:
            artifact = min(versions, key=lambda a: str(a.metadata.created))
        uri = urlparse(artifact.spec.path)
        if uri.scheme != "s3":
            raise AtlasError("Atlas project state requires S3 artifact storage")
        from slurm_atlas.common.config import remote_interface
        from slurm_atlas.storage.credentials import sdk_client

        return S3Objects(
            sdk_client(renew_role=remote_interface()),
            uri.netloc,
            uri.path.lstrip("/").rsplit("/", 1)[0] + "/atlas",
        )

    def runs(self, project):
        """Use SDK pagination without losing readable pages on a later denial."""
        from dataclasses import replace
        from digitalhub.stores.client.common.enums import ApiType, BackendOp
        from digitalhub.stores.client.compiler.compiler import BackendOperationCompiler
        from digitalhub.stores.client.compiler.operation import ClientOp
        from digitalhub.stores.client.compiler.targets import ContextCollectionTarget
        from digitalhub.stores.client.executor.executor import ClientOpExecutor

        request = BackendOperationCompiler().compile(
            ClientOp(
                ApiType.CONTEXT, BackendOp.LIST, ContextCollectionTarget(project, "run")
            )
        )
        request = replace(
            request,
            params={**request.params, "page": 0, "size": 100, "sort": "created,desc"},
            timeout=30,
        )
        # SDK0.16's public list API buffers every page. Its iterator retains raw
        # native status fields and yields earlier pages before a later 403.
        # Keep this pinned-SDK dependency here until a public iterator exists.
        executor = ClientOpExecutor(self.http)
        for page in executor._iter_paginated_responses(request):
            yield from page["content"]

    def run(self, project, run_id):
        return self.dh.get_run(run_id, project=project)

    def submit(
        self,
        project,
        name,
        image,
        source,
        args,
        profile,
        resources,
        workspace="/workspace",
        shared_claim=None,
    ):
        import base64

        function = self.project(project).new_function(
            name=name,
            kind="container",
            image=image,
            command="/opt/atlas-runtime/bin/python",
            source={
                "source": "atlas_bootstrap.py",
                "base64": base64.b64encode(source.encode()).decode(),
                "lang": "python",
            },
        )
        run = function.run(
            "job",
            args=["-I", "/shared/atlas_bootstrap.py", *args],
            profile=profile,
            resources=resources,
            fs_group=1000,
            volumes=(
                [
                    {
                        "volume_type": "shared_volume",
                        "name": shared_claim,
                        "mount_path": "/workspace",
                    }
                ]
                if shared_claim
                else [
                    {
                        "volume_type": "ephemeral",
                        "name": "workspace",
                        "mount_path": workspace,
                        "spec": {"size": "100Gi"},
                    }
                ]
                if workspace
                else []
            ),
        )
        return run, function.key

    def stop(self, project, run_id):
        run = self.run(project, run_id)
        run.refresh()
        if run.status.state in ("CREATED", "READY", "PENDING"):
            self.dh.delete_run(run_id, project=project)
            return {"deleted": True}
        run.stop()
        return {"deleted": False}

    def wait(self, run, timeout=1800):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            run.refresh()
            for pod in run.to_dict().get("status", {}).get("k8s", {}).get("pods", []):
                for container in pod.get("status", {}).get("containerStatuses", []):
                    waiting = container.get("state", {}).get("waiting", {})
                    if waiting.get(
                        "reason"
                    ) == "CreateContainerConfigError" and "runAsNonRoot" in waiting.get(
                        "message", ""
                    ):
                        self.stop(run.project, run.id)
                        raise AtlasError(
                            "Image must declare a numeric non-root USER; validation probe was cancelled"
                        )
            if run.status.state in ("COMPLETED", "ERROR", "STOPPED"):
                if run.status.state != "COMPLETED":
                    raise AtlasError(f"Atlas job {run.id} ended as {run.status.state}")
                return
            time.sleep(2)
        raise AtlasError(f"Job {run.id} is still active; inspect it with atlas squeue")

    def remove_image(self, project, record):
        key = record.get("registry_key")
        if not key:
            for image in self.dh.list_containerimages(project=project):
                if image.spec.image in (
                    record.get("image"),
                    record.get("built_tag"),
                ) or (
                    record.get("image")
                    and image_repository(image.spec.image)
                    == image_repository(record["image"])
                ):
                    key = image.key
                    break
        if not key:
            return {
                "requested": False,
                "reason": "No matching Core image registration",
                "registry_verified": False,
            }
        self.dh.delete_containerimage(key, project=project, cascade=True)
        # Core0.16 performs registry deletion best-effort; metadata deletion is not proof of layer GC.
        return {
            "requested": True,
            "registry_verified": False,
            "via": "Core containerimage deletion",
        }
