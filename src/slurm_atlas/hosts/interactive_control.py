"""Perform interactive metadata writes beside storage, through the owned host.

A large environment backup can update the catalogue faster than a laptop can
complete a read/conditional-write round trip. The existing SSH connection lets
us preserve CAS without pausing backups or adding another server/API.
"""

from slurm_atlas.common.errors import AtlasError


def operation(service, host_key, host, action, payload):
    from slurm_atlas.hosts.control import call

    settings = {
        "host": host_key,
        "action": action,
        "payload": payload,
        "choices": {
            key: value
            for key, value in service.config.items()
            if key
            in ("project", "image", "revision", "workspace", "_workspace_override")
        },
    }
    return call(
        service.core,
        service.config["project"],
        host_key,
        host,
        "interactive",
        settings,
        timeout=1800 if action == "prepare" else 180,
    )


def execute(settings):
    """Fixed operation set; only public keys and job settings cross SSH stdin."""
    from slurm_atlas.backend.core import Core, authenticated_username
    from slurm_atlas.jobs.service import Service
    from slurm_atlas.jobs.script import Request
    from slurm_atlas.ssh.keys import valid_public_key

    try:
        choices = {**settings["choices"], "remote_host": settings["host"]}
        from slurm_atlas.backend.context import scoped

        service = Service(scoped(Core()), choices)
        owner = authenticated_username(service.core)
        host = service.catalogue.read().get("hosts", {}).get(settings["host"])
        if (
            not host
            or host.get("owner") != owner
            or host.get("state") != "READY"
            or host.get("cancel")
        ):
            raise AtlasError("Expected the owned ready CPU host")
        payload = settings["payload"]
        if settings["action"] == "prepare":
            from slurm_atlas.hosts.environment import prepare

            image, revision = prepare(service.core, choices)
            value = service.catalogue.read()["images"][image]["revisions"][revision][
                "image"
            ]
        elif settings["action"] == "submit":
            if host.get("workspace") != service.selected_workspace():
                raise AtlasError(
                    "Interactive submission does not match the host workspace"
                )
            # Native SDK/CLI setup is independent from workload activation. A
            # laptop submission never inherits an unrelated host shell prefix.
            import os

            os.environ.pop("VIRTUAL_ENV", None)
            os.environ.pop("CONDA_PREFIX", None)
            workspace = service.catalogue.read()["workspaces"][host["workspace"]]
            os.chdir(workspace["storage"]["root"])
            value = service.submit(
                Request(**payload["request"]),
                argv=["/bin/true"],
                interactive=payload["interactive"],
                image_ref=payload["image_ref"],
            )
        elif settings["action"] == "authorize":
            public = valid_public_key(payload["public"])

            def update(state):
                job = state["jobs"].get(payload["key"])
                if (
                    not job
                    or job.get("owner") != owner
                    or job.get("state") != "RUNNING"
                    or job.get("cancel")
                    or job.get("fenced")
                    or job.get("interactive", {}).get("jump_host") != settings["host"]
                ):
                    raise AtlasError(
                        "Interactive allocation is not owned and running on this host"
                    )
                job["interactive"].setdefault("clients", {})[payload["client"]] = public

            service.catalogue.change(update)
            value = True
        elif settings["action"] == "complete":
            code = payload["exit_code"]
            if not isinstance(code, int) or not 0 <= code <= 255:
                raise AtlasError("Invalid interactive completion status")

            def complete(state):
                job = state["jobs"].get(payload["key"])
                if (
                    not job
                    or job.get("owner") != owner
                    or job.get("interactive", {}).get("jump_host") != settings["host"]
                ):
                    raise AtlasError(
                        "Interactive allocation not owned by this host's account"
                    )
                if not job.get("cancel") and not job.get("fenced"):
                    job["interactive"]["completion"] = code

            service.catalogue.change(complete)
            value = True
        elif settings["action"] == "cancel":
            record = service.job(payload["key"])
            if (
                not record
                or record.get("owner") != owner
                or record.get("interactive", {}).get("jump_host") != settings["host"]
            ):
                raise AtlasError(
                    "Interactive allocation not owned by this host's account"
                )
            value = service.cancel(payload["key"], force=bool(payload.get("force")))
        else:
            raise AtlasError("Unsupported interactive host operation")
        return {"value": value}
    except Exception as exc:
        return {
            "error": str(exc)
            if isinstance(exc, AtlasError)
            else "Interactive host operation failed (" + type(exc).__name__ + ")"
        }
