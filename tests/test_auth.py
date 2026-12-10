"""Credential persistence and login boundaries; no real keychain or browser use."""

import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import slurm_atlas.monitoring.auth as auth
import slurm_atlas.cli.app as cli
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import LoginRequired


class Keyring:
    def __init__(self):
        self.values = {}

    def get_password(self, service, scope):
        return self.values.get((service, scope))

    def set_password(self, service, scope, value):
        self.values[service, scope] = value

    def delete_password(self, service, scope):
        del self.values[service, scope]


def core(username="alice"):
    result = Mock()
    result.get.side_effect = (
        lambda path: {"username": username}
        if path == "/api/auth"
        else {"k8s_namespace": "tenant"}
    )
    result.dh.get_credentials_and_config.return_value = {
        "DHCORE_ENDPOINT": "https://core.example"
    }
    result.dh.get_current_profile.return_value = "default"
    return result


def client(login="alice", cookie="new-secret"):
    result = Mock(cookie=cookie, storage="keyring")
    result.get.return_value = {"id": 7, "login": login, "isDisabled": False}
    return result


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.keyring = Keyring()
        self.patch = patch.object(auth, "secure_backend", return_value=self.keyring)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_keyring_secret_never_written_into_metadata(self):
        store = auth.SessionStore("a" * 64, root=self.root)
        store.select()
        store.save({"version": 1, "cookie": "private-secret"})
        self.assertEqual(store.load()["cookie"], "private-secret")
        self.assertNotIn("private-secret", store.preference.read_text())
        self.assertFalse(store.secret.exists())
        self.assertEqual(auth.logout_command(self.root)["removed"], 1)
        self.assertFalse(self.keyring.values)

    @unittest.skipUnless(os.name == "posix", "POSIX plaintext file checks")
    def test_plaintext_is_explicit_private_and_remembered(self):
        store = auth.SessionStore("a" * 64, "plaintext", root=self.root)
        store.select()
        store.save({"version": 1, "cookie": "secret"})
        self.assertEqual(store.secret.stat().st_mode & 0o777, 0o600)
        other = auth.SessionStore("a" * 64, root=self.root)
        other.select()
        self.assertEqual(other.storage, "plaintext")
        self.assertEqual(other.load()["cookie"], "secret")
        store.secret.chmod(0o644)
        with self.assertRaises(AtlasError):
            other.load()

    @unittest.skipUnless(os.name == "posix", "POSIX plaintext file checks")
    def test_plaintext_rejects_shared_directory_and_symlink(self):
        self.root.chmod(0o755)
        store = auth.SessionStore("a" * 64, "plaintext", root=self.root)
        with self.assertRaises(AtlasError):
            store.select()
        self.root.chmod(0o700)
        store.select()
        target = self.root / "target"
        target.write_text('{"version": 1, "cookie": "secret"}')
        store.secret.symlink_to(target)
        with self.assertRaises(OSError):
            store.load()

    def test_backend_failure_never_falls_back_to_file(self):
        store = auth.SessionStore("a" * 64, root=self.root)
        store.select()
        self.keyring.set_password = Mock(side_effect=RuntimeError("private-secret"))
        with self.assertRaises(AtlasError) as error:
            store.save({"version": 1, "cookie": "private-secret"})
        self.assertNotIn("private-secret", str(error.exception))
        self.assertFalse(store.secret.exists())

    def test_switching_storage_requires_logout(self):
        store = auth.SessionStore("a" * 64, root=self.root)
        store.select()
        store.save({"version": 1, "cookie": "secret"})
        with self.assertRaises(AtlasError):
            auth.SessionStore("a" * 64, "plaintext", root=self.root).select()

    def test_no_insecure_third_party_keyring_is_accepted(self):
        self.patch.stop()
        with patch("keyring.get_keyring", return_value=Keyring()):
            with self.assertRaises(AtlasError):
                auth.secure_backend()
        self.patch.start()


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.keyring = Keyring()
        self.backend = patch.object(auth, "secure_backend", return_value=self.keyring)
        self.backend.start()
        self.addCleanup(self.backend.stop)
        self.core = core()
        discovery = patch(
            "slurm_atlas.monitoring.host_login.selected_host", return_value=None
        )
        discovery.start()
        self.addCleanup(discovery.stop)

    def session(self, **kwargs):
        return auth.monitoring_session(self.core, root=self.root, **kwargs)

    def test_missing_session_in_automation_does_not_open_browser(self):
        with patch.object(auth, "capture_cookie") as capture:
            with self.assertRaises(LoginRequired):
                with self.session():
                    pass
        capture.assert_not_called()

    def test_login_saves_only_after_matching_identity_and_reuses_without_browser(self):
        first = client()
        with (
            patch.object(auth, "capture_cookie", return_value="new-secret") as capture,
            patch.object(auth, "MonitoringSession", return_value=first),
        ):
            with self.session(interactive=True) as (active, identity):
                self.assertEqual(identity["username"], "alice")
                self.assertIs(active, first)
        first.close.assert_called_once()
        second = client()
        with (
            patch.object(auth, "capture_cookie") as capture_again,
            patch.object(auth, "MonitoringSession", return_value=second),
        ):
            with self.session() as (active, _):
                active.on_rotation("rotated-secret")
        capture.assert_called_once()
        capture_again.assert_not_called()
        self.assertIn("rotated-secret", next(iter(self.keyring.values.values())))
        for path in self.root.glob("*.json"):
            self.assertNotIn("secret", path.read_text())

    def test_preacquired_local_cookie_uses_normal_store_without_another_browser(self):
        source = Mock(return_value="local-only-session")
        active = client(cookie="local-only-session")
        with (
            patch.object(auth, "capture_cookie") as capture,
            patch.object(auth, "MonitoringSession", return_value=active),
        ):
            with self.session(interactive=True, cookie_source=source):
                pass
        source.assert_called_once()
        capture.assert_not_called()
        self.assertIn("local-only-session", next(iter(self.keyring.values.values())))

    def test_valid_local_session_never_consumes_a_new_cookie_source(self):
        with (
            patch.object(auth, "capture_cookie", return_value="existing"),
            patch.object(
                auth, "MonitoringSession", return_value=client(cookie="existing")
            ),
        ):
            with self.session(interactive=True):
                pass
        source = Mock(side_effect=AssertionError("must reuse local session"))
        with patch.object(
            auth, "MonitoringSession", return_value=client(cookie="existing")
        ):
            with self.session(interactive=True, cookie_source=source):
                pass
        source.assert_not_called()

    def test_account_mismatch_does_not_persist_and_closes_client(self):
        wrong = client(login="bob")
        with (
            patch.object(auth, "capture_cookie", return_value="secret"),
            patch.object(auth, "MonitoringSession", return_value=wrong),
        ):
            with self.assertRaises(AtlasError):
                with self.session(interactive=True):
                    pass
        self.assertFalse(self.keyring.values)
        wrong.close.assert_called_once()

    def test_rejected_cached_session_requires_login_without_retry_loop(self):
        with (
            patch.object(auth, "capture_cookie", return_value="secret"),
            patch.object(auth, "MonitoringSession", return_value=client()),
        ):
            with self.session(interactive=True):
                pass
        rejected = client()
        rejected.get.side_effect = LoginRequired("expired")
        with (
            patch.object(auth, "capture_cookie") as capture,
            patch.object(auth, "MonitoringSession", return_value=rejected),
        ):
            with self.assertRaises(LoginRequired):
                with self.session():
                    pass
        capture.assert_not_called()
        rejected.close.assert_called_once()

    def test_scope_is_stable_across_tokens_but_changes_across_accounts(self):
        _, first = auth.account_scope(self.core)
        self.core.dh.get_credentials_and_config.return_value["DHCORE_ACCESS_TOKEN"] = (
            "rotated"
        )
        self.assertEqual(first, auth.account_scope(self.core)[1])
        self.assertNotEqual(first, auth.account_scope(core("bob"))[1])

    def test_logout_works_offline_without_core(self):
        with (
            patch.object(auth, "logout_command", return_value={"removed": 0}) as logout,
            patch(
                "slurm_atlas.backend.core.Core",
                side_effect=AssertionError("Core must not be constructed"),
            ),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            self.assertEqual(cli.main(["logout"]), 0)
        logout.assert_called_once_with()

    def test_status_never_requests_interactive_browser_login(self):
        args = SimpleNamespace(status=True, no_browser=False, storage=None, timeout=300)
        with patch.object(
            auth, "monitoring_session", side_effect=LoginRequired("missing")
        ) as session:
            self.assertEqual(
                auth.login_command(args, self.core)["monitoring"], "login_required"
            )
        self.assertFalse(session.call_args.kwargs["interactive"])

    def test_official_core_login_is_delegated_for_current_profile(self):
        from digitalhub.utils.exceptions import UnauthorizedError
        from contextlib import contextmanager

        initial = core()
        initial.get.side_effect = UnauthorizedError()
        args = SimpleNamespace(status=True, no_browser=False, storage=None, timeout=300)
        # Status must never launch the official browser flow either.
        with patch.object(auth.subprocess, "run") as run:
            self.assertEqual(
                auth.login_command(args, initial),
                {"core": "login_required", "monitoring": "not_checked"},
            )
        run.assert_not_called()
        args.status = False

        @contextmanager
        def session(*args, **kwargs):
            yield client(), {"tenant": "tenant"}

        replacement = core()
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch.object(auth.shutil, "which", return_value="/trusted/dhcli"),
            patch.object(
                auth.subprocess, "run", return_value=SimpleNamespace(returncode=0)
            ) as run,
            patch("digitalhub.stores.client.factory.client_factory.reset"),
            patch("slurm_atlas.backend.core.Core", return_value=replacement),
            patch.object(auth, "monitoring_session", side_effect=session),
            patch.object(auth, "verify", return_value={"authenticated": True}),
        ):
            self.assertEqual(auth.login_command(args, initial)["core"], "authenticated")
        run.assert_called_once_with(
            ["/trusted/dhcli", "--env", "default", "login"], check=False
        )

    def test_network_failure_does_not_trigger_browser_authentication(self):
        broken = core()
        broken.get.side_effect = ConnectionError()
        args = SimpleNamespace(
            status=False, no_browser=False, storage=None, timeout=300
        )
        with patch.object(auth.subprocess, "run") as run:
            with self.assertRaises(ConnectionError):
                auth.login_command(args, broken)
        run.assert_not_called()

    def test_cli_parser_exposes_cross_platform_authentication_options(self):
        args = cli.parser().parse_args(
            ["login", "--storage", "plaintext", "--no-browser"]
        )
        self.assertEqual(args.storage, "plaintext")
        self.assertTrue(args.no_browser)
        self.assertFalse(args.status)
