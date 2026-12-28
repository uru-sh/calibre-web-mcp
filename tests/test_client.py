"""The HTTP session: both auth modes, the cookie jar, CSRF, login backoff, failures."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from api import API, csrf, error, html_page, listing, ok, unauthorized
from conftest import BASE, FORM, PASSWORD, USER, Clock, requests_to, run, settings

from calibre_web_mcp.client import LOGIN_BACKOFF_MAX, LOGIN_BACKOFF_MIN, CalibreWeb
from calibre_web_mcp.config import HeaderAuth
from calibre_web_mcp.errors import AuthFailed, NotFound, Unavailable, UpstreamError

SESSION = "session=.eJyrVkrOz0-PZ0hJqSgPBQAu.aaaa.bbbb; HttpOnly; Path=/; SameSite=Lax"
SECURE_SESSION = "session=.eJzzSM3Jy1coTy0.cccc.dddd; Secure; HttpOnly; Path=/; SameSite=Lax"


def books(router: respx.Router) -> respx.Route:
    return router.get("/books").mock(return_value=ok(listing([])))


def test_header_mode_sends_the_header_on_every_request(router: respx.Router, make) -> None:
    books(router)
    router.post("/books/1/read").mock(return_value=ok({}))
    cw, _ = make()

    async def go() -> None:
        await cw.get("/books")
        await cw.call("POST", "/books/1/read", body={"status": "finished"})
        await cw.aclose()

    run(go())
    assert len(router.calls) == 3
    for call in router.calls:
        assert call.request.headers["Remote-User"] == USER
        assert "authorization" not in call.request.headers


def test_custom_header_name(router: respx.Router, make) -> None:
    route = books(router)
    cw, _ = make(HeaderAuth(user="other", header="X-Auth-User"))
    run(cw.get("/books"))
    req = route.calls.last.request
    assert req.headers["X-Auth-User"] == "other" and "Remote-User" not in req.headers


def test_header_refused_is_auth_failed(router: respx.Router, make) -> None:
    router.get("/books").mock(return_value=unauthorized())
    cw, _ = make()
    with pytest.raises(AuthFailed, match="Remote-User header"):
        run(cw.get("/books"))
    assert len(router.calls) == 1


def test_a_write_carries_the_token_and_its_cookie(router: respx.Router, make) -> None:
    router.get("/auth/csrf").mock(return_value=csrf("tok-1", **{"set-cookie": SESSION}))
    route = router.post("/shelves/3/books").mock(return_value=ok({"results": []}))
    cw, _ = make()

    async def go() -> None:
        await cw.call("POST", "/shelves/3/books", body={"book_ids": [7]})
        await cw.call("POST", "/shelves/3/books", body={"book_ids": [8]})

    run(go())
    assert len(requests_to(router, "GET", "/auth/csrf")) == 1
    req = route.calls.last.request
    assert req.headers["X-CSRFToken"] == "tok-1" and json.loads(req.content) == {"book_ids": [8]}
    assert req.headers["cookie"] == "session=.eJyrVkrOz0-PZ0hJqSgPBQAu.aaaa.bbbb"
    # The API refuses a write from an origin it does not know; without one it takes it.
    assert "origin" not in req.headers and "referer" not in req.headers


def test_a_read_needs_no_token(router: respx.Router, make) -> None:
    route = books(router)
    cw, _ = make()
    run(cw.get("/books"))
    assert "X-CSRFToken" not in route.calls.last.request.headers and len(router.calls) == 1


def test_csrf_refusal_refreshes_once_then_retries(router: respx.Router, make) -> None:
    router.get("/auth/csrf").mock(side_effect=[csrf("stale"), csrf("fresh")])
    route = router.delete("/shelves/3/books/7").mock(side_effect=[html_page(400), httpx.Response(204)])
    cw, _ = make()
    assert run(cw.call("DELETE", "/shelves/3/books/7")) == (204, {})
    assert [c.request.headers["X-CSRFToken"] for c in route.calls] == ["stale", "fresh"]


def test_csrf_refused_twice_is_an_error(router: respx.Router, make) -> None:
    route = router.delete("/shelves/3/books/7").mock(return_value=html_page(400))
    cw, _ = make()
    with pytest.raises(UpstreamError, match="CSRF"):
        run(cw.call("DELETE", "/shelves/3/books/7"))
    assert route.call_count == 2


def test_the_api_s_own_400_is_not_mistaken_for_csrf(router: respx.Router, make) -> None:
    route = router.post("/shelves").mock(return_value=error(400, "invalid_name", "Too long"))
    cw, _ = make()
    status, doc = run(cw.call("POST", "/shelves", body={}))
    assert status == 400 and doc["error"]["code"] == "invalid_name" and route.call_count == 1


def test_no_token_to_be_had(router: respx.Router, make) -> None:
    router.get("/auth/csrf").mock(return_value=ok({}))
    post = router.post("/shelves")
    cw, _ = make()
    with pytest.raises(UpstreamError, match="no CSRF token"):
        run(cw.call("POST", "/shelves", body={}))
    assert not post.called


def test_secure_cookie_is_still_sent_over_http(router: respx.Router, make) -> None:
    # Calibre-Web marks its session cookie Secure when "use HTTPS" or OAuth is
    # configured; a browser-style jar would never send it to an http:// URL.
    router.get("/books").mock(return_value=ok(listing([]), **{"set-cookie": SECURE_SESSION}))
    cw, _ = make()

    async def go() -> None:
        await cw.get("/books")
        await cw.get("/books")

    run(go())
    assert router.calls.last.request.headers["cookie"] == "session=.eJzzSM3Jy1coTy0.cccc.dddd"


def test_deleted_cookie_is_dropped(router: respx.Router, make) -> None:
    gone = "session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=/"
    router.get("/books").mock(
        side_effect=[
            ok(listing([]), **{"set-cookie": SESSION}),
            ok(listing([]), **{"set-cookie": gone}),
            ok(listing([])),
        ]
    )
    cw, _ = make()

    async def go() -> None:
        for _ in range(3):
            await cw.get("/books")

    run(go())
    assert "cookie" not in router.calls.last.request.headers


# ---- the form login ------------------------------------------------------------


def form_login(router: respx.Router) -> respx.Route:
    router.get("/auth/csrf").mock(return_value=csrf("login-tok", **{"set-cookie": SESSION}))
    return router.post("/auth/login").mock(return_value=ok({"user": {}}, **{"set-cookie": "remember_token=1|abc; Path=/"}))


WRONG = error(401, "invalid_credentials", "Wrong Username or Password")


def test_form_login_then_requests(router: respx.Router, make) -> None:
    login, route = form_login(router), books(router)
    cw, _ = make(FORM)

    async def go() -> None:
        await cw.get("/books")
        await cw.get("/books")

    run(go())
    assert login.call_count == 1
    req = login.calls.last.request
    assert json.loads(req.content) == {"username": USER, "password": PASSWORD, "remember": True}
    assert req.headers["X-CSRFToken"] == "login-tok"
    assert "Remote-User" not in route.calls.last.request.headers
    cookie = route.calls.last.request.headers["cookie"]
    assert "session=" in cookie and "remember_token=1|abc" in cookie


def test_the_token_of_the_login_is_not_used_after_it(router: respx.Router, make) -> None:
    form_login(router)
    router.get("/auth/csrf").mock(side_effect=[csrf("before"), csrf("after")])
    route = router.post("/shelves").mock(return_value=ok({}, 201))
    cw, _ = make(FORM)
    run(cw.call("POST", "/shelves", body={}))
    assert route.calls.last.request.headers["X-CSRFToken"] == "after"


def test_form_session_expired_logs_in_again_once(router: respx.Router, make) -> None:
    login = form_login(router)
    route = router.get("/books").mock(side_effect=[ok(listing([])), unauthorized(), ok(listing([]))])
    cw, _ = make(FORM)

    async def go() -> None:
        await cw.get("/books")
        await cw.get("/books")

    run(go())
    assert login.call_count == 2 and route.call_count == 3


def test_requests_that_lose_the_same_session_log_in_once(router: respx.Router) -> None:
    login = form_login(router)
    books(router)
    router.get(path__regex=r"/books/\d+$").mock(side_effect=lambda _: ok({}) if login.call_count > 1 else unauthorized())

    class Overlapping(httpx.AsyncBaseTransport):
        """Every read reaches the server before the first answer; the last answers come after the new login."""

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await request.aread()
            answer = router.handler(request)
            tail = request.url.path.rsplit("/", 1)[1]
            await asyncio.sleep(0.02 * int(tail) if tail.isdigit() else 0.001)
            return answer

    cw = CalibreWeb(settings(FORM), transport=Overlapping())

    async def go() -> None:
        await cw.get("/books")
        await asyncio.gather(*(cw.get(f"/books/{n}") for n in range(1, 9)))

    run(go())
    assert login.call_count == 2


def test_form_session_never_accepted(router: respx.Router, make) -> None:
    login = form_login(router)
    router.get("/books").mock(return_value=unauthorized())
    cw, _ = make(FORM)
    with pytest.raises(AuthFailed, match="just opened"):
        run(cw.get("/books"))
    assert login.call_count == 2


def test_wrong_password_backs_off(router: respx.Router, make, clock: Clock) -> None:
    login = form_login(router).mock(return_value=WRONG)
    route = books(router)
    cw, _ = make(FORM)

    async def attempt() -> AuthFailed:
        with pytest.raises(AuthFailed) as info:
            await cw.get("/books")
        return info.value

    async def go() -> None:
        first = await attempt()
        # What Calibre-Web says is its text, not this server's: under untrusted.
        assert first.detail["untrusted"] == {"reason": "Wrong Username or Password"}
        assert "Wrong Username" not in first.message
        assert PASSWORD not in str(first.to_dict())
        # Within the backoff: refused without touching the login route.
        clock.now += LOGIN_BACKOFF_MIN - 1
        second = await attempt()
        assert second.detail["retry_after_seconds"] >= 1
        assert login.call_count == 1
        # After it: one more try, and the wait doubles.
        clock.now += 2
        await attempt()
        assert login.call_count == 2
        clock.now += LOGIN_BACKOFF_MIN * 2 - 1
        await attempt()
        assert login.call_count == 2
        for _ in range(12):
            clock.now += LOGIN_BACKOFF_MAX + 1
            await attempt()
        assert cw._backoff == LOGIN_BACKOFF_MAX

    run(go())
    assert not route.called


def test_login_recovers_after_backoff(router: respx.Router, make, clock: Clock) -> None:
    form_login(router).mock(side_effect=[error(429, "rate_limited", "Please wait one minute"), ok({"user": {}})])
    books(router)
    cw, _ = make(FORM)

    async def go() -> None:
        with pytest.raises(AuthFailed, match="rate-limiting"):
            await cw.get("/books")
        clock.now += LOGIN_BACKOFF_MIN + 1
        await cw.get("/books")
        assert cw._backoff == 0

    run(go())


def test_login_timeout_backs_off_but_an_unreachable_server_does_not(router: respx.Router, make, clock: Clock) -> None:
    post = form_login(router).mock(side_effect=httpx.ReadTimeout("slow"))
    router.get("/auth/csrf").mock(side_effect=httpx.ConnectError("refused"))
    cw, _ = make(FORM)

    async def go() -> None:
        with pytest.raises(Unavailable):
            await cw.get("/books")
        assert cw._backoff == 0 and not post.called
        router.get("/auth/csrf").mock(side_effect=None, return_value=csrf())
        with pytest.raises(Unavailable):
            await cw.get("/books")
        assert cw._backoff == LOGIN_BACKOFF_MIN and post.call_count == 1
        with pytest.raises(AuthFailed, match="not retrying yet"):
            await cw.get("/books")
        assert post.call_count == 1

    run(go())


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (error(403, "standard_login_disabled", "off"), "standard login is disabled"),
        (html_page(400), "CSRF"),
        (error(401, "invalid_credentials"), r"\(HTTP 401\)"),
    ],
)
def test_login_refused(router: respx.Router, make, answer: httpx.Response, message: str) -> None:
    form_login(router).mock(return_value=answer)
    cw, _ = make(FORM)
    with pytest.raises(AuthFailed, match=message) as info:
        run(cw.get("/books"))
    assert "untrusted" not in info.value.detail


# ---- failures ------------------------------------------------------------------


def test_unreachable_and_5xx(router: respx.Router, make) -> None:
    router.get("/books").mock(side_effect=httpx.ConnectError("refused"))
    router.get("/tasks").mock(return_value=httpx.Response(502, text="bad gateway"))
    cw, _ = make()
    with pytest.raises(Unavailable, match="cannot reach"):
        run(cw.get("/books"))
    with pytest.raises(Unavailable, match="HTTP 502"):
        run(cw.get("/tasks"))


def test_timeout_on_a_write_has_unknown_outcome(router: respx.Router, make) -> None:
    router.post("/books/1/send").mock(side_effect=httpx.ReadTimeout("slow"))
    router.get("/tasks").mock(side_effect=httpx.ReadTimeout("slow"))
    cw, _ = make()
    with pytest.raises(Unavailable) as info:
        run(cw.call("POST", "/books/1/send", body={}))
    assert info.value.detail == {"outcome": "unknown"}
    with pytest.raises(Unavailable) as info:
        run(cw.get("/tasks"))
    assert info.value.detail == {}


@pytest.mark.parametrize("answer", [html_page(404), httpx.Response(302, headers={"location": "/login"}), ok([1])])
def test_an_older_calibre_web_is_named(router: respx.Router, make, answer: httpx.Response) -> None:
    router.get("/books").mock(return_value=answer)
    cw, _ = make()
    with pytest.raises(UpstreamError, match="needs v5.0.0 or newer"):
        run(cw.get("/books"))


def test_what_a_refused_read_says(router: respx.Router, make) -> None:
    router.get("/books/9").mock(return_value=error(404, "not_found", "Book not found"))
    cw, _ = make()
    with pytest.raises(NotFound, match="no book 9"):
        run(cw.get("/books/9", missing="no book 9"))
    with pytest.raises(UpstreamError, match="HTTP 404") as info:
        run(cw.get("/books/9"))
    assert info.value.detail["untrusted"] == {"reason": "Book not found"}


def test_health(router: respx.Router, make) -> None:
    route = router.get("/books").mock(return_value=ok(listing([1], total=12)))
    cw, _ = make()
    assert run(cw.health()) == (True, "ok")
    assert dict(route.calls.last.request.url.params) == {"per_page": "1"}
    route.mock(return_value=unauthorized())
    assert run(cw.health()) == (False, "auth_failed")
    route.mock(return_value=ok({"what": 1}))
    assert run(cw.health()) == (False, "upstream_error")


def test_path_prefix() -> None:
    prefixed = respx.Router(base_url=BASE + "/calibre" + API, assert_all_called=False)
    route = books(prefixed)
    cw = CalibreWeb(settings(url=BASE + "/calibre"), transport=httpx.MockTransport(prefixed.handler))
    run(cw.get("/books"))
    assert route.calls.last.request.url.path == "/calibre/api/v1/books"
