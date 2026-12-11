"""HTTPS-only Grafana client shared by login and the standalone proof.

Browser state is temporary. The caller owns persistence of the narrowly scoped
Grafana credential through the rotation callback; no identity-provider state is
exported. Never log cookie values or raw authentication errors.
"""

import json
import math
import os
import re
import time
from urllib.parse import quote, urlsplit, urljoin

import requests

from slurm_atlas.common.errors import AtlasError


COOKIE_NAME = "grafana_session"
MAX_RESPONSE = 4 * 1024 * 1024


def origin(value):
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise AtlasError("Monitoring URL must be a plain HTTPS origin")
    return value.rstrip("/")


def cookie_issues(cookie, host):
    """Return fixed diagnostic labels, never cookie values or server text."""
    checks = {
        "domain differs from expected host": cookie.get("domain", "").lstrip(".")
        == host,
        "path is not root": cookie.get("path") == "/",
        "HttpOnly flag is missing": cookie.get("httpOnly") is True,
        "value is empty": bool(cookie.get("value")),
        "cookie has expired": (
            cookie.get("expires", -1) == -1 or cookie["expires"] > time.time()
        ),
    }
    return [reason for reason, passed in checks.items() if not passed]


def session_cookie(cookies, base):
    """Keep one host-scoped auth cookie; reject SSO/domain-wide state."""
    host = urlsplit(origin(base)).hostname
    matches = [
        cookie
        for cookie in cookies
        if cookie.get("name") == COOKIE_NAME and not cookie_issues(cookie, host)
    ]
    if len(matches) > 1:
        raise AtlasError("Ambiguous Grafana authentication cookies")
    return matches[0]["value"] if matches else None


def continue_fbk_sso(page, base):
    """Select the same-origin FBK provider, never interact with IdP challenges."""
    current, expected = urlsplit(page.url), urlsplit(origin(base))
    if (current.scheme, current.netloc, current.path.rstrip("/")) != (
        expected.scheme,
        expected.netloc,
        "/login",
    ):
        return False
    provider = page.get_by_role(
        "link", name=re.compile(r"^Sign in with FBK(?: account)?$")
    )
    if provider.count() != 1 or not provider.is_visible():
        return False
    href = provider.get_attribute("href")
    if not isinstance(href, str):
        return False
    destination = urlsplit(urljoin(base + "/", href))
    if (
        destination.scheme != "https"
        or destination.netloc != expected.netloc
        or destination.username
        or destination.password
        or not re.fullmatch(r"/login/[A-Za-z0-9_-]+", destination.path)
    ):
        raise AtlasError("Unexpected FBK provider destination; no link was followed")
    provider.click(timeout=5000)
    return True


def capture_cookie(base, timeout, *, diagnostics=True):
    return capture_cookies(base, timeout, diagnostics=diagnostics)[0]


def capture_cookies(base, timeout, *, count=1, diagnostics=True):
    """Use one ephemeral SSO context to create distinct Grafana sessions.

    Only Grafana cookies are returned. No IdP cookie is exported, browser
    profile is saved, or credential is persisted by this function.
    """
    if count not in (1, 2):
        raise AtlasError("Capture supports one local session or a local/host pair")
    if os.environ.get("DEBUG") or os.environ.get("PWDEBUG"):
        raise AtlasError("Disable browser debug logging before the login proof")
    from playwright.sync_api import sync_playwright

    from slurm_atlas.monitoring.browser import ensure_chromium

    with sync_playwright() as playwright:
        ensure_chromium(playwright.chromium)
        browser = playwright.chromium.launch(headless=False, chromium_sandbox=True)
        try:
            # A non-persistent context never loads the user's normal browser.
            context = browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
                service_workers="block",
            )
            # The deployed cookie lacks Secure: never let this browser send HTTP.
            context.route("http://**/*", lambda route: route.abort())
            values = []
            warned = False
            selected = None
            page = None
            deadline = time.monotonic() + timeout
            for _ in range(count):
                next_page = context.new_page()
                if selected is not None:
                    # Stop Grafana requests before deleting only its cookie.
                    # IdP state stays inside this same temporary browser so SSO
                    # can issue another independent Grafana session.
                    page.close()
                    context.clear_cookies(
                        name=COOKIE_NAME, domain=selected["domain"], path="/"
                    )
                page = next_page
                page.goto(base + "/login", wait_until="domcontentloaded", timeout=30000)
                previous_status = None
                provider_clicked = False
                while time.monotonic() < deadline:
                    cookies = context.cookies([base])
                    value = session_cookie(cookies, base)
                    if value:
                        selected = next(
                            c
                            for c in cookies
                            if c.get("name") == COOKIE_NAME and c.get("value") == value
                        )
                        if selected.get("secure") is not True and not warned:
                            warned = True
                            print(
                                "Warning: Grafana cookie lacks Secure; HTTP is blocked and the HTTP-client copy is Secure."
                                if diagnostics
                                else "Warning: Grafana's cookie needs extra transport protection. See docs/reference/security.md.",
                                flush=True,
                            )
                        if value in values:
                            raise AtlasError(
                                "Grafana reused a session; independent local/host sessions were not created"
                            )
                        values.append(value)
                        break
                    candidates = [c for c in cookies if c.get("name") == COOKIE_NAME]
                    reasons = sorted(
                        {
                            reason
                            for c in candidates
                            for reason in cookie_issues(c, urlsplit(base).hostname)
                        }
                    )
                    status = (
                        "Session cookie rejected: " + "; ".join(reasons)
                        if candidates
                        else "Waiting for grafana_session at the expected monitoring origin."
                    )
                    if diagnostics and status != previous_status:
                        print(status, flush=True)
                        previous_status = status
                    if values and not provider_clicked:
                        provider_clicked = continue_fbk_sso(page, base)
                    page.wait_for_timeout(250)
                else:
                    raise AtlasError("Login did not complete before the timeout")
            return tuple(values)
        finally:
            # Discard all temporary IdP/browser state before credential handoff.
            browser.close()


class LoginRequired(AtlasError):
    """The server rejected a monitoring session; browser login may be needed."""


class RotationRequired(LoginRequired):
    """A Grafana session rejection warrants one bounded renewal attempt."""


def response_json(response):
    """Bound success and authentication-error bodies; never log their contents."""
    body = bytearray()
    for chunk in response.iter_content(65536):
        body.extend(chunk)
        if len(body) > MAX_RESPONSE:
            raise AtlasError("Monitoring response exceeds proof limit")
    return json.loads(body)


class MonitoringSession:
    """HTTPS metric reads with bounded own-session renewal; no resource writes."""

    def __init__(self, base, cookie):
        self.base = origin(base)
        self.cookie = cookie
        self.on_rotation = None
        self.http = requests.Session()
        # Do not silently use netrc credentials, environment proxies or CA overrides.
        self.http.trust_env = False
        self.http.cookies.set(
            COOKIE_NAME, cookie, domain=urlsplit(base).hostname, path="/", secure=True
        )

    def get(self, path, **params):
        try:
            return self._request(path, params)
        except RotationRequired:
            # Follow Grafana 13's bounded browser recovery on a session 401.
            # Renew only our own credential, then retry the original read once.
            self._request("/api/user/auth-tokens/rotate", {}, rotate=True)
            return self._request(path, params)

    def _request(self, path, params, *, rotate=False):
        if rotate and path != "/api/user/auth-tokens/rotate":
            raise AtlasError("Only own-session rotation can use POST")
        if not path.startswith("/api/") or "?" in path or "#" in path or "\\" in path:
            raise AtlasError("Only relative monitoring API paths are allowed")
        if any(part in (".", "..") for part in path.split("/")):
            raise AtlasError("Invalid monitoring API path")
        request = self.http.post if rotate else self.http.get
        options = {"headers": {"Origin": self.base}} if rotate else {}
        with request(
            self.base + path,
            params=params,
            timeout=30,
            allow_redirects=False,
            stream=True,
            **options,
        ) as response:
            if response.status_code == 401:
                try:
                    error = response_json(response)
                except (ValueError, AtlasError):
                    error = {}
                # Atlas's Grafana 13.2.1 omits the structured rotation code in
                # its public 401 envelope. Its own renewal endpoint decides
                # whether the cookie is renewable; never retry a 403/revocation.
                generic_grafana_401 = (
                    isinstance(error, dict)
                    and isinstance(error.get("message"), str)
                    and set(error).issubset({"message", "traceID"})
                )
                if isinstance(error, dict) and (
                    error.get("messageId") == "session.token.rotate"
                    or generic_grafana_401
                ):
                    raise RotationRequired(
                        "Monitoring session needs renewal; run atlas login if recovery fails"
                    )
            if response.status_code in (401, 403):
                raise LoginRequired("Monitoring session rejected; run atlas login")
            if response.status_code != 200:
                raise AtlasError(
                    f"Monitoring request returned HTTP {response.status_code}"
                )
            # Grafana may rotate the session on any authenticated response.
            rotated = [
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain,
                    "path": c.path,
                    "secure": c.secure,
                    "httpOnly": c.has_nonstandard_attr("HttpOnly"),
                    "expires": c.expires if c.expires is not None else -1,
                }
                for c in getattr(response, "cookies", [])
                if c.name == COOKIE_NAME
            ]
            if rotated:
                value = session_cookie(rotated, self.base)
                if not value:
                    raise LoginRequired(
                        "Monitoring cookie was cleared or changed scope; run atlas login"
                    )
                self.cookie = value
            # Normalize even a server-issued non-Secure rotated cookie.
            self.http.cookies.clear()
            self.http.cookies.set(
                COOKIE_NAME,
                self.cookie,
                domain=urlsplit(self.base).hostname,
                path="/",
                secure=True,
            )
            if rotated and self.on_rotation:
                self.on_rotation(self.cookie)
            return response_json(response)

    def close(self):
        self.http.cookies.clear()
        self.cookie = None
        self.http.close()


def active_session_id(client):
    """Verify distinct server-side sessions, not merely different rotated cookies."""
    return session_id_from_tokens(client.get("/api/user/auth-tokens"))


def session_id_from_tokens(rows):
    """Validate the server's own-session marker before comparing session IDs."""
    if not isinstance(rows, list):
        raise AtlasError("Cannot verify independent Grafana sessions")
    active = [
        row.get("id")
        for row in rows
        if isinstance(row, dict)
        and row.get("isActive") is True
        and row.get("id") is not None
    ]
    if len(active) != 1:
        raise AtlasError("Cannot uniquely identify the current Grafana session")
    return active[0]


def discover_sources(client):
    """Use authenticated datasource metadata, never deployment-specific UIDs."""
    sources = [
        s for s in client.get("/api/datasources") if s.get("type") == "prometheus"
    ]
    tenant_sources = [s for s in sources if s.get("jsonData", {}).get("oauthPassThru")]
    global_sources = [
        s for s in sources if not s.get("jsonData", {}).get("oauthPassThru")
    ]
    if len(tenant_sources) != 1 or len(global_sources) != 1:
        raise AtlasError(
            "Cannot uniquely discover tenant and global Prometheus sources"
        )
    return tenant_sources[0]["uid"], global_sources[0]["uid"]


def instant_vector(client, datasource, expression, when=None):
    """Fetch one vector; leave numeric policy (for example +Inf quota) to callers."""
    params = {"query": expression}
    if when is not None:
        params["time"] = str(when)
    data = client.get(
        "/api/datasources/proxy/uid/" + quote(datasource, safe="") + "/api/v1/query",
        **params,
    )
    if (
        data.get("status") != "success"
        or data.get("data", {}).get("resultType") != "vector"
    ):
        raise AtlasError("Monitoring did not return a successful numeric vector")
    results = data["data"]["result"]
    if not isinstance(results, list):
        raise AtlasError("Monitoring vector has an invalid shape")
    return results


def vector(client, datasource, expression):
    results = instant_vector(client, datasource, expression)
    if not results or any(not math.isfinite(float(row["value"][1])) for row in results):
        raise AtlasError("Monitoring vector is empty or contains non-finite values")
    return len(results)


def verify(client, tenant):
    identity = client.get("/api/user")
    if not identity.get("id") or identity.get("isDisabled"):
        raise AtlasError("Monitoring user identity was not confirmed")
    tenant_source, global_source = discover_sources(client)
    tenant_query = (
        '{__name__=~"kueue_cluster_queue_(nominal_quota|borrowing_limit|resource_usage)",'
        "namespace=" + json.dumps(tenant) + ',resource="nvidia.com/gpu"}'
    )
    quota_count = vector(client, tenant_source, tenant_query)
    inventory_count = vector(
        client,
        global_source,
        'kube_node_status_allocatable{resource="nvidia_com_gpu"}',
    )
    return {
        "authenticated": True,
        "quota_samples": quota_count,
        "inventory_samples": inventory_count,
    }
