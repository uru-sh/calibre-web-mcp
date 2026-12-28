"""The HTTP session with Calibre-Web's JSON API (/api/v1): authentication, cookies and CSRF.

Every write must carry a CSRF token, and that token is only valid with the
session cookie it was issued in, also when a header does the login. So this
keeps one cookie jar, takes the token from GET /auth/csrf, sends it as
X-CSRFToken, and on a CSRF refusal fetches a fresh one and retries exactly
once. No Origin or Referer is sent: the API refuses a write from a foreign
one, and accepts one without.

Cookies are kept by hand rather than by httpx's jar: Calibre-Web marks its
session cookie Secure when "use HTTPS" or OAuth is configured, and a
standard jar would then never send it back over the plain-HTTP URL a
server usually reaches Calibre-Web on, which breaks every write.

Two ways to log in (config.py). Either way 401 means "not signed in":
- header: every request carries the reverse-proxy header naming the user;
  Calibre-Web logs that user in per request.
- form: one POST to /auth/login, then the session cookie. The login is
  rate-limited per username (3/minute, 40/day), and running into that locks
  the person out of the web UI too, so a failed login is not retried for a
  minute, then two, doubling up to an hour.
"""

from __future__ import annotations

import asyncio
import http.cookiejar
import time
from collections.abc import Callable, Mapping
from http.cookies import CookieError, SimpleCookie
from typing import Any

import httpx

from . import __version__
from .config import FormAuth, HeaderAuth, Settings
from .errors import AuthFailed, CalibreError, NotFound, Unavailable, UpstreamError, upstream_text

API = "/api/v1"
LOGIN_BACKOFF_MIN = 60.0
LOGIN_BACKOFF_MAX = 3600.0
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def refusal(doc: Any) -> tuple[str, str | None]:
    """(code, message) of the API's {"error": {"code", "message"}}."""
    err = doc.get("error") if isinstance(doc, dict) else None
    if not isinstance(err, dict):
        return "", None
    return str(err.get("code") or ""), str(err.get("message") or "") or None


def is_csrf_failure(resp: httpx.Response) -> bool:
    # The CSRF check runs before the API and answers Calibre-Web's HTML error
    # page; every 400 of the API itself is JSON.
    return resp.status_code == 400 and "json" not in resp.headers.get("content-type", "")


class _NoCookies(http.cookiejar.CookiePolicy):
    """httpx's own jar stays empty: cookies are kept in CalibreWeb."""

    netscape = True
    rfc2965 = False
    hide_cookie2 = False

    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False

    def return_ok(self, cookie: Any, request: Any) -> bool:
        return False

    def domain_return_ok(self, domain: str, request: Any) -> bool:
        return False

    def path_return_ok(self, path: str, request: Any) -> bool:
        return False


class CalibreWeb:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base = settings.url
        self.auth = settings.auth
        self.user = settings.auth.user
        self._client = httpx.AsyncClient(
            timeout=TIMEOUT,
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": f"calibre-web-mcp/{__version__}"},
        )
        self._client.cookies.jar.set_policy(_NoCookies())
        self._cookies: dict[str, str] = {}
        self._csrf: str | None = None
        # Counts the logins done, so requests that lost the same session log in again once, not once each.
        self._logins = 0
        self._logged_in = False
        self._login_lock = asyncio.Lock()
        self._clock = clock
        self._backoff = 0.0
        self._next_login = 0.0

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---- wire -------------------------------------------------------------

    def _absorb(self, resp: httpx.Response) -> None:
        for raw in resp.headers.get_list("set-cookie"):
            jar: SimpleCookie = SimpleCookie()
            try:
                jar.load(raw)
            except CookieError:
                continue
            for name, morsel in jar.items():
                if morsel["max-age"] == "0" or not morsel.value:
                    self._cookies.pop(name, None)
                else:
                    self._cookies[name] = morsel.value

    async def _send(
        self, method: str, path: str, params: Mapping[str, Any] | None = None, body: Any = None, token: str | None = None
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if isinstance(self.auth, HeaderAuth):
            headers[self.auth.header] = self.auth.user
        if self._cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        if token:
            headers["X-CSRFToken"] = token
        try:
            resp = await self._client.request(method, self.base + API + path, params=params, json=body, headers=headers)
        except httpx.TimeoutException:
            detail = {"outcome": "unknown"} if method != "GET" else {}
            raise Unavailable("Calibre-Web did not answer in time", **detail) from None
        except httpx.TransportError as exc:
            raise Unavailable(f"cannot reach Calibre-Web ({type(exc).__name__})") from None
        self._absorb(resp)
        if resp.status_code >= 500:
            raise Unavailable(f"Calibre-Web answered HTTP {resp.status_code}")
        return resp

    @staticmethod
    def _document(resp: httpx.Response, path: str) -> dict[str, Any]:
        if resp.status_code == 204:
            return {}
        try:
            doc = resp.json()
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            raise UpstreamError(
                f"{API}{path} did not answer as Calibre-Web-Automated v5's API does (HTTP {resp.status_code}): "
                "this server needs v5.0.0 or newer"
            )
        return doc

    # ---- login ------------------------------------------------------------

    async def _ensure_login(self) -> None:
        if not isinstance(self.auth, FormAuth) or self._logged_in:
            return
        async with self._login_lock:
            if self._logged_in:
                return
            now = self._clock()
            if now < self._next_login:
                raise AuthFailed(
                    "the last login to Calibre-Web failed; not retrying yet, to stay under its login rate limit",
                    retry_after_seconds=int(self._next_login - now) + 1,
                )
            self._csrf = None
            token = await self._csrf_token()
            try:
                await self._login(self.auth, token)
            except (AuthFailed, Unavailable):
                # A refused login, or one sent without a clear answer, may
                # have counted against the per-user limit.
                self._backoff = min(max(LOGIN_BACKOFF_MIN, self._backoff * 2), LOGIN_BACKOFF_MAX)
                self._next_login = self._clock() + self._backoff
                raise
            finally:
                # The token belonged to the session before the login.
                self._csrf = None
            self._backoff = 0.0
            self._next_login = 0.0
            self._logins += 1
            self._logged_in = True

    async def _login(self, auth: FormAuth, token: str) -> None:
        body = {"username": auth.user, "password": auth.password, "remember": True}
        resp = await self._send("POST", "/auth/login", body=body, token=token)
        if resp.status_code == 200:
            return
        if is_csrf_failure(resp):
            raise AuthFailed("Calibre-Web refused the login's CSRF token")
        if resp.status_code == 429:
            raise AuthFailed("Calibre-Web is rate-limiting logins for this user")
        code, reason = refusal(self._document(resp, "/auth/login"))
        if code == "standard_login_disabled":
            raise AuthFailed("Calibre-Web's standard login is disabled: use CALIBRE_WEB_AUTH_MODE=header")
        raise AuthFailed(
            f"Calibre-Web refused the login for CALIBRE_WEB_USER (HTTP {resp.status_code})", **upstream_text(reason=reason)
        )

    def _auth_failed(self) -> AuthFailed:
        if isinstance(self.auth, HeaderAuth):
            return AuthFailed(
                f"Calibre-Web did not log in the user named by the {self.auth.header} header: check that reverse "
                "proxy authentication is on, with this header name, and that the user exists"
            )
        return AuthFailed("Calibre-Web did not accept the session it had just opened")

    async def _csrf_token(self) -> str:
        if self._csrf is None:
            resp = await self._send("GET", "/auth/csrf")
            token = self._document(resp, "/auth/csrf").get("csrf_token")
            if not isinstance(token, str) or not token:
                raise UpstreamError(f"Calibre-Web gave no CSRF token (HTTP {resp.status_code})")
            self._csrf = token
        return self._csrf

    # ---- requests ---------------------------------------------------------

    async def call(
        self, method: str, path: str, params: Mapping[str, Any] | None = None, body: Any = None
    ) -> tuple[int, dict[str, Any]]:
        """One API request: (status, JSON object), {} for a 204. A refusal is returned, for the caller to read."""
        for attempt in (1, 2):
            await self._ensure_login()
            session = self._logins
            token = None if method == "GET" else await self._csrf_token()
            resp = await self._send(method, path, params, body, token)
            # Both refusals come before the route runs, so retrying a write is safe.
            if resp.status_code == 401:
                if isinstance(self.auth, FormAuth) and attempt == 1:
                    if self._logins == session:
                        self._logged_in = False
                    continue
                raise self._auth_failed()
            if token and is_csrf_failure(resp):
                self._csrf = None
                if attempt == 1:
                    continue
                raise UpstreamError("Calibre-Web refused a fresh CSRF token")
            return resp.status_code, self._document(resp, path)
        raise AssertionError("unreachable")

    async def get(self, path: str, params: Mapping[str, Any] | None = None, missing: str = "") -> dict[str, Any]:
        """The JSON object behind a GET. `missing` is what a 404 means."""
        status, doc = await self.call("GET", path, params)
        if status == 404 and missing:
            raise NotFound(missing)
        if status != 200:
            raise UpstreamError(f"Calibre-Web answered HTTP {status} for {API}{path}", **upstream_text(reason=refusal(doc)[1]))
        return doc

    async def health(self) -> tuple[bool, str]:
        """An authenticated request answered: the library's book count."""
        try:
            doc = await self.get("/books", {"per_page": 1})
        except CalibreError as err:
            return False, err.kind
        return (True, "ok") if "total" in doc else (False, "upstream_error")
