"""Perform interactive metadata writes beside storage, through the owned host.

A large environment backup can update the catalogue faster than a laptop can
complete a read/conditional-write round trip. The existing SSH connection lets
us preserve CAS without pausing backups or adding another server/API.
"""

import base64
import io
import json
from pathlib import Path
import shlex
import subprocess
import zipfile

from .errors import AtlasError


def operation(service, host_key, host, action, payload):
    from .remote_sessions import connection_files
    from .ssh_transport import proxy_tunnel

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        package = Path(__file__).parent
        for path in package.rglob("*"):
            if (
                path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix != ".pyc"
            ):
                archive.writestr(
                    "slurm_atlas/" + path.relative_to(package).as_posix(),
                    path.read_bytes(),
                )
    settings = {
        "choices": {
            key: value
            for key, value in service.config.items()
            if key in ("project", "image", "revision", "workspace")
        },
        "host": host_key,
        "action": action,
        "payload": payload,
    }
    code = """import base64,json,os,pathlib,sys,tempfile,zipfile
with tempfile.TemporaryDirectory(prefix='atlas-interactive-control-') as temporary:
    archive=pathlib.Path(temporary)/'code.zip'
    archive.write_bytes(base64.b64decode(ARCHIVE))
    with zipfile.ZipFile(archive) as source:
        source.extractall(temporary)
    sys.path.insert(0,temporary)
    from slurm_atlas.interactive_host import execute
    result=execute(SETTINGS)
    print('ATLAS_INTERACTIVE_RESULT='+json.dumps(result))
""".replace("SETTINGS", repr(settings)).replace(
        "ARCHIVE", repr(base64.b64encode(buffer.getvalue()).decode())
    )
    with proxy_tunnel(
        service.core, service.config["project"], host["native_id"]
    ) as port:
        ssh, alias = connection_files(
            host,
            host_key,
            service.core,
            service.config["project"],
            address="127.0.0.1",
            port=port,
        )
        done = subprocess.run(
            [
                *ssh,
                "-T",
                alias,
                shlex.join(["/opt/atlas-runtime/bin/python", "-I", "-"]),
            ],
            input=code,
            capture_output=True,
            text=True,
            timeout=1800 if action == "prepare" else 180,
        )
    for line in reversed(done.stdout.splitlines()):
        if line.startswith("ATLAS_INTERACTIVE_RESULT="):
            result = json.loads(line.split("=", 1)[1])
            if result.get("error"):
                raise AtlasError(result["error"])
            return result["value"]
    raise AtlasError(
        "The CPU host did not acknowledge the interactive operation; inspect squeue before retrying submission"
    )


def execute(settings):
    """Fixed operation set; only public keys and job settings cross SSH stdin."""
    from .core import Core, authenticated_username
    from .service import Service
    from .script import Request
    from .remote_sessions_keys import valid_public_key

    try:
        choices = {**settings["choices"], "remote_host": settings["host"]}
        service = Service(Core(), choices)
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
            from .host_environment import prepare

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
