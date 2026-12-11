"""Desktop-assisted login with a separate, memory-only host Grafana session."""

import sys

import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError


def target(core, name, project=None):
    from slurm_atlas.jobs.service import Service
    from slurm_atlas.backend.core import authenticated_username
    from slurm_atlas.hosts.sessions import require_owned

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
    from slurm_atlas.hosts.control import call

    project, key, record = host
    return call(core, project, key, record, "monitoring", request, timeout=120)


def selected_host(core, project=None):
    """Discover only this account's READY host in the selected workspace."""
    from digitalhub.utils.exceptions import ForbiddenError
    from slurm_atlas.backend.core import authenticated_username
    from slurm_atlas.common.errors import ProjectStateMissing
    from slurm_atlas.storage.catalogue import Catalogue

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
    from slurm_atlas.monitoring.auth import check_identity, MONITORING_ORIGIN
    from slurm_atlas.monitoring.client import MonitoringSession, verify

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
    from slurm_atlas.monitoring.auth import (
        core_identity,
        monitoring_session,
        MONITORING_ORIGIN,
    )
    from slurm_atlas.monitoring.client import (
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
    host_result = None
    host_missing = False
    local_missing = False
    local_storage = None
    local_id = None
    try:
        with monitoring_session(core, storage=args.storage) as (client, local_identity):
            verify(client, local_identity["tenant"])
            local_storage = client.storage
            host_result = remote_call(
                core, host, {"action": "status", "identity": identity}
            )
            host_missing = bool(host_result.get("login_required"))
            if host_missing and not args.status:
                local_id = active_session_id(client)
    except LoginRequired:
        local_missing = True
    if host_result is None:
        host_result = remote_call(
            core,
            host,
            {
                "action": "status",
                "identity": identity,
                "tokens": local_missing and not args.status,
            },
        )
        host_missing = bool(host_result.get("login_required"))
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
                    host_tokens = host_result.get("tokens")
                    if host_tokens is None:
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
                    from slurm_atlas.monitoring.client import session_id_from_tokens

                    host_id = session_id_from_tokens(host_tokens)
                    if active_session_id(client) == host_id:
                        raise AtlasError(
                            "Grafana reused the host session; local credential was not saved"
                        )
                    local_client = client
        except ImportError:
            raise AtlasError(
                "Login dependencies are missing; reinstall slurm-atlas in its dedicated environment. See docs/guides/installation.md"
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
                result = remote_call(
                    core,
                    host,
                    {
                        "action": "install",
                        "identity": identity,
                        "cookie": host_client.cookie,
                    },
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
    from slurm_atlas.monitoring.auth import core_identity

    host = target(core, args.host, getattr(args, "project", None))
    remote_call(core, host, {"action": "clear", "identity": core_identity(core)})
    return {
        "monitoring": "Host credential cleared",
        "host": host[2]["name"],
        "server_sessions": "not revoked",
    }


def after_start(core, choices, name):
    """Monitoring is optional for an otherwise usable Core-backed host."""
    from slurm_atlas.cli.app import parser

    arguments = ["--project", choices["project"], "login", "--host", name]
    if not sys.stdin.isatty():
        arguments.append("--status")
    try:
        result = login(parser().parse_args(arguments), core)
        return result.get("host_monitoring", "login_required")
    except Exception as exc:
        print(
            "Host is ready; monitoring is not connected ("
            + type(exc).__name__
            + "). Run atlas login to complete it.",
            file=sys.stderr,
        )
        return "unavailable"
