"""Separate host sessions, private socket transport and identity binding."""

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import slurm_atlas.monitoring.auth as auth
import slurm_atlas.monitoring.host_login as host_login
import slurm_atlas.monitoring.host_agent as host_monitoring
from slurm_atlas.cli.app import parser
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import LoginRequired

IDENTITY = {
    "username": "alice",
    "tenant": "unit",
    "core_origin": "https://core.example",
    "profile": "default",
}


class FakeClient:
    def __init__(self, base, cookie):
        self.cookie = cookie
        self.closed = False
        self.storage = "keyring"
        self.session_reused = True

    def get(self, path, **params):
        if path == "/api/user/auth-tokens":
            return [
                {"id": 1 if self.cookie == "desktop-session" else 2, "isActive": True}
            ]
        if path == "/api/user":
            return {"id": 1, "login": "alice"}
        self.cookie = "rotated-in-memory"
        return {"status": "success", "data": {"result": []}}

    def close(self):
        self.closed = True
        self.cookie = None


class AgentTests(unittest.TestCase):
    def setUp(self):
        p = patch(
            "slurm_atlas.monitoring.auth.core_identity", return_value=dict(IDENTITY)
        )
        p.start()
        self.addCleanup(p.stop)
        p = patch("slurm_atlas.backend.core.Core")
        p.start()
        self.addCleanup(p.stop)
        self.agent = host_monitoring.Agent()
        p = patch("slurm_atlas.monitoring.host_agent.MonitoringSession", FakeClient)
        p.start()
        self.addCleanup(p.stop)

    def install(self, **overrides):
        return self.agent.dispatch(
            {
                "action": "install",
                "identity": IDENTITY,
                "cookie": "host-only",
                **overrides,
            }
        )

    def test_missing_session_and_clear_are_safe(self):
        with self.assertRaises(LoginRequired):
            self.agent.dispatch({"action": "status"})
        self.agent.dispatch({"action": "clear"})
        self.install()
        client = self.agent.client
        self.agent.dispatch({"action": "clear"})
        self.assertTrue(client.closed)
        self.assertIsNone(self.agent.client)

    def test_cookie_is_never_returned_and_rotation_stays_in_agent(self):
        self.assertNotIn("host-only", json.dumps(self.install()))
        result = self.agent.dispatch(
            {"action": "get", "path": "/api/datasources", "params": {}}
        )
        self.assertNotIn("host-only", json.dumps(result))
        self.assertEqual(self.agent.client.cookie, "rotated-in-memory")
        self.assertNotIn(
            "rotated", json.dumps(self.agent.dispatch({"action": "status"}))
        )

    def test_wrong_core_or_grafana_identity_does_not_replace_valid_session(self):
        self.install()
        original = self.agent.client
        for key in ("username", "tenant", "core_origin"):
            with self.subTest(key=key), self.assertRaises(AtlasError):
                self.install(identity={**IDENTITY, key: "other"})
            self.assertIs(self.agent.client, original)
        with patch(
            "slurm_atlas.monitoring.auth.check_identity",
            side_effect=AtlasError("different user"),
        ):
            with self.assertRaises(AtlasError):
                self.install()
        self.assertIs(self.agent.client, original)
        self.assertFalse(original.closed)

    def test_no_arbitrary_actions_or_credential_parameters(self):
        self.install()
        with self.assertRaises(AtlasError):
            self.agent.dispatch({"action": "post", "path": "/api/admin"})
        with self.assertRaises(AtlasError):
            self.agent.dispatch({"action": "get", "params": "not a mapping"})

    def test_real_private_socket_roundtrip_and_error_redaction(self):
        with tempfile.TemporaryDirectory(prefix="hm-", dir="/tmp") as temporary:
            path = Path(temporary) / "monitoring.sock"
            server = host_monitoring.AgentServer(path, self.agent)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch(
                    "slurm_atlas.monitoring.host_agent.location", return_value=path
                ):
                    with self.assertRaises(LoginRequired):
                        host_monitoring.rpc({"action": "status"})
                    host_monitoring.rpc(
                        {
                            "action": "install",
                            "identity": IDENTITY,
                            "cookie": "host-only",
                        }
                    )
                    self.assertEqual(
                        host_monitoring.rpc({"action": "status"})["identity"], IDENTITY
                    )
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    with patch.object(
                        self.agent,
                        "dispatch",
                        side_effect=RuntimeError("SECRET-cookie"),
                    ):
                        with self.assertRaises(AtlasError) as error:
                            host_monitoring.rpc({"action": "status"})
                        self.assertNotIn("SECRET", str(error.exception))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


class BridgeTests(unittest.TestCase):
    def local_session(self, *args, **kwargs):
        from contextlib import contextmanager

        @contextmanager
        def connected():
            yield FakeClient("https://monitor.example", "desktop-session"), IDENTITY

        return connected()

    def args(self, *values):
        return parser().parse_args(["login", "--host", "login", *values])

    def test_status_never_copies_local_cookie_or_opens_browser(self):
        with (
            patch(
                "slurm_atlas.monitoring.auth.monitoring_session",
                side_effect=self.local_session,
            ),
            patch("slurm_atlas.monitoring.client.verify", return_value={}),
            patch("slurm_atlas.common.config.remote_interface", return_value=False),
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch(
                "slurm_atlas.monitoring.host_login.target",
                return_value=("project", "key", {"name": "login"}),
            ),
            patch(
                "slurm_atlas.monitoring.host_login.remote_call",
                return_value={"login_required": True},
            ),
            patch("slurm_atlas.monitoring.client.capture_cookie") as capture,
            patch("slurm_atlas.monitoring.auth.SessionStore") as store,
        ):
            result = host_login.login(self.args("--status"), SimpleNamespace())
        self.assertEqual(result["monitoring"], "login_required")
        capture.assert_not_called()
        store.assert_not_called()

    def test_install_uses_fresh_browser_cookie_without_loading_desktop_store(self):
        requests = []

        def remote(core, host, request):
            requests.append(request)
            if len(requests) == 1:
                return {"login_required": True}
            return {"identity": IDENTITY}

        with (
            patch(
                "slurm_atlas.monitoring.auth.monitoring_session",
                side_effect=self.local_session,
            ),
            patch("slurm_atlas.monitoring.client.verify", return_value={}),
            patch("slurm_atlas.common.config.remote_interface", return_value=False),
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch(
                "slurm_atlas.monitoring.host_login.target",
                return_value=("project", "key", {"name": "login"}),
            ),
            patch("slurm_atlas.monitoring.host_login.remote_call", side_effect=remote),
            patch(
                "slurm_atlas.monitoring.client.capture_cookie",
                return_value="fresh-browser-session",
            ) as capture,
            patch("slurm_atlas.monitoring.client.MonitoringSession", FakeClient),
            patch("slurm_atlas.monitoring.client.verify", return_value={}),
            patch("sys.stdin.isatty", return_value=True),
            patch("slurm_atlas.monitoring.auth.SessionStore") as store,
        ):
            result = host_login.login(self.args(), SimpleNamespace())
        self.assertEqual(requests[1]["cookie"], "fresh-browser-session")
        self.assertEqual(result["storage"], "host_memory")
        capture.assert_called_once()
        store.assert_not_called()
        self.assertNotIn("cookie", result)

    def test_remote_monitoring_does_not_create_persistent_session_store(self):
        with (
            patch("slurm_atlas.common.config.remote_interface", return_value=True),
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch(
                "slurm_atlas.monitoring.host_agent.rpc",
                return_value={"identity": IDENTITY},
            ),
            patch("slurm_atlas.monitoring.auth.SessionStore") as store,
        ):
            with auth.monitoring_session(SimpleNamespace()) as (client, identity):
                self.assertIsInstance(client, host_monitoring.RemoteClient)
                self.assertEqual(identity, IDENTITY)
        store.assert_not_called()

    def test_remote_session_rejects_agent_from_another_identity(self):
        with (
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch(
                "slurm_atlas.monitoring.host_agent.rpc",
                return_value={"identity": {**IDENTITY, "tenant": "other"}},
            ),
        ):
            with self.assertRaises(AtlasError):
                with host_monitoring.session(SimpleNamespace()):
                    pass

    def test_private_socket_cannot_live_in_shared_configuration_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            parent.chmod(0o755)
            with patch(
                "slurm_atlas.common.config.locate", return_value=parent / "session.json"
            ):
                with self.assertRaises(AtlasError):
                    host_monitoring.location()

    def test_ssh_transfer_keeps_credential_out_of_argv(self):
        from contextlib import contextmanager

        @contextmanager
        def tunnel(*args):
            yield 12345

        completed = SimpleNamespace(
            returncode=0, stdout=b'{"result": {"identity": {}}}'
        )
        with (
            patch("slurm_atlas.ssh.transport.proxy_tunnel", tunnel),
            patch(
                "slurm_atlas.hosts.sessions.connection_files",
                return_value=(["ssh", "-F", "private-config"], "host"),
            ),
            patch(
                "slurm_atlas.hosts.control.subprocess.run", return_value=completed
            ) as execute,
        ):
            host_login.remote_call(
                SimpleNamespace(),
                ("project", "key", {"native_id": "native"}),
                {"action": "install", "cookie": "sensitive-test-session"},
            )
        args, kwargs = execute.call_args
        self.assertNotIn("sensitive-test-session", " ".join(args[0]))
        self.assertIn(b"sensitive-test-session", kwargs["input"])
        self.assertNotIn("sensitive-test-session", repr(kwargs.get("env", {})))

    def test_native_http_core_identity_does_not_weaken_local_https_rule(self):
        core = SimpleNamespace(
            get=lambda path: {"username": "alice"}
            if path == "/api/auth"
            else {"k8s_namespace": "unit"},
            dh=SimpleNamespace(
                get_credentials_and_config=lambda: {
                    "DHCORE_ENDPOINT": "http://native-core:8080"
                },
                get_current_profile=lambda: "native",
            ),
        )
        with patch("slurm_atlas.common.config.remote_interface", return_value=False):
            with self.assertRaises(AtlasError):
                auth.core_identity(core)
        with (
            patch("slurm_atlas.common.config.remote_interface", return_value=True),
            patch(
                "slurm_atlas.common.config.read",
                return_value={
                    "remote_host": "key",
                    "monitoring_core_origin": "https://core.example",
                },
            ),
        ):
            self.assertEqual(
                auth.core_identity(core)["core_origin"], "https://core.example"
            )

    def test_noninteractive_login_does_not_start_browser(self):
        with (
            patch(
                "slurm_atlas.monitoring.auth.monitoring_session",
                side_effect=self.local_session,
            ),
            patch("slurm_atlas.monitoring.client.verify", return_value={}),
            patch("slurm_atlas.common.config.remote_interface", return_value=False),
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch(
                "slurm_atlas.monitoring.host_login.target",
                return_value=("project", "key", {"name": "login"}),
            ),
            patch(
                "slurm_atlas.monitoring.host_login.remote_call",
                return_value={"login_required": True},
            ),
            patch("sys.stdin.isatty", return_value=False),
            patch("slurm_atlas.monitoring.client.capture_cookie") as capture,
        ):
            with self.assertRaisesRegex(AtlasError, "local terminal"):
                host_login.login(self.args(), SimpleNamespace())
        capture.assert_not_called()
