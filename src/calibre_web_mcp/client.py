"""The HTTP session with Calibre-Web: authentication, cookies and CSRF.

Calibre-Web is a Flask app. Every POST must carry a Flask-WTF CSRF token,
and that token is only valid with the session cookie it was issued in. So
this keeps one cookie jar, takes the token from any page it fetches (the
hidden `csrf_token` input every layout page carries), sends it the way the
web UI does (form field and X-CSRFToken header), and on a CSRF refusal
fetches a fresh one and retries exactly once.

Cookies are kept by hand rather than by httpx's jar: Calibre-Web marks its
session cookie Secure when "use HTTPS" or OAuth is configured, and a
standard jar would then never send it back over the plain-HTTP URL a
server usually reaches Calibre-Web on, which breaks every POST.

Two ways to log in (config.py):
- header: every request carries the reverse-proxy header naming the user;
  Calibre-Web logs that user in per request. A redirect to /login means it
  did not accept the header.
- form: one POST to /login (CSRF-protected), then the session cookie. The
  login route is rate-limited per username (3/minute, 40/day), and running
  into that locks the person out of the web UI too, so a failed login is
  not retried for a minute, then two, doubling up to an hour.
"""

from __future__ import annotations

import asyncio
import html
import http.cookiejar
import re
import time
from collections.abc import Callable, Mapping
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import __version__
from .config import FormAuth, HeaderAuth, Settings
from .errors import AuthFailed, CalibreError, Unavailable, UpstreamError, upstream_text

LOGIN_BACKOFF_MIN = 60.0
LOGIN_BACKOFF_MAX = 3600.0
# A light page that every logged-in user may open; it carries the CSRF token.
CSRF_PAGE = "/tasks"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
REDIRECTS = (301, 302, 303, 307, 308)

_CSRF_INPUT = re.compile(r"<input\b[^>]*\bname=[\"']csrf_token[\"'][^>]*>", re.I)
_VALUE = re.compile(r"\bvalue=[\"']([^\"']+)[\"']", re.I)
_DANGER = re.compile(r"<div[^>]*\bclass=\"alert alert-danger[^\"]*\"[^>]*>(.*?)</div>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")


def csrf_from_html(text: str) -> str | None:
    for tag in _CSRF_INPUT.findall(text):
        m = _VALUE.search(tag)
        if m:
            return m.group(1)
    return None


def danger_flashes(text: str) -> list[str]:
    """The error flashes on a rendered page (`alert-danger`), as plain text."""
    out = []
    for raw in _DANGER.findall(text):
        msg = " ".join(html.unescape(_TAGS.sub(" ", raw)).split())
        if msg:
            out.append(msg[:300])
    return out


def redirect_path(resp: httpx.Response) -> str | None:
    if resp.status_code not in REDIRECTS:
        return None
    return urlsplit(resp.headers.get("location", "")).path


def is_login_redirect(resp: httpx.Response) -> bool:
    path = redirect_path(resp)
    return path is not None and path.rstrip("/").endswith("/login")


def is_csrf_failure(resp: httpx.Response) -> bool:
    # Flask-WTF raises a plain 400 that Calibre-Web renders with its error
    # page; the routes used here answer their own 400s in plain text.
    return resp.status_code == 400 and 'class="http-error"' in resp.text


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
        self._logged_in = False
        self._login_lock = asyncio.Lock()
        self._clock = clock
        self._backoff = 0.0
        self._next_login = 0.0
        self._login_posted = False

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
        self,
        method: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        hdrs: dict[str, str] = {}
        if isinstance(self.auth, HeaderAuth):
            hdrs[self.auth.header] = self.auth.user
        if self._cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        hdrs.update(headers or {})
        try:
            resp = await self._client.request(method, self.base + path, params=params, data=data, headers=hdrs)
        except httpx.TimeoutException:
            detail = {"outcome": "unknown"} if method != "GET" else {}
            raise Unavailable("Calibre-Web did not answer in time", **detail) from None
        except httpx.TransportError as exc:
            raise Unavailable(f"cannot reach Calibre-Web ({type(exc).__name__})") from None
        self._absorb(resp)
        if resp.status_code >= 500:
            raise Unavailable(f"Calibre-Web answered HTTP {resp.status_code}")
        if "text/html" in resp.headers.get("content-type", ""):
            token = csrf_from_html(resp.text)
            if token:
                self._csrf = token
        return resp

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
            self._login_posted = False
            try:
                await self._login(self.auth)
            except (AuthFailed, Unavailable) as err:
                # A refused login, or one sent without a clear answer, may
                # have counted against the per-user limit; failing to reach
                # the login page at all did not.
                if isinstance(err, AuthFailed) or self._login_posted:
                    self._backoff = min(max(LOGIN_BACKOFF_MIN, self._backoff * 2), LOGIN_BACKOFF_MAX)
                    self._next_login = self._clock() + self._backoff
                raise
            self._backoff = 0.0
            self._next_login = 0.0
            self._logged_in = True

    async def _login(self, auth: FormAuth) -> None:
        page = await self._send("GET", "/login")
        if page.status_code in REDIRECTS and not is_login_redirect(page):
            return  # the session (or its remember-me cookie) is still good
        token = csrf_from_html(page.text) if page.status_code == 200 else None
        if not token:
            raise AuthFailed(f"Calibre-Web's login page has no login form (HTTP {page.status_code}; is standard login disabled?)")
        self._login_posted = True
        resp = await self._send(
            "POST",
            "/login",
            data={"csrf_token": token, "username": auth.user, "password": auth.password, "remember_me": "on"},
        )
        # Whatever was cached belonged to the session before the login.
        self._csrf = None
        if resp.status_code in REDIRECTS and not is_login_redirect(resp):
            return
        if resp.status_code == 429:
            raise AuthFailed("Calibre-Web is rate-limiting logins for this user")
        if is_csrf_failure(resp):
            raise AuthFailed("Calibre-Web refused the login form's CSRF token")
        reasons = danger_flashes(resp.text) if resp.status_code == 200 else []
        if reasons:
            raise AuthFailed("Calibre-Web refused the login for CALIBRE_WEB_USER", **upstream_text(reason=reasons[-1]))
        raise AuthFailed(f"Calibre-Web refused the login for CALIBRE_WEB_USER (HTTP {resp.status_code})")

    def _auth_failed(self) -> AuthFailed:
        if isinstance(self.auth, HeaderAuth):
            return AuthFailed(
                f"Calibre-Web did not log in the user named by the {self.auth.header} header: check that reverse "
                "proxy authentication is on, with this header name, and that the user exists"
            )
        return AuthFailed("Calibre-Web sent this server back to its login page right after logging in")

    # ---- requests ---------------------------------------------------------

    async def get(
        self, path: str, params: Mapping[str, Any] | None = None, headers: Mapping[str, str] | None = None
    ) -> httpx.Response:
        return await self._request("GET", path, params=params, headers=headers)

    async def post(self, path: str, data: Mapping[str, str] | None = None, xhr: bool = False) -> httpx.Response:
        """A CSRF-protected POST, sent the way the web UI sends it."""
        return await self._request(
            "POST", path, data=data or {}, headers={"X-Requested-With": "XMLHttpRequest"} if xhr else None, csrf=True
        )

    async def _request(
        self,
        method: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        csrf: bool = False,
    ) -> httpx.Response:
        for attempt in (1, 2):
            await self._ensure_login()
            hdrs = dict(headers or {})
            form = dict(data) if data is not None else None
            if csrf:
                token = await self._csrf_token()
                hdrs["X-CSRFToken"] = token
                form = {**(form or {}), "csrf_token": token}
            resp = await self._send(method, path, params=params, data=form, headers=hdrs)
            if is_login_redirect(resp):
                # Refused before the route ran, so retrying a POST is safe.
                if isinstance(self.auth, FormAuth) and attempt == 1:
                    self._logged_in = False
                    continue
                raise self._auth_failed()
            if csrf and is_csrf_failure(resp):
                self._csrf = None
                if attempt == 1:
                    continue
                raise UpstreamError("Calibre-Web refused a fresh CSRF token")
            return resp
        raise AssertionError("unreachable")

    async def _csrf_token(self) -> str:
        if self._csrf is None:
            resp = await self.get(CSRF_PAGE)
            if resp.status_code != 200 or self._csrf is None:
                raise UpstreamError(f"no CSRF token on Calibre-Web's {CSRF_PAGE} page (HTTP {resp.status_code})")
        assert self._csrf is not None
        return self._csrf

    async def page(self, path: str) -> str:
        """An HTML page that must exist; a redirect elsewhere means it does not."""
        resp = await self.get(path)
        if resp.status_code != 200:
            raise UpstreamError(f"Calibre-Web answered HTTP {resp.status_code} for {path}")
        return resp.text

    async def json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        resp = await self.get(path, params=params)
        if resp.status_code != 200:
            raise UpstreamError(f"Calibre-Web answered HTTP {resp.status_code} for {path}")
        try:
            return resp.json()
        except ValueError:
            raise UpstreamError(f"Calibre-Web's {path} did not answer JSON") from None

    async def health(self) -> tuple[bool, str]:
        """An authenticated request answered: the library's book count."""
        try:
            doc = await self.json("/ajax/listbooks", {"offset": 0, "limit": 1})
        except CalibreError as err:
            return False, err.kind
        if not isinstance(doc, dict) or "total" not in doc:
            return False, "upstream_error"
        return True, "ok"
