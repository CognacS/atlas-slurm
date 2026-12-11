"""One visible login workflow, with independent local and host sessions."""

from contextlib import contextmanager, nullcontext
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import slurm_atlas.monitoring.auth as auth
import slurm_atlas.monitoring.host_login as host_login
import slurm_atlas.monitoring.client as monitoring
from slurm_atlas.cli.auth_display import LoginDisplay
from slurm_atlas.cli.app import parser
from slurm_atlas.common.errors import AtlasError
from slurm_atlas.monitoring.client import LoginRequired
import test_commands

IDENTITY = {
    "username": "alice",
    "tenant": "unit",
    "core_origin": "https://core.example",
    "profile": "default",
}
BASE = "https://monitor.example"


def cookie(value):
    return {
        "name": "grafana_session",
        "value": value,
        "domain": "monitor.example",
        "path": "/",
        "httpOnly": True,
        "secure": True,
        "expires": -1,
    }


class CaptureTests(unittest.TestCase):
    def browser(self, cookies):
        pages = [Mock(), Mock()]
        context = Mock()
        context.new_page.side_effect = pages
        context.cookies.side_effect = cookies
        browser = Mock()
        browser.new_context.return_value = context
        engine = SimpleNamespace(
            chromium=SimpleNamespace(
                executable_path=__file__, launch=Mock(return_value=browser)
            )
        )
        fake = SimpleNamespace(sync_playwright=lambda: nullcontext(engine))
        return fake, browser, context, engine

    def test_pair_uses_one_browser_and_deletes_only_the_first_grafana_cookie(self):
        fake, browser, context, engine = self.browser(
            [[cookie("local")], [cookie("host")]]
        )
        with (
            patch.dict("sys.modules", {"playwright.sync_api": fake}),
            patch.dict("os.environ", {"DEBUG": "", "PWDEBUG": ""}),
        ):
            self.assertEqual(
                monitoring.capture_cookies(BASE, 10, count=2), ("local", "host")
            )
        engine.chromium.launch.assert_called_once()
        browser.new_context.assert_called_once()
        browser.close.assert_called_once()
        context.clear_cookies.assert_called_once_with(
            name="grafana_session", domain="monitor.example", path="/"
        )
        context.storage_state.assert_not_called()
        for call in context.cookies.call_args_list:
            self.assertEqual(call.args, ([BASE],))

    def test_second_session_selects_only_the_expected_fbk_provider(self):
        fake, browser, context, _ = self.browser(
            [[cookie("local")], [], [cookie("host")]]
        )
        # Use explicit pages so the normal polling loop can exercise the link.
        first, next_page = Mock(), Mock()
        next_page.url = BASE + "/login"
        provider = Mock()

        def by_role(role, *, name, **kwargs):
            self.assertEqual(role, "link")
            label = "Sign in with FBK account"
            matches = (
                bool(name.search(label)) if hasattr(name, "search") else name == label
            )
            provider.count.return_value = int(matches)
            return provider

        next_page.get_by_role.side_effect = by_role
        provider.count.return_value = 0
        provider.is_visible.return_value = True
        provider.get_attribute.return_value = "login/generic_oauth"
        context.new_page.side_effect = [first, next_page]
        with (
            patch.dict("sys.modules", {"playwright.sync_api": fake}),
            patch.dict("os.environ", {"DEBUG": "", "PWDEBUG": ""}),
        ):
            self.assertEqual(
                monitoring.capture_cookies(BASE, 10, count=2), ("local", "host")
            )
        provider.click.assert_called_once_with(timeout=5000)
        first.close.assert_called_once()
        browser.close.assert_called_once()

    def test_provider_helper_does_not_interact_with_identity_provider_pages(self):
        page = Mock(url="https://identity.example/login")
        self.assertFalse(monitoring.continue_fbk_sso(page, BASE))
        page.get_by_role.assert_not_called()

    def test_provider_helper_rejects_a_foreign_destination(self):
        page = Mock(url=BASE + "/login")
        provider = page.get_by_role.return_value
        provider.count.return_value = 1
        provider.is_visible.return_value = True
        provider.get_attribute.return_value = "https://unexpected.example/login/fbk"
        with self.assertRaises(AtlasError):
            monitoring.continue_fbk_sso(page, BASE)
        provider.click.assert_not_called()

    def test_duplicate_cookie_is_rejected_and_browser_closed(self):
        fake, browser, _, _ = self.browser([[cookie("same")], [cookie("same")]])
        with (
            patch.dict("sys.modules", {"playwright.sync_api": fake}),
            patch.dict("os.environ", {"DEBUG": "", "PWDEBUG": ""}),
        ):
            with self.assertRaisesRegex(AtlasError, "independent"):
                monitoring.capture_cookies(BASE, 10, count=2)
        browser.close.assert_called_once()


class Client:
    storage = "keyring"

    def __init__(self, value, session_id):
        self.cookie = value
        self.session_id = session_id
        self.closed = False

    def get(self, path):
        return [{"id": self.session_id, "isActive": True}]

    def close(self):
        self.closed = True


class CombinedTests(unittest.TestCase):
    def run_login(
        self,
        local_missing,
        host_missing,
        *,
        status=False,
        same_id=False,
        fail_host=False,
    ):
        calls, saved = [], []
        existing = Client("cached-local", 10)
        first = Client("new-local", 30)
        second = Client("new-host", 30 if same_id else 40)

        def remote(core, host, request):
            calls.append(request)
            if request["action"] == "get":
                return [{"id": 20, "isActive": True}]
            if request["action"] == "install":
                if fail_host:
                    raise AtlasError("SSH acknowledgement lost")
                return {"identity": IDENTITY}
            if sum(c["action"] == "status" for c in calls) == 1:
                return {"login_required": host_missing}
            return {"identity": IDENTITY}

        @contextmanager
        def local(core, **kwargs):
            if local_missing and not kwargs.get("interactive"):
                raise LoginRequired("missing")
            if kwargs.get("cookie_source"):
                saved.append(kwargs["cookie_source"]())
                yield first, IDENTITY
            else:
                yield existing, IDENTITY

        def validate(value, identity):
            return first if value == "new-local" else second

        args = parser().parse_args(
            ["login", "--host", "login", *(["--status"] if status else [])]
        )
        with (
            patch("slurm_atlas.common.config.remote_interface", return_value=False),
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch("slurm_atlas.monitoring.auth.monitoring_session", side_effect=local),
            patch(
                "slurm_atlas.monitoring.host_login.target",
                return_value=("project", "key", {"name": "login"}),
            ),
            patch("slurm_atlas.monitoring.host_login.remote_call", side_effect=remote),
            patch(
                "slurm_atlas.monitoring.host_login.verified_cookie",
                side_effect=validate,
            ),
            patch("slurm_atlas.monitoring.client.verify", return_value={}),
            patch(
                "slurm_atlas.monitoring.client.capture_cookies",
                return_value=("new-local", "new-host"),
            ) as pair,
            patch(
                "slurm_atlas.monitoring.client.capture_cookie",
                return_value="new-host" if host_missing else "new-local",
            ) as single,
            patch("sys.stdin.isatty", return_value=True),
        ):
            error = None
            try:
                result = host_login.login(args, SimpleNamespace())
            except AtlasError as exc:
                result, error = None, exc
        return SimpleNamespace(
            result=result,
            error=error,
            calls=calls,
            saved=saved,
            pair=pair,
            single=single,
            existing=existing,
        )

    def test_local_valid_host_missing_reuses_local_and_captures_host_only(self):
        run = self.run_login(False, True)
        self.assertIsNone(run.error)
        run.single.assert_called_once()
        run.pair.assert_not_called()
        self.assertEqual(run.saved, [])
        self.assertEqual(
            [r["cookie"] for r in run.calls if r["action"] == "install"], ["new-host"]
        )
        self.assertEqual(run.existing.cookie, "cached-local")

    def test_both_missing_use_one_pair_with_separate_destinations(self):
        run = self.run_login(True, True)
        self.assertIsNone(run.error)
        run.pair.assert_called_once()
        run.single.assert_not_called()
        self.assertEqual(run.saved, ["new-local"])
        self.assertEqual(
            [r["cookie"] for r in run.calls if r["action"] == "install"], ["new-host"]
        )

    def test_host_valid_local_missing_keeps_host_session(self):
        run = self.run_login(True, False)
        self.assertIsNone(run.error)
        run.single.assert_called_once()
        run.pair.assert_not_called()
        self.assertEqual(run.saved, ["new-local"])
        self.assertFalse(any(c["action"] == "install" for c in run.calls))

    def test_both_valid_or_status_never_open_a_browser(self):
        for local, host, status in (
            (False, False, False),
            (True, True, True),
            (False, True, True),
        ):
            with self.subTest(local=local, host=host, status=status):
                run = self.run_login(local, host, status=status)
                self.assertIsNone(run.error)
                run.single.assert_not_called()
                run.pair.assert_not_called()
                self.assertEqual(run.saved, [])
                self.assertEqual(
                    run.result["monitoring"],
                    "login_required" if local or host else "authenticated",
                )

    def test_rotated_cookies_from_same_server_session_are_not_saved(self):
        run = self.run_login(True, True, same_id=True)
        self.assertIn("independent", str(run.error))
        self.assertEqual(run.saved, [])
        self.assertFalse(any(c["action"] == "install" for c in run.calls))

    def test_partial_host_failure_preserves_successful_local_login(self):
        run = self.run_login(True, True, fail_host=True)
        self.assertEqual(run.saved, ["new-local"])
        self.assertIn("Local monitoring is connected", str(run.error))

    def test_status_distinguishes_local_and_host(self):
        output = io.StringIO()
        with patch("sys.stdout", output):
            LoginDisplay(status=True).render(
                {
                    "local_monitoring": "authenticated",
                    "monitoring": "login_required",
                    "host": "login",
                    "local_storage": "keyring",
                    "storage": "host_memory",
                }
            )
        self.assertRegex(output.getvalue(), r"Grafana \(local\)\s+Connected")
        self.assertRegex(output.getvalue(), r"Grafana \(host\)\s+Login required")


class DiscoveryTests(unittest.TestCase):
    def test_default_login_selects_only_owned_ready_host_in_current_workspace(self):
        fixture = test_commands.CommandTests(
            "test_queue_skips_forbidden_project_and_keeps_readable_jobs"
        )
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.s.catalogue.change(
            lambda s: s.setdefault("hosts", {}).update(
                {
                    "mine": {
                        "state": "READY",
                        "workspace": fixture.ws,
                        "owner": "alice@fbk.eu",
                    },
                    "other": {
                        "state": "READY",
                        "workspace": fixture.ws,
                        "owner": "bob@fbk.eu",
                    },
                    "different": {
                        "state": "READY",
                        "workspace": "different-workspace",
                        "owner": "alice@fbk.eu",
                    },
                }
            )
        )
        self.assertEqual(host_login.selected_host(fixture.core), "mine")
        args = parser().parse_args(["login", "--status"])
        with (
            patch("slurm_atlas.monitoring.auth.core_identity", return_value=IDENTITY),
            patch(
                "slurm_atlas.monitoring.host_login.login",
                return_value={"combined": True},
            ) as combined,
        ):
            self.assertEqual(auth.login_command(args, fixture.core), {"combined": True})
        self.assertEqual(combined.call_args.args[0].host, "mine")
