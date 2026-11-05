"""The HTTP session: both auth modes, the cookie jar, CSRF, login backoff, failures."""

from __future__ import annotations

import httpx
import pytest
import respx
from conftest import BASE, FORM, PASSWORD, USER, Clock, html, redirect, run, settings
from pages import http_error, layout, listbooks, login_page

from calibre_web_mcp.client import LOGIN_BACKOFF_MAX, LOGIN_BACKOFF_MIN, CalibreWeb
from calibre_web_mcp.config import HeaderAuth
from calibre_web_mcp.errors import AuthFailed, Unavailable, UpstreamError

SESSION = "session=.eJyrVkrOz0-PZ0hJqSgPBQAu.aaaa.bbbb; HttpOnly; Path=/; SameSite=Lax"
SECURE_SESSION = "session=.eJzzSM3Jy1coTy0.cccc.dddd; Secure; HttpOnly; Path=/; SameSite=Lax"


def test_header_mode_sends_the_header_on_every_request(router: respx.Router, make) -> None:
    router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    router.get("/tasks").mock(return_value=html(layout("")))
    router.post("/ajax/toggleread/1").mock(return_value=httpx.Response(200, text=""))
    cw, _ = make()

    async def go() -> None:
        await cw.get("/ajax/listbooks")
        await cw.post("/ajax/toggleread/1")
        await cw.aclose()

    run(go())
    assert router.calls, "nothing was sent"
    for call in router.calls:
        assert call.request.headers["Remote-User"] == USER
        assert "authorization" not in call.request.headers


def test_custom_header_name(router: respx.Router, make) -> None:
    router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make(HeaderAuth(user="other", header="X-Auth-User"))
    run(cw.json("/ajax/listbooks"))
    req = router.calls.last.request
    assert req.headers["X-Auth-User"] == "other" and "Remote-User" not in req.headers


def test_header_refused_is_auth_failed(router: respx.Router, make) -> None:
    router.get("/ajax/listbooks").mock(return_value=redirect("/login?next=%2Fajax%2Flistbooks"))
    cw, _ = make()
    with pytest.raises(AuthFailed, match="Remote-User header"):
        run(cw.json("/ajax/listbooks"))
    assert len(router.calls) == 1


def test_csrf_token_comes_from_a_page_and_goes_out_like_the_web_ui(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", csrf="tok-1"), **{"set-cookie": SESSION}))
    route = router.post("/shelf/add/3/7").mock(return_value=httpx.Response(204))
    cw, _ = make()

    async def go() -> int:
        resp = await cw.post("/shelf/add/3/7", xhr=True)
        return resp.status_code

    assert run(go()) == 204
    req = route.calls.last.request
    assert req.headers["X-CSRFToken"] == "tok-1"
    assert req.headers["X-Requested-With"] == "XMLHttpRequest"
    assert b"csrf_token=tok-1" in req.content
    assert req.headers["cookie"].startswith("session=.eJyrVkrOz0-PZ0hJqSgPBQAu.aaaa.bbbb")


def test_token_harvested_from_any_page_is_reused(router: respx.Router, make) -> None:
    router.get("/book/7").mock(return_value=html(layout("<h2 id='title'>x</h2>", csrf="tok-from-book")))
    tasks = router.get("/tasks").mock(return_value=html(layout("", csrf="tok-other")))
    route = router.post("/ajax/toggleread/7").mock(return_value=httpx.Response(200, text=""))
    cw, _ = make()

    async def go() -> None:
        await cw.get("/book/7")
        await cw.post("/ajax/toggleread/7")

    run(go())
    assert not tasks.called
    assert route.calls.last.request.headers["X-CSRFToken"] == "tok-from-book"


def test_csrf_refusal_refreshes_once_then_retries(router: respx.Router, make) -> None:
    router.get("/tasks").mock(side_effect=[html(layout("", csrf="stale")), html(layout("", csrf="fresh"))])
    route = router.post("/shelf/remove/3/7").mock(side_effect=[html(http_error(400, "Bad Request"), 400), httpx.Response(204)])
    cw, _ = make()
    resp = run(cw.post("/shelf/remove/3/7", xhr=True))
    assert resp.status_code == 204
    assert [c.request.headers["X-CSRFToken"] for c in route.calls] == ["stale", "fresh"]


def test_csrf_refused_twice_is_an_error(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", csrf="tok")))
    route = router.post("/shelf/remove/3/7").mock(return_value=html(http_error(400, "Bad Request"), 400))
    cw, _ = make()
    with pytest.raises(UpstreamError, match="CSRF"):
        run(cw.post("/shelf/remove/3/7", xhr=True))
    assert route.call_count == 2


def test_a_plain_400_is_not_mistaken_for_csrf(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("")))
    route = router.post("/shelf/add/3/7").mock(return_value=html("Book is already part of the shelf: x", 400))
    cw, _ = make()
    resp = run(cw.post("/shelf/add/3/7", xhr=True))
    assert resp.status_code == 400 and route.call_count == 1


def test_secure_cookie_is_still_sent_over_http(router: respx.Router, make) -> None:
    # Calibre-Web marks its session cookie Secure when "use HTTPS" or OAuth is
    # configured; a browser-style jar would never send it to an http:// URL.
    router.get("/tasks").mock(return_value=html(layout(""), **{"set-cookie": SECURE_SESSION}))
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make()

    async def go() -> None:
        await cw.get("/tasks")
        await cw.get("/ajax/listbooks")

    run(go())
    assert route.calls.last.request.headers["cookie"] == "session=.eJzzSM3Jy1coTy0.cccc.dddd"


def test_deleted_cookie_is_dropped(router: respx.Router, make) -> None:
    router.get("/tasks").mock(
        side_effect=[
            html(layout(""), **{"set-cookie": SESSION}),
            html(layout(""), **{"set-cookie": "session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=/"}),
        ]
    )
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make()

    async def go() -> None:
        await cw.get("/tasks")
        await cw.get("/tasks")
        await cw.get("/ajax/listbooks")

    run(go())
    assert "cookie" not in route.calls.last.request.headers


def form_login(router: respx.Router, *, ok: bool = True) -> respx.Route:
    router.get("/login").mock(return_value=html(login_page(csrf="login-tok"), **{"set-cookie": SESSION}))
    if ok:
        return router.post("/login").mock(return_value=redirect("/", **{"set-cookie": "remember_token=1|abc; Path=/"}))
    return router.post("/login").mock(return_value=html(login_page(flashes=[("error", "Wrong Username or Password")])))


def test_form_login_then_requests(router: respx.Router, make) -> None:
    login = form_login(router)
    books = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make(FORM)

    async def go() -> None:
        await cw.json("/ajax/listbooks")
        await cw.json("/ajax/listbooks")

    run(go())
    assert login.call_count == 1
    body = login.calls.last.request.content.decode()
    assert "csrf_token=login-tok" in body and "username=reader" in body and "remember_me=on" in body
    assert "Remote-User" not in books.calls.last.request.headers
    cookie = books.calls.last.request.headers["cookie"]
    assert "session=" in cookie and "remember_token=1|abc" in cookie


def test_form_session_expired_logs_in_again_once(router: respx.Router, make) -> None:
    login = form_login(router)
    route = router.get("/ajax/listbooks").mock(
        side_effect=[
            httpx.Response(200, json=listbooks([])),
            redirect("/login?next=%2Fajax%2Flistbooks"),
            httpx.Response(200, json=listbooks([])),
        ]
    )
    cw, _ = make(FORM)

    async def go() -> None:
        await cw.json("/ajax/listbooks")
        await cw.json("/ajax/listbooks")

    run(go())
    assert login.call_count == 2 and route.call_count == 3


def test_wrong_password_backs_off(router: respx.Router, make, clock: Clock) -> None:
    login = form_login(router, ok=False)
    router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make(FORM)

    async def attempt() -> AuthFailed:
        with pytest.raises(AuthFailed) as info:
            await cw.json("/ajax/listbooks")
        return info.value

    async def go() -> None:
        first = await attempt()
        # Calibre-Web's flash is its text, not this server's: under untrusted.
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


def test_login_recovers_after_backoff(router: respx.Router, make, clock: Clock) -> None:
    router.get("/login").mock(return_value=html(login_page()))
    router.post("/login").mock(
        side_effect=[html(login_page(flashes=[("error", "Please wait one minute before next login")])), redirect("/")]
    )
    router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make(FORM)

    async def go() -> None:
        with pytest.raises(AuthFailed) as info:
            await cw.json("/ajax/listbooks")
        assert "wait one minute" in info.value.detail["untrusted"]["reason"]
        clock.now += LOGIN_BACKOFF_MIN + 1
        await cw.json("/ajax/listbooks")
        assert cw._backoff == 0

    run(go())


def test_login_timeout_backs_off_but_an_unreachable_login_page_does_not(router: respx.Router, make, clock: Clock) -> None:
    page = router.get("/login").mock(side_effect=httpx.ConnectError("refused"))
    post = router.post("/login").mock(side_effect=httpx.ReadTimeout("slow"))
    cw, _ = make(FORM)

    async def go() -> None:
        with pytest.raises(Unavailable):
            await cw.json("/ajax/listbooks")
        assert cw._backoff == 0 and not post.called
        page.mock(return_value=html(login_page()))
        with pytest.raises(Unavailable):
            await cw.json("/ajax/listbooks")
        assert cw._backoff == LOGIN_BACKOFF_MIN and post.call_count == 1
        with pytest.raises(AuthFailed, match="not retrying yet"):
            await cw.json("/ajax/listbooks")
        assert post.call_count == 1

    run(go())


def test_login_page_without_form(router: respx.Router, make) -> None:
    router.get("/login").mock(return_value=html(layout("<p>OAuth only</p>", csrf=None)))
    cw, _ = make(FORM)
    with pytest.raises(AuthFailed, match="no login form"):
        run(cw.json("/ajax/listbooks"))


def test_login_refused_without_a_flash(router: respx.Router, make) -> None:
    router.get("/login").mock(return_value=html(login_page()))
    router.post("/login").mock(return_value=html("<p>refused</p>", 401))
    cw, _ = make(FORM)
    with pytest.raises(AuthFailed, match=r"\(HTTP 401\)") as info:
        run(cw.json("/ajax/listbooks"))
    assert "untrusted" not in info.value.detail


def test_form_mode_with_a_live_session_skips_the_post(router: respx.Router, make) -> None:
    router.get("/login").mock(return_value=redirect("/"))
    login = router.post("/login")
    router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw, _ = make(FORM)
    run(cw.json("/ajax/listbooks"))
    assert not login.called


def test_unreachable_and_5xx(router: respx.Router, make) -> None:
    router.get("/ajax/listbooks").mock(side_effect=httpx.ConnectError("refused"))
    router.get("/tasks").mock(return_value=httpx.Response(502, text="bad gateway"))
    cw, _ = make()
    with pytest.raises(Unavailable, match="cannot reach"):
        run(cw.json("/ajax/listbooks"))
    with pytest.raises(Unavailable, match="HTTP 502"):
        run(cw.page("/tasks"))


def test_timeout_on_a_post_has_unknown_outcome(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("")))
    router.post("/send/1/Epub/0").mock(side_effect=httpx.ReadTimeout("slow"))
    router.get("/ajax/emailstat").mock(side_effect=httpx.ReadTimeout("slow"))
    cw, _ = make()
    with pytest.raises(Unavailable) as info:
        run(cw.post("/send/1/Epub/0"))
    assert info.value.detail == {"outcome": "unknown"}
    with pytest.raises(Unavailable) as info:
        run(cw.json("/ajax/emailstat"))
    assert info.value.detail == {}


def test_health(router: respx.Router, make) -> None:
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([], total=12)))
    cw, _ = make()
    assert run(cw.health()) == (True, "ok")
    assert dict(route.calls.last.request.url.params) == {"offset": "0", "limit": "1"}
    route.mock(return_value=redirect("/login"))
    assert run(cw.health()) == (False, "auth_failed")
    route.mock(return_value=httpx.Response(200, json={"what": 1}))
    assert run(cw.health()) == (False, "upstream_error")


def test_path_prefix() -> None:
    prefixed = respx.Router(base_url=BASE + "/calibre", assert_all_called=False)
    route = prefixed.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    cw = CalibreWeb(settings(url=BASE + "/calibre"), transport=httpx.MockTransport(prefixed.handler))
    run(cw.json("/ajax/listbooks"))
    assert route.calls.last.request.url.path == "/calibre/ajax/listbooks"
