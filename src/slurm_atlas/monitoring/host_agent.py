"""Private host agent: one in-memory Grafana session, serialized metric reads.

Only this process owns the host's cookie. CLI processes receive JSON responses,
never the cookie, so rotation cannot race across independent squeue/sinfo calls.
The Unix socket is beside the private host configuration, outside the workspace.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import resource
import socket
import socketserver
import stat
import subprocess
import sys
import time

import slurm_atlas.common.config as config
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import LoginRequired, MonitoringSession, MAX_RESPONSE

LIMIT = MAX_RESPONSE + 65536


def location():
    path = config.locate()
    parent = path.parent
    if path.resolve().is_relative_to(Path("/workspace").resolve()):
        raise AtlasError(
            "Host monitoring configuration must be outside the shared workspace"
        )
    info = parent.lstat()
    if (
        parent.is_symlink()
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise AtlasError(
            "Host monitoring requires a private user-owned configuration directory"
        )
    return parent / "monitoring.sock"


def rpc(request):
    """Use bounded local messages; no credential is returned to the caller."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(45)
            connection.connect(str(location()))
            with connection.makefile("rwb") as stream:
                stream.write(json.dumps(request).encode() + b"\n")
                stream.flush()
                raw = stream.readline(LIMIT + 1)
    except (FileNotFoundError, ConnectionRefusedError):
        raise LoginRequired(
            "Host monitoring login required. On your local computer run: atlas login --host login"
        ) from None
    if not raw.endswith(b"\n") or len(raw) > LIMIT:
        raise AtlasError("Invalid host monitoring response")
    response = json.loads(raw)
    if response.get("error") == "login_required":
        raise LoginRequired(
            "Host Grafana session expired or missing. On your local computer run: atlas login --host login"
        )
    if "error" in response:
        raise AtlasError("Host monitoring request failed (" + response["error"] + ")")
    return response["result"]


class Agent:
    def __init__(self):
        from slurm_atlas.monitoring.auth import core_identity
        from slurm_atlas.backend.core import Core

        self.identity = core_identity(Core())
        self.client = None

    def dispatch(self, request):
        from slurm_atlas.monitoring.auth import check_identity, MONITORING_ORIGIN

        action = request.get("action")
        if action == "install":
            supplied = request.get("identity", {})
            for key in ("username", "tenant", "core_origin"):
                if supplied.get(key) != self.identity[key]:
                    raise AtlasError(
                        "Core identity differs between local computer and host"
                    )
            cookie = request.get("cookie")
            if (
                not isinstance(cookie, str)
                or not cookie
                or len(cookie) > 65536
                or any(c in cookie for c in "\r\n")
            ):
                raise AtlasError("Invalid monitoring credential")
            candidate = MonitoringSession(MONITORING_ORIGIN, cookie)
            try:
                check_identity(candidate, self.identity)
            except BaseException:
                candidate.close()
                raise
            if self.client:
                self.client.close()
            self.client = candidate
            return {"identity": self.identity}
        if action == "clear":
            if self.client:
                self.client.close()
            self.client = None
            return {"cleared": True}
        if self.client is None:
            raise LoginRequired("No host session")
        if action == "status":
            check_identity(self.client, self.identity)
            result = {"identity": self.identity}
            if request.get("tokens"):
                result["tokens"] = self.client.get("/api/user/auth-tokens")
            return result
        if action == "get":
            # MonitoringSession permits only same-origin /api/ GETs, with its
            # own tightly scoped rotation POST. No caller-supplied URL/headers.
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise AtlasError("Invalid monitoring parameters")
            return self.client.get(request.get("path", ""), **params)
        raise AtlasError("Unknown host monitoring request")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(45)
        try:
            raw = self.rfile.readline(65537)
            if len(raw) > 65536 or not raw.endswith(b"\n"):
                raise AtlasError("Invalid request")
            result = self.server.agent.dispatch(json.loads(raw))
            response = {"result": result}
        except LoginRequired:
            response = {"error": "login_required"}
        except Exception as exc:
            # Never return exception messages, headers or credential values.
            response = {"error": type(exc).__name__}
        encoded = json.dumps(response).encode() + b"\n"
        if len(encoded) > LIMIT:
            encoded = b'{"error":"ResponseTooLarge"}\n'
        try:
            self.wfile.write(encoded)
        except (BrokenPipeError, OSError):
            pass  # A disconnected client must not dump a traceback to a log.


class AgentServer(socketserver.UnixStreamServer):
    def __init__(self, path, agent):
        self.agent = agent
        super().__init__(str(path), Handler)
        Path(path).chmod(0o600)


def serve():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    path = location()
    agent = Agent()
    # A single server serializes both reads and replacement sessions. A failed
    # second startup must not unlink an active agent's socket.
    with AgentServer(path, agent) as server:
        try:
            server.serve_forever()
        finally:
            if agent.client:
                agent.client.close()
            path.unlink(missing_ok=True)


class RemoteClient:
    storage = "host_memory"
    session_reused = True

    def get(self, path, **params):
        return rpc({"action": "get", "path": path, "params": params})


@contextmanager
def session(core):
    from slurm_atlas.monitoring.auth import core_identity

    identity = core_identity(core)
    result = rpc({"action": "status"})
    if result["identity"] != identity:
        raise AtlasError("Host monitoring agent belongs to another Core identity")
    yield RemoteClient(), identity


def bootstrap(request):
    """Called over pinned SSH with the cookie solely on stdin, never argv."""
    from slurm_atlas.monitoring.auth import core_identity
    from slurm_atlas.backend.core import Core
    from slurm_atlas.monitoring.client import origin

    values = config.read()
    if not values.get("remote_host"):
        raise AtlasError("Monitoring bridge requires a provisioned login host")
    # The source is authenticated through the Core-owned pinned host SSH key.
    # Confirm the target's independent Core user/unit before binding its public
    # endpoint. Native jobs use an internal HTTP Core route, not the public URL.
    from slurm_atlas.backend.context import scoped

    core = scoped(Core())
    username = core.get("/api/auth").get("username")
    tenant = core.get("/.well-known/configuration").get("k8s_namespace")
    expected = request["identity"]
    if (username, tenant) != (expected.get("username"), expected.get("tenant")):
        raise AtlasError("Local and host Core accounts/units do not match")
    public = origin(expected["core_origin"])
    if values.get("monitoring_core_origin") not in (None, public):
        raise AtlasError("Host monitoring is bound to another Core endpoint")
    parent = config.locate().parent
    if parent.is_symlink() or parent.stat().st_uid != os.getuid():
        raise AtlasError("Host configuration is not privately owned")
    parent.chmod(0o700)
    values["monitoring_core_origin"] = public
    config.write(values)
    expected_host = core_identity(core)

    def checked_rpc():
        result = rpc(request)
        if (
            request["action"] in ("status", "install")
            and result.get("identity") != expected_host
        ):
            raise AtlasError("Host monitoring agent belongs to another Core identity")
        return result

    try:
        return checked_rpc()
    except LoginRequired:
        if request["action"] != "install":
            return {"login_required": True}
    # The agent may exist with no cookie: install is still accepted by that
    # agent. Only a genuinely absent/stale listener needs a new process.
    import fcntl

    path = location()
    descriptor = os.open(
        path.with_suffix(".startup"), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(2)
                probe.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            if path.exists():
                if not stat.S_ISSOCK(path.lstat().st_mode):
                    raise AtlasError("Unexpected object at monitoring socket path")
                path.unlink()
            code = (
                "import sys; sys.path.insert(0, "
                + repr(str(Path(__file__).parents[2]))
                + "); from slurm_atlas.monitoring.host_agent import serve; serve()"
            )
            subprocess.Popen(
                [sys.executable, "-I", "-c", code],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            for _ in range(300):
                if path.exists():
                    break
                time.sleep(0.1)
            else:
                raise AtlasError("Host monitoring agent did not start")
    finally:
        os.close(descriptor)
    return checked_rpc()
