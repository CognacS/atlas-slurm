"""One login command; SDK-owned Core auth and narrowly scoped Grafana sessions.

No passwords or browser profiles enter the monitoring store. Keep session access
serialized: otherwise two CLI processes could overwrite a rotated cookie.
"""

from contextlib import contextmanager, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import (
    LoginRequired,
    MonitoringSession,
    capture_cookie,
    origin,
    verify,
)

MONITORING_ORIGIN = "https://observability.atlas.fbk.eu"
SERVICE = "slurm-atlas.monitoring.v1"


def secure_backend():
    """Accept supported OS stores, never keyrings.alt's plaintext fallback."""
    try:
        import keyring

        selected = keyring.get_keyring()
        backends = getattr(selected, "backends", [selected])
        approved = {
            "keyring.backends.macOS",
            "keyring.backends.Windows",
            "keyring.backends.SecretService",
            "keyring.backends.kwallet",
        }
        for backend in backends:
            if type(backend).__module__ in approved and backend.priority > 0:
                return backend
    except Exception:
        pass
    raise AtlasError(
        "No supported OS credential store is available. Configure keyring/Secret Service "
        "or explicitly choose atlas login --storage plaintext on a trusted POSIX machine. "
        "No credential was saved. See docs/guides/authentication.md."
    )


class SessionStore:
    """Account/endpoint-specific secrets plus a non-secret storage preference."""

    def __init__(self, scope, storage=None, root=None):
        try:
            from platformdirs import user_config_path
            from filelock import FileLock
        except ImportError:
            raise AtlasError(
                "Login dependencies are missing; reinstall slurm-atlas in its dedicated environment"
            ) from None
        self.scope = scope
        self.root = (
            Path(root)
            if root
            else user_config_path("slurm-atlas", appauthor=False) / "auth"
        )
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.preference = self.root / (scope + ".json")
        self.secret = self.root / (scope + ".secret")
        self.lock = FileLock(str(self.root / (scope + ".lock")), timeout=1)
        self.requested = storage
        self.backend = None

    def select(self):
        existing = None
        if self.preference.exists():
            existing = json.loads(self.preference.read_text()).get("storage")
        self.storage = self.requested or existing or "keyring"
        if existing and self.requested and existing != self.requested:
            raise AtlasError("Run atlas logout before changing credential storage")
        if self.storage == "keyring":
            self.backend = secure_backend()
        elif self.storage == "plaintext":
            if os.name != "posix":
                raise AtlasError(
                    "Plaintext storage requires POSIX ownership/mode checks; configure an OS keyring on this platform"
                )
            info = self.root.lstat()
            if (
                self.root.is_symlink()
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise AtlasError(
                    "Plaintext storage requires a user-owned private directory (mode 0700)"
                )
        else:
            raise AtlasError(
                "Unknown credential storage; run atlas logout to clear its preference"
            )

    def _atomic(self, path, value):
        fd, temporary = tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def load(self):
        if self.storage == "keyring":
            try:
                raw = self.backend.get_password(SERVICE, self.scope)
            except Exception:
                raise AtlasError(
                    "Credential store could not be read; unlock it and retry"
                ) from None
        elif self.secret.exists():
            # Refuse symlinks, other owners, shared permissions and non-files.
            fd = os.open(self.secret, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077
                ):
                    raise AtlasError("Unsafe plaintext credential file permissions")
                raw = stream.read(65537)
        else:
            raw = None
        if not raw:
            return None
        if len(raw) > 65536:
            raise AtlasError(
                "Stored monitoring credential is invalid; run atlas logout"
            )
        value = json.loads(raw)
        if (
            not isinstance(value, dict)
            or value.get("version") != 1
            or not isinstance(value.get("cookie"), str)
            or not value["cookie"]
        ):
            raise AtlasError(
                "Stored monitoring credential is invalid; run atlas logout"
            )
        return value

    def save(self, record):
        if self.storage == "keyring":
            try:
                self.backend.set_password(SERVICE, self.scope, json.dumps(record))
            except Exception:
                raise AtlasError(
                    "Credential store could not save the session; no plaintext fallback was used"
                ) from None
        else:
            self._atomic(self.secret, record)
        self._atomic(self.preference, {"version": 1, "storage": self.storage})

    def delete(self):
        if self.storage == "keyring":
            try:
                if self.backend.get_password(SERVICE, self.scope) is not None:
                    self.backend.delete_password(SERVICE, self.scope)
            except Exception:
                raise AtlasError(
                    "Credential store could not delete the session; unlock it and retry"
                ) from None
        else:
            self.secret.unlink(missing_ok=True)
        self.preference.unlink(missing_ok=True)


def core_identity(core):
    """Read authenticated identity; never infer login from unverified JWT claims."""
    from slurm_atlas.backend.core import authenticated_username

    user = authenticated_username(core)
    configuration = core.get("/.well-known/configuration")
    credentials = core.dh.get_credentials_and_config()
    native_endpoint = credentials["DHCORE_ENDPOINT"]
    import slurm_atlas.common.config as config

    if config.remote_interface():
        selected = config.read()
        if selected.get("monitoring_core_origin"):
            endpoint = origin(selected["monitoring_core_origin"])
        else:
            # Native Atlas jobs reach Core through an internal HTTP service.
            # This identity value never changes Grafana's HTTPS-only transport.
            from urllib.parse import urlsplit

            parsed = urlsplit(native_endpoint)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
                or parsed.path not in ("", "/")
            ):
                raise AtlasError("Invalid native Core origin")
            endpoint = native_endpoint.rstrip("/")
    else:
        endpoint = origin(native_endpoint)
    tenant = configuration.get("k8s_namespace")
    if not isinstance(tenant, str) or not tenant:
        raise AtlasError("Core did not confirm the tenant namespace")
    return {
        "core_origin": endpoint,
        "profile": core.dh.get_current_profile(),
        "username": user,
        "tenant": tenant,
    }


def account_scope(core, monitoring_origin=MONITORING_ORIGIN):
    """Stable across Core token refresh, isolated across accounts and endpoints."""
    identity = core_identity(core)
    identity["monitoring_origin"] = origin(monitoring_origin)
    scope = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return identity, scope


def check_identity(client, identity, record=None):
    user = client.get("/api/user")
    if (
        not user.get("id")
        or user.get("isDisabled")
        or user.get("login") != identity["username"]
    ):
        raise AtlasError(
            "Cannot confirm the same Core/Grafana account from authenticated usernames. Session not saved; check the browser account or ask operators about identity mapping."
        )
    if record and record.get("grafana_id") != user["id"]:
        raise AtlasError("Grafana account changed; run atlas logout, then atlas login")
    return user["id"]


@contextmanager
def monitoring_session(
    core,
    *,
    interactive=False,
    storage=None,
    timeout=300,
    root=None,
    on_browser=None,
    cookie_source=None,
):
    """Reuse a session, renew rotated cookies, or log in once when permitted."""
    if timeout <= 0:
        raise AtlasError("Login timeout must be positive")
    import slurm_atlas.common.config as config

    if config.remote_interface():
        from slurm_atlas.monitoring.host_agent import session

        with session(core) as connected:
            yield connected
        return
    identity, scope = account_scope(core)
    store = SessionStore(scope, storage, root)
    from filelock import Timeout

    try:
        with store.lock:
            store.select()
            record = store.load()
            reused = bool(record)
            client = None
            try:
                if record:
                    if record.get("identity") != identity:
                        raise AtlasError(
                            "Stored monitoring identity does not match the current SDK account"
                        )
                    client = MonitoringSession(
                        identity["monitoring_origin"], record["cookie"]
                    )
                    try:
                        check_identity(client, identity, record)
                    except LoginRequired:
                        client.close()
                        client = None
                        reused = False
                if client is None:
                    if not interactive:
                        raise LoginRequired(
                            "Monitoring login required; run atlas login in an interactive terminal"
                        )
                    if store.storage == "plaintext":
                        print(
                            "Warning: explicitly selected plaintext credential storage; protect this machine and backups.",
                            file=sys.stderr,
                        )
                    if on_browser:
                        on_browser()
                    else:
                        print("Complete FBK sign-in in the browser.", file=sys.stderr)
                    try:
                        with redirect_stdout(sys.stderr):
                            cookie = (
                                cookie_source()
                                if cookie_source
                                else capture_cookie(
                                    identity["monitoring_origin"],
                                    timeout,
                                    diagnostics=False,
                                )
                            )
                    except ImportError:
                        raise AtlasError(
                            "Login dependencies are missing; reinstall slurm-atlas in its dedicated environment. See docs/guides/installation.md"
                        ) from None
                    client = MonitoringSession(identity["monitoring_origin"], cookie)
                    grafana_id = check_identity(client, identity)
                    record = {
                        "version": 1,
                        "identity": identity,
                        "grafana_id": grafana_id,
                        "cookie": client.cookie,
                    }
                    store.save(record)

                def save_rotation(cookie):
                    record["cookie"] = cookie
                    store.save(record)

                # Validation itself can rotate the saved credential.
                if record["cookie"] != client.cookie:
                    save_rotation(client.cookie)
                client.on_rotation = save_rotation
                client.storage = store.storage
                client.session_reused = reused
                yield client, identity
            finally:
                if client is not None:
                    client.close()
    except Timeout:
        raise AtlasError(
            "Another authentication operation is active for this account; retry when it finishes"
        ) from None


def login_command(args, core, progress=None):
    """Status never opens a browser; missing Core auth uses the official CLI."""
    from slurm_atlas.backend.context import scoped

    core = scoped(core)
    from digitalhub.utils.exceptions import UnauthorizedError

    if progress:
        progress("connecting")
    if args.timeout <= 0:
        raise AtlasError("Login timeout must be positive")
    try:
        core_identity(core)
    except UnauthorizedError:
        if args.status:
            return {"core": "login_required", "monitoring": "not_checked"}
        if args.no_browser or not sys.stdin.isatty():
            raise AtlasError(
                "Core login required; authenticate the current SDK profile with dhcli login"
            ) from None
        executable = shutil.which("dhcli")
        if not executable:
            raise AtlasError(
                "Core login required. Install the official DigitalHub CLI and authenticate the current SDK profile; the Python SDK has no browser-login API. See docs/guides/authentication.md"
            ) from None
        profile = core.dh.get_current_profile()
        expected_endpoint = origin(
            core.dh.get_credentials_and_config()["DHCORE_ENDPOINT"]
        )
        # Delegate OAuth/PKCE and persistence; never accept tokens on our argv.
        result = subprocess.run([executable, "--env", profile, "login"], check=False)
        if result.returncode:
            raise AtlasError("Official Core login failed")
        from digitalhub.stores.client.factory import client_factory
        from slurm_atlas.backend.core import Core

        client_factory.reset()
        core = Core()
        if (
            origin(core.dh.get_credentials_and_config()["DHCORE_ENDPOINT"])
            != expected_endpoint
            or core.dh.get_current_profile() != profile
        ):
            raise AtlasError(
                "Core endpoint/profile changed during official login; check SDK configuration before retrying"
            )
    if progress:
        progress("core")
    import slurm_atlas.common.config as config

    if not config.remote_interface():
        from slurm_atlas.monitoring.host_login import selected_host, login
        import copy

        host_name = getattr(args, "host", None) or selected_host(
            core, getattr(args, "project", None)
        )
        if host_name:
            combined = copy.copy(args)
            combined.host = host_name
            return login(combined, core, progress)
    elif getattr(args, "host", None):
        raise AtlasError("Run atlas login --host NAME on your local computer")
    try:
        with monitoring_session(
            core,
            interactive=not args.status and not args.no_browser and sys.stdin.isatty(),
            storage=args.storage,
            timeout=args.timeout,
            on_browser=(lambda: progress("browser")) if progress else None,
        ) as (client, identity):
            report = verify(client, identity["tenant"])
            return {
                "core": "authenticated",
                "monitoring": "authenticated",
                "account_match": "verified usernames",
                "storage": client.storage,
                "session_reused": bool(getattr(client, "session_reused", False)),
                **report,
            }
    except LoginRequired:
        if args.status:
            return {"core": "authenticated", "monitoring": "login_required"}
        raise


def logout_command(root=None):
    """Clear all our saved sessions offline, including for expired Core accounts."""
    import slurm_atlas.common.config as config

    if root is None and config.remote_interface():
        from slurm_atlas.monitoring.host_agent import rpc

        try:
            rpc({"action": "clear"})
        except LoginRequired:
            pass
        return {
            "monitoring": "Host credential cleared",
            "server_sessions": "not revoked",
            "core": "SDK credentials unchanged",
        }
    try:
        from platformdirs import user_config_path
        from filelock import Timeout
    except ImportError:
        raise AtlasError(
            "Login dependencies are missing; reinstall slurm-atlas in its dedicated environment"
        ) from None
    root = (
        Path(root)
        if root
        else user_config_path("slurm-atlas", appauthor=False) / "auth"
    )
    removed = 0
    if root.exists():
        for preference in root.glob("*.json"):
            scope = preference.stem
            if len(scope) != 64 or any(c not in "0123456789abcdef" for c in scope):
                continue
            store = SessionStore(scope, root=root)
            try:
                with store.lock:
                    store.select()
                    store.delete()
                    removed += 1
            except Timeout:
                raise AtlasError(
                    "Another authentication operation is active; retry when it finishes"
                ) from None
    return {
        "monitoring": "local credentials removed",
        "removed": removed,
        "server_sessions": "not revoked",
        "core": "SDK credentials unchanged",
    }
