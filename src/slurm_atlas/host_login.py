"""Desktop-assisted login with a separate, memory-only host Grafana session."""

import base64
import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import zipfile

from . import config
from .errors import AtlasError


def target(core, name, project=None):
    from .service import Service
    from .core import authenticated_username
    from .remote_sessions import require_owned

    choices = config.read()
    if project:
        choices["project"] = project
    service = Service(core, choices)
    owner = authenticated_username(core)
    matches = [
        (key, record)
        for key, record in service.catalogue.read().get("hosts", {}).items()
        if record.get("owner") == owner
        and (record.get("name") == name or key == name)
        and record.get("state") == "READY"
    ]
    if len(matches) != 1:
        raise AtlasError("Choose one owned READY host; inspect atlas host list")
    key, record = matches[0]
    require_owned(record, core)
    if record.get("transport") != "websocket":
        raise AtlasError("Host monitoring login requires the authenticated SSH proxy")
    return choices["project"], key, record


def remote_call(core, host, request):
    """Package only library code; pass the credential through encrypted stdin."""
    from .remote_sessions import connection_files
    from .ssh_transport import proxy_tunnel

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(Path(__file__).parent.glob("*.py")):
            # Stable archive timestamps let repeated status/login calls reuse
            # the same private source cache instead of leaving a new copy.
            member = zipfile.ZipInfo("slurm_atlas/" + path.name)
            member.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(member, path.read_bytes())
    code = base64.b64encode(buffer.getvalue()).decode()
    digest = hashlib.sha256(buffer.getvalue()).hexdigest()
    # Executable text has no credential. The remote payload is never logged or
    # written to disk; only its source-code archive is extracted privately.
    bootstrap = """import base64, hashlib, io, json, os, pathlib, sys, tempfile, zipfile
import resource
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
payload = json.load(sys.stdin)
from slurm_atlas import config
parent = config.locate().parent
folder = parent / ("monitoring-code-" + payload["digest"][:16])
if not folder.exists():
    staged = pathlib.Path(tempfile.mkdtemp(prefix="monitoring-code-", dir=parent))
    raw = base64.b64decode(payload["code"])
    if hashlib.sha256(raw).hexdigest() != payload["digest"]:
        raise RuntimeError("Invalid library archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for name in archive.namelist():
            path = pathlib.PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts:
                raise RuntimeError("Invalid library path")
        archive.extractall(staged)
    try:
        os.rename(staged, folder)
    except OSError:
        if not folder.is_dir():
            raise
        import shutil
        shutil.rmtree(staged)
# config was loaded from the installed package before selecting the new source.
# Reload all package modules so an older running host can use this bridge.
for name in list(sys.modules):
    if name == "slurm_atlas" or name.startswith("slurm_atlas."):
        del sys.modules[name]
sys.path.insert(0, str(folder))
from slurm_atlas.host_monitoring import bootstrap
try:
    result = bootstrap(payload["request"])
    print(json.dumps({"result": result}))
except Exception as exc:
    print(json.dumps({"error": type(exc).__name__}))
    raise SystemExit(1)
"""
    project, key, record = host
    with proxy_tunnel(core, project, record["native_id"]) as port:
        ssh, alias = connection_files(
            record, key, core, project, address="127.0.0.1", port=port
        )
        command = shlex.join(["/opt/atlas-runtime/bin/python", "-I", "-c", bootstrap])
        result = subprocess.run(
            [*ssh, "-T", "-o", "BatchMode=yes", alias, command],
            input=json.dumps(
                {"code": code, "digest": digest, "request": request}
            ).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
    try:
        response = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise AtlasError(
            "Host login did not return a valid response; no credential was logged"
        ) from None
    if result.returncode or "error" in response:
        raise AtlasError(
            "Host login failed ("
            + response.get("error", "SSHError")
            + "); check host and Core status"
        )
    return response["result"]


def selected_host(core, project=None):
    """Discover only this account's READY host in the selected workspace."""
    from digitalhub.utils.exceptions import ForbiddenError
    from .core import authenticated_username
    from .errors import ProjectStateMissing
    from .workspace import Catalogue

    try:
        choices = config.read()
    except AtlasError:
        return None  # Login also works before atlas init.
    project = project or choices.get("project")
    if not project or not choices.get("image"):
        return None
    try:
        state = Catalogue(core.objects(project)).read()
    except (ForbiddenError, ProjectStateMissing):
        return None
    workspace = next(
        (
            key
            for key, saved in state["workspaces"].items()
            if saved["image"] == choices["image"]
            and saved["name"] == choices.get("workspace", "main")
        ),
        None,
    )
    if not workspace:
        return None
    owner = authenticated_username(core)
    matches = [
        key
        for key, record in state.get("hosts", {}).items()
        if record.get("workspace") == workspace
        and record.get("owner") == owner
        and record.get("state") == "READY"
        and not record.get("cancel")
    ]
    if len(matches) > 1:
        raise AtlasError(
            "More than one ready host matches; choose atlas login --host NAME"
        )
    return matches[0] if matches else None


def verified_cookie(cookie, identity):
    from .auth import check_identity, MONITORING_ORIGIN
    from .monitoring import MonitoringSession, verify

    client = MonitoringSession(MONITORING_ORIGIN, cookie)
    try:
        check_identity(client, identity)
        verify(client, identity["tenant"])
        return client
    except BaseException:
        client.close()
        raise


def login(args, core, progress=None):
    """Reuse valid sides; acquire only missing sessions in one browser workflow."""
    from .auth import core_identity, monitoring_session, MONITORING_ORIGIN
    from .monitoring import (
        LoginRequired,
        capture_cookies,
        capture_cookie,
        active_session_id,
        verify,
    )

    if args.timeout <= 0:
        raise AtlasError("Login timeout must be positive")
    if config.remote_interface():
        raise AtlasError("Run atlas login --host NAME on your local computer")
    host = target(core, args.host, getattr(args, "project", None))
    identity = core_identity(core)
    host_result = remote_call(core, host, {"action": "status", "identity": identity})
    host_missing = bool(host_result.get("login_required"))
    local_missing = False
    local_storage = None
    local_id = None
    try:
        with monitoring_session(core, storage=args.storage) as (client, local_identity):
            verify(client, local_identity["tenant"])
            local_storage = client.storage
            if host_missing and not args.status:
                local_id = active_session_id(client)
    except LoginRequired:
        local_missing = True
    initially_missing = local_missing or host_missing

    def report():
        return {
            "core": "authenticated",
            "local_monitoring": "login_required" if local_missing else "authenticated",
            "monitoring": "login_required"
            if local_missing or host_missing
            else "authenticated",
            "host_monitoring": "login_required" if host_missing else "authenticated",
            "local_storage": local_storage,
            "storage": "host_memory",
            "session_reused": not initially_missing,
            "host": host[2]["name"],
        }

    if args.status or not initially_missing:
        return report()
    if args.no_browser or not sys.stdin.isatty():
        raise AtlasError(
            "Monitoring login required; run atlas login in a local terminal to connect local and host monitoring"
        )
    if progress:
        progress("browser")
    clients = []
    try:
        try:
            if local_missing and host_missing:
                cookies = capture_cookies(
                    MONITORING_ORIGIN, args.timeout, count=2, diagnostics=False
                )
                clients.append(verified_cookie(cookies[0], identity))
                clients.append(verified_cookie(cookies[1], identity))
                if active_session_id(clients[0]) == active_session_id(clients[1]):
                    raise AtlasError(
                        "Grafana did not create independent local and host sessions; nothing was saved"
                    )
                local_client, host_client = clients
            else:
                cookie = capture_cookie(
                    MONITORING_ORIGIN, args.timeout, diagnostics=False
                )
                client = verified_cookie(cookie, identity)
                clients.append(client)
                if host_missing:
                    if active_session_id(client) == local_id:
                        raise AtlasError(
                            "Grafana reused the local session; host credential was not installed"
                        )
                    host_client = client
                else:
                    host_tokens = remote_call(
                        core,
                        host,
                        {
                            "action": "get",
                            "identity": identity,
                            "path": "/api/user/auth-tokens",
                            "params": {},
                        },
                    )
                    from .monitoring import session_id_from_tokens

                    host_id = session_id_from_tokens(host_tokens)
                    if active_session_id(client) == host_id:
                        raise AtlasError(
                            "Grafana reused the host session; local credential was not saved"
                        )
                    local_client = client
        except ImportError:
            raise AtlasError(
                "Install slurm-atlas[monitoring] and run python -m playwright install --no-shell chromium"
            ) from None
        if local_missing:
            # Keep all storage, account binding, rotation and locking in the
            # existing session manager. It never receives the host's cookie.
            with monitoring_session(
                core,
                interactive=True,
                storage=args.storage,
                timeout=args.timeout,
                cookie_source=lambda: local_client.cookie,
            ) as (client, local_identity):
                verify(client, local_identity["tenant"])
                local_storage = client.storage
            local_missing = False
        if host_missing:
            try:
                remote_call(
                    core,
                    host,
                    {
                        "action": "install",
                        "identity": identity,
                        "cookie": host_client.cookie,
                    },
                )
                result = remote_call(
                    core, host, {"action": "status", "identity": identity}
                )
                host_missing = bool(result.get("login_required"))
                if host_missing:
                    raise AtlasError("Host monitoring session was not retained")
            except AtlasError as exc:
                raise AtlasError(
                    "Local monitoring is connected, but host setup was not confirmed. Run atlas login --status before trying again. "
                    + str(exc)
                ) from exc
        return report()
    finally:
        for client in clients:
            client.close()


def logout(args, core):
    from .auth import core_identity

    host = target(core, args.host, getattr(args, "project", None))
    remote_call(core, host, {"action": "clear", "identity": core_identity(core)})
    return {
        "monitoring": "Host credential cleared",
        "host": host[2]["name"],
        "server_sessions": "not revoked",
    }
