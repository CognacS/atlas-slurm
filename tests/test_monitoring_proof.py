"""Security boundaries for the separate, non-persistent login proof."""

from contextlib import nullcontext
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from slurm_atlas.common.errors import AtlasError

import slurm_atlas.monitoring.client as proof

BASE = "https://monitor.example"


def cookie(**changes):
    return {
        "name": "grafana_session",
        "value": "secret-placeholder",
        "domain": "monitor.example",
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "expires": -1,
        **changes,
    }


class CookieBoundaryTests(unittest.TestCase):
    def test_selects_only_grafana_cookie_and_not_identity_provider_state(self):
        cookies = [
            cookie(name="fbk_sso", domain="identity.example"),
            cookie(name="grafana_session_expiry"),
            cookie(domain=".example"),
            cookie(),
        ]
        self.assertEqual(proof.session_cookie(cookies, BASE), "secret-placeholder")

    def test_rejects_nonhttponly_expired_or_ambiguous_credentials(self):
        for changes in (
            {"httpOnly": False},
            {"expires": 1},
            {"path": "/other"},
        ):
            self.assertIsNone(proof.session_cookie([cookie(**changes)], BASE))
        with self.assertRaises(AtlasError) as error:
            proof.session_cookie([cookie(), cookie()], BASE)
        self.assertNotIn("secret-placeholder", str(error.exception))

    def test_cookie_diagnostics_explain_rejection_without_exposing_values(self):
        reasons = proof.cookie_issues(
            cookie(secure=False, httpOnly=False), "monitor.example"
        )
        self.assertEqual(reasons, ["HttpOnly flag is missing"])
        self.assertNotIn("secret-placeholder", str(reasons))
        self.assertEqual(proof.cookie_issues(cookie(), "monitor.example"), [])

    def test_origin_requires_https_without_embedded_credentials_or_paths(self):
        for value in (
            "http://monitor.example",
            "https://user:pass@monitor.example",
            BASE + "/other",
            BASE + "?token=secret",
            BASE + "#fragment",
        ):
            with self.assertRaises(AtlasError):
                proof.origin(value)
        self.assertEqual(proof.origin(BASE + "/"), BASE)

    def test_browser_is_closed_before_cookie_handoff(self):
        page = Mock()
        context = Mock()
        context.new_page.return_value = page
        context.cookies.return_value = [cookie()]
        browser = Mock()
        browser.new_context.return_value = context
        playwright = SimpleNamespace(
            chromium=SimpleNamespace(
                executable_path=__file__, launch=Mock(return_value=browser)
            )
        )
        fake = SimpleNamespace(sync_playwright=lambda: nullcontext(playwright))
        with (
            patch.dict("sys.modules", {"playwright.sync_api": fake}),
            patch.dict("os.environ", {"DEBUG": "", "PWDEBUG": ""}),
        ):
            value = proof.capture_cookie(BASE, 10)
        self.assertEqual(value, "secret-placeholder")
        browser.close.assert_called_once()
        playwright.chromium.launch.assert_called_once_with(
            headless=False, chromium_sandbox=True
        )
        browser.new_context.assert_called_once_with(
            accept_downloads=False, ignore_https_errors=False, service_workers="block"
        )
        context.storage_state.assert_not_called()

    def test_missing_secure_flag_uses_https_handoff_and_warns_without_secret(self):
        page = Mock()
        context = Mock()
        context.new_page.return_value = page
        context.cookies.return_value = [cookie(secure=False)]
        browser = Mock()
        browser.new_context.return_value = context
        playwright = SimpleNamespace(
            chromium=SimpleNamespace(
                executable_path=__file__, launch=Mock(return_value=browser)
            )
        )
        fake = SimpleNamespace(sync_playwright=lambda: nullcontext(playwright))
        with (
            patch.dict("sys.modules", {"playwright.sync_api": fake}),
            patch.dict("os.environ", {"DEBUG": "", "PWDEBUG": ""}),
            patch("builtins.print") as output,
        ):
            value = proof.capture_cookie(BASE, 10)
        context.route.assert_called_once()
        pattern, handler = context.route.call_args.args
        self.assertEqual(pattern, "http://**/*")
        route = Mock()
        handler(route)
        route.abort.assert_called_once_with()
        self.assertIn("lacks Secure", str(output.call_args))
        self.assertNotIn("secret-placeholder", str(output.call_args))
        browser.close.assert_called_once()
        client = proof.MonitoringSession(BASE, value)
        try:
            self.assertTrue(all(c.secure for c in client.http.cookies))
        finally:
            client.close()

    def test_debug_logging_is_rejected_before_credentials_are_observed(self):
        with patch.dict("os.environ", {"DEBUG": "pw:protocol"}):
            with self.assertRaises(AtlasError):
                proof.capture_cookie(BASE, 10)


class Response:
    def __init__(self, value=None, status=200, chunks=None):
        self.status_code = status
        self.chunks = chunks if chunks is not None else [json.dumps(value).encode()]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        return iter(self.chunks)


class HTTPBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.client = proof.MonitoringSession(BASE, "secret-placeholder")
        self.addCleanup(self.client.close)

    def test_request_stays_on_origin_without_redirects_or_env_credentials(self):
        with patch.object(
            self.client.http, "get", return_value=Response({"id": 1})
        ) as get:
            self.assertEqual(self.client.get("/api/user"), {"id": 1})
        self.assertFalse(self.client.http.trust_env)
        self.assertEqual(get.call_args.args[0], BASE + "/api/user")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(list(self.client.http.cookies.keys()), ["grafana_session"])
        self.assertNotIn("Authorization", self.client.http.headers)

    def test_redirect_is_a_failure_and_secret_is_not_in_error(self):
        with patch.object(self.client.http, "get", return_value=Response(status=302)):
            with self.assertRaises(AtlasError) as error:
                self.client.get("/api/user")
        self.assertNotIn("secret-placeholder", str(error.exception))

    def test_rejects_external_and_traversal_paths_without_network(self):
        with patch.object(self.client.http, "get") as get:
            for path in (
                "https://evil.example/api/user",
                "//evil.example/api/user",
                "/api/../login",
                "/api/user?token=x",
            ):
                with self.assertRaises(AtlasError):
                    self.client.get(path)
            get.assert_not_called()

    def test_response_size_is_bounded(self):
        with patch.object(
            self.client.http, "get", return_value=Response(chunks=[b"12345"])
        ):
            with patch.object(proof, "MAX_RESPONSE", 4):
                with self.assertRaises(AtlasError):
                    self.client.get("/api/user")

    def test_rotated_cookie_is_hardened_and_persisted_before_return(self):
        from requests.cookies import create_cookie

        response = Response({"id": 1})
        response.cookies = [
            create_cookie(
                "grafana_session",
                "rotated",
                domain="monitor.example",
                path="/",
                secure=False,
                rest={"HttpOnly": None},
            )
        ]
        self.client.on_rotation = Mock()
        with patch.object(self.client.http, "get", return_value=response):
            self.client.get("/api/user")
        self.client.on_rotation.assert_called_once_with("rotated")
        self.assertEqual(self.client.cookie, "rotated")
        self.assertTrue(all(c.secure for c in self.client.http.cookies))
        self.assertEqual(len(self.client.http.cookies), 1)

    def test_cleared_or_cross_domain_rotated_cookie_requires_new_login(self):
        from requests.cookies import create_cookie

        for changes in ({"expires": 1}, {"domain": ".example"}, {"rest": {}}):
            response = Response({"id": 1})
            attributes = {
                "domain": "monitor.example",
                "path": "/",
                "rest": {"HttpOnly": None},
                **changes,
            }
            response.cookies = [
                create_cookie("grafana_session", "rotated", **attributes)
            ]
            self.client.on_rotation = Mock()
            with patch.object(self.client.http, "get", return_value=response):
                with self.assertRaises(proof.LoginRequired):
                    self.client.get("/api/user")
            self.client.on_rotation.assert_not_called()

    def test_rotation_required_renews_own_session_then_retries_read_once(self):
        from requests.cookies import create_cookie

        rotated = Response({})
        rotated.cookies = [
            create_cookie(
                "grafana_session",
                "renewed-secret",
                domain="monitor.example",
                path="/",
                rest={"HttpOnly": None},
            )
        ]
        events = []
        responses = iter(
            [
                Response({"messageId": "session.token.rotate"}, status=401),
                Response({"id": 1}),
            ]
        )

        def read(*args, **kwargs):
            events.append("read")
            return next(responses)

        self.client.on_rotation = lambda value: events.append("saved")
        with (
            patch.object(self.client.http, "get", side_effect=read),
            patch.object(self.client.http, "post", return_value=rotated) as post,
        ):
            self.assertEqual(self.client.get("/api/user"), {"id": 1})
        self.assertEqual(events, ["read", "saved", "read"])
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], BASE + "/api/user/auth-tokens/rotate")
        self.assertEqual(post.call_args.kwargs["headers"], {"Origin": BASE})
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.client.cookie, "renewed-secret")
        self.assertTrue(all(c.secure for c in self.client.http.cookies))

    def test_deployed_generic_401_uses_the_same_bounded_recovery(self):
        responses = [
            Response(
                {"message": "Unauthorized", "traceID": "private-trace"}, status=401
            ),
            Response({"id": 1}),
        ]
        with (
            patch.object(self.client.http, "get", side_effect=responses) as get,
            patch.object(self.client.http, "post", return_value=Response({})) as post,
        ):
            self.assertEqual(self.client.get("/api/user"), {"id": 1})
        self.assertEqual(get.call_count, 2)
        post.assert_called_once()

    def test_rotation_is_not_attempted_for_revocation_plain_401_or_permissions(self):
        for response in (
            Response({"error": {"id": "ERR_TOKEN_REVOKED"}}, status=401),
            Response({}, status=401),
            Response({"messageId": "session.token.rotate"}, status=403),
            Response(status=401, chunks=[b"not JSON"]),
        ):
            with (
                patch.object(self.client.http, "get", return_value=response),
                patch.object(self.client.http, "post") as post,
            ):
                with self.assertRaises(proof.LoginRequired):
                    self.client.get("/api/user")
            post.assert_not_called()

    def test_second_rotation_request_cannot_create_a_retry_loop(self):
        with (
            patch.object(
                self.client.http,
                "get",
                return_value=Response(
                    {"messageId": "session.token.rotate"}, status=401
                ),
            ) as get,
            patch.object(self.client.http, "post", return_value=Response({})) as post,
        ):
            with self.assertRaises(proof.LoginRequired):
                self.client.get("/api/user")
        self.assertEqual(get.call_count, 2)
        post.assert_called_once()

    def test_rotation_cannot_redirect_or_retry_after_storage_failure(self):
        from requests.cookies import create_cookie

        initial = Response({"messageId": "session.token.rotate"}, status=401)
        with (
            patch.object(self.client.http, "get", return_value=initial) as get,
            patch.object(self.client.http, "post", return_value=Response(status=302)),
        ):
            with self.assertRaises(AtlasError):
                self.client.get("/api/user")
        get.assert_called_once()
        rotated = Response({})
        rotated.cookies = [
            create_cookie(
                "grafana_session",
                "new-secret",
                domain="monitor.example",
                path="/",
                rest={"HttpOnly": None},
            )
        ]
        self.client.on_rotation = Mock(
            side_effect=AtlasError("Credential storage unavailable")
        )
        with (
            patch.object(self.client.http, "get", return_value=initial) as get,
            patch.object(self.client.http, "post", return_value=rotated),
        ):
            with self.assertRaises(AtlasError):
                self.client.get("/api/user")
        get.assert_called_once()

    def test_close_clears_session_cookie(self):
        self.client.close()
        self.assertFalse(self.client.http.cookies)

    def test_empty_and_nonfinite_vectors_do_not_claim_success(self):
        for results in ([], [{"value": [1, "+Inf"]}]):
            client = SimpleNamespace(
                get=lambda *args, **kwargs: {
                    "status": "success",
                    "data": {"resultType": "vector", "result": results},
                }
            )
            with self.assertRaises(AtlasError):
                proof.vector(client, "source", "metric")

    def test_query_sources_are_discovered_not_hard_coded(self):
        responses = [
            {"id": 1},
            [
                {
                    "uid": "tenant-new",
                    "type": "prometheus",
                    "jsonData": {"oauthPassThru": True},
                },
                {"uid": "global-new", "type": "prometheus"},
            ],
            {
                "status": "success",
                "data": {"resultType": "vector", "result": [{"value": [1, "8"]}]},
            },
            {
                "status": "success",
                "data": {"resultType": "vector", "result": [{"value": [1, "4"]}]},
            },
        ]
        client = SimpleNamespace(get=Mock(side_effect=responses))
        report = proof.verify(client, 'tenant"value')
        self.assertTrue(report["authenticated"])
        self.assertIn("tenant-new", client.get.call_args_list[2].args[0])
        self.assertIn(
            'namespace="tenant\\"value"', client.get.call_args_list[2].kwargs["query"]
        )
        self.assertIn("global-new", client.get.call_args_list[3].args[0])
