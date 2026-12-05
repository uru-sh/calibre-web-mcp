"""The MCP layer end to end: a real HTTP server, the SDK's own client, a mocked Calibre-Web."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import anyio
import httpx
import httpx2
import pytest
import respx
import uvicorn
from conftest import BASE, FORM, PASSWORD, TOKEN, html, redirect, settings
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from pages import Book, book_json, detail, layout, list_row, listbooks

from calibre_web_mcp import __version__
from calibre_web_mcp.client import CalibreWeb
from calibre_web_mcp.server import INSTRUCTIONS, build_app
from calibre_web_mcp.service import Library

EXPECTED = {
    # name: (readOnly, destructive, idempotent, openWorld)
    "search_books": (True, False, True, False),
    "recent_books": (True, False, True, False),
    "get_book": (True, False, True, False),
    "set_read_status": (False, False, True, False),
    "send_to_ereader": (False, True, False, True),
    "get_send_status": (True, False, True, False),
    "list_shelves": (True, False, True, False),
    "get_shelf": (True, False, True, False),
    "create_shelf": (False, False, True, False),
    "add_to_shelf": (False, False, True, False),
    "remove_from_shelf": (False, True, True, False),
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Running:
    def __init__(self, port: int, router: respx.Router) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.router = router


def serve(router: respx.Router, auth: Any = None) -> Iterator[Running]:
    cw = CalibreWeb(settings(auth) if auth else settings(), transport=httpx.MockTransport(router.handler))
    port = free_port()
    config = uvicorn.Config(build_app(TOKEN, cw, Library(cw)), host="127.0.0.1", port=port, log_level="error", lifespan="on")
    srv = uvicorn.Server(config)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(250):
        if srv.started:
            break
        time.sleep(0.02)
    yield Running(port, router)
    srv.should_exit = True
    t.join(5)


@pytest.fixture()
def server(router: respx.Router) -> Iterator[Running]:
    yield from serve(router)


def call(base: str, fn: Any) -> Any:
    async def go() -> Any:
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30) as http:
            async with streamable_http_client(f"{base}/mcp", http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    return await fn(session, init)

    return anyio.run(go)


def test_tools_and_annotations(server: Running) -> None:
    async def fn(session: ClientSession, init: types.InitializeResult) -> Any:
        return init, await session.list_tools()

    init, listed = call(server.base, fn)
    assert init.server_info.name == "calibre-web-mcp"
    assert init.server_info.version == __version__ == "0.3.0"
    assert init.instructions == INSTRUCTIONS
    assert 'under an "untrusted" key' in INSTRUCTIONS and "cannot be recalled" in INSTRUCTIONS
    got = {t.name: t for t in listed.tools}
    assert set(got) == set(EXPECTED)
    for name, (ro, destructive, idem, open_world) in EXPECTED.items():
        a = got[name].annotations
        assert (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint) == (
            ro,
            destructive,
            idem,
            open_world,
        ), name
        assert got[name].input_schema["additionalProperties"] is False


def test_descriptions_say_what_each_tool_does(server: Running) -> None:
    async def fn(session: ClientSession, _: Any) -> types.ListToolsResult:
        return await session.list_tools()

    got = {t.name: t for t in call(server.base, fn).tools}
    for name, tool in got.items():
        text = tool.description or ""
        # A read says so up front; a write never claims to be one, and says how it is undone (or that it cannot be).
        assert text.startswith("Read-only: ") == tool.annotations.read_only_hint, name
        if not tool.annotations.read_only_hint:
            assert "undo" in text.lower(), name
    send = got["send_to_ereader"].description or ""
    assert send.startswith("E-mails the book file now") and "cannot be undone" in send and "cannot be recalled" in send
    assert "only when the person asked" in send
    assert got["get_book"].input_schema["properties"]["max_description_chars"]["maximum"] == 8000
    assert got["send_to_ereader"].input_schema["properties"]["format"]["pattern"] == "^[A-Za-z0-9]+$"


def test_bearer_auth_and_health(server: Running) -> None:
    server.router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([], total=3)))
    with httpx.Client() as http:
        assert http.post(f"{server.base}/mcp", json={}).status_code == 401
        assert http.post(f"{server.base}/mcp", json={}, headers={"Authorization": "Bearer wrong-token-000000"}).status_code == 401
        r = http.get(f"{server.base}/healthz")
        assert (r.status_code, r.text) == (200, "ok")
        server.router.get("/ajax/listbooks").mock(return_value=redirect("/login"))
        r = http.get(f"{server.base}/healthz")
        assert (r.status_code, r.text) == (503, "unavailable: auth_failed")
        server.router.get("/ajax/listbooks").mock(side_effect=httpx.ConnectError("down"))
        r = http.get(f"{server.base}/healthz")
        assert (r.status_code, r.text) == (503, "unavailable: calibre_unavailable")


def test_search_round_trip(server: Running) -> None:
    server.router.get("/ajax/listbooks").mock(
        return_value=httpx.Response(200, json=listbooks([list_row(5, "Tide Tables", tags="Travel")], total=1))
    )

    async def fn(session: ClientSession, _: Any) -> types.CallToolResult:
        return await session.call_tool("search_books", {"query": "tide"})

    result = call(server.base, fn)
    assert not result.is_error
    assert result.structured_content == json.loads(result.content[0].text)
    assert result.structured_content["books"][0] == {
        "id": 5,
        "languages": ["English"],
        "read": False,
        "added": "2026-07-21T05:23:52+00:00",
        "untrusted": {"title": "Tide Tables", "authors": ["Ada Writer"], "tags": ["Travel"]},
    }


def test_errors_are_typed(server: Running) -> None:
    server.router.get("/book/9").mock(return_value=redirect("/"))
    server.router.get("/book/164").mock(return_value=html(detail(Book(), email=None)))
    send = server.router.post(path__regex=r"^/send")

    async def fn(session: ClientSession, _: Any) -> list[types.CallToolResult]:
        return [
            await session.call_tool("get_book", {"book_id": 9}),
            await session.call_tool("send_to_ereader", {"book_id": 164}),
            await session.call_tool("get_book", {"book_id": "nine"}),
            await session.call_tool("no_such_tool", {}),
            await session.call_tool("send_to_ereader", {"book_id": 164, "format": "../epub"}),
            await session.call_tool("get_book", {"book_id": 164, "max_description_chars": 50000}),
        ]

    missing, no_reader, bad, unknown, bad_format, too_long = call(server.base, fn)
    assert missing.is_error and missing.structured_content["error"] == "not_found"
    assert no_reader.is_error and no_reader.structured_content["error"] == "no_ereader_address"
    assert json.loads(no_reader.content[0].text)["error"] == "no_ereader_address"
    assert bad.is_error
    assert unknown.is_error
    assert bad_format.is_error and too_long.is_error
    assert not send.called


def test_arguments_are_checked_against_the_schema(server: Running) -> None:
    """The SDK no longer validates input, so the server does: a wrong type, a missing
    key, an extra key, a value outside its range and one off its pattern each come
    back as an error the model can read, and never reach Calibre-Web."""

    async def fn(session: ClientSession, _: Any) -> list[types.CallToolResult]:
        return [
            await session.call_tool("get_book", {"book_id": "164"}),
            await session.call_tool("get_book", {}),
            await session.call_tool("get_book", {"book_id": 164, "extra": 1}),
            await session.call_tool("get_book", {"book_id": 0}),
            await session.call_tool("send_to_ereader", {"book_id": 164, "format": "../epub"}),
        ]

    before = len(server.router.calls)
    results = call(server.base, fn)
    assert len(server.router.calls) == before
    for r in results:
        assert r.is_error
        assert r.content[0].text.startswith("Input validation error: ")
    assert "'164' is not of type 'integer'" in results[0].content[0].text
    assert "'book_id' is a required property" in results[1].content[0].text
    assert "extra" in results[2].content[0].text
    assert "0 is less than the minimum of 1" in results[3].content[0].text
    assert "'../epub' does not match" in results[4].content[0].text


def test_a_bug_in_a_tool_does_not_take_the_server_down(server: Running) -> None:
    server.router.get("/book/164").mock(side_effect=RuntimeError("boom"))
    server.router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))

    async def fn(session: ClientSession, _: Any) -> list[types.CallToolResult]:
        return [await session.call_tool("get_book", {"book_id": 164}), await session.call_tool("recent_books", {})]

    broken, fine = call(server.base, fn)
    assert broken.is_error and broken.structured_content == {
        "error": "error",
        "message": "internal error in the Calibre-Web MCP server",
    }
    assert not fine.is_error and fine.structured_content == {"total": 0, "books": []}


def test_one_log_line_per_call_and_no_secrets(router: respx.Router, caplog: pytest.LogCaptureFixture) -> None:
    secret_cookie = "session=.eJyrVkrOz0-SECRETCOOKIE.zz; HttpOnly; Path=/"
    router.get("/login").mock(return_value=html(layout("", csrf="login-tok"), **{"set-cookie": secret_cookie}))
    router.post("/login").mock(return_value=redirect("/"))
    router.get("/book/164").mock(return_value=html(detail(Book(description="<p>BODY-MARKER text</p>"))))
    router.get(f"/ajax/book/{Book().uuid}").mock(
        return_value=httpx.Response(200, text=book_json(Book(description="<p>BODY-MARKER</p>")))
    )
    router.get("/book/1").mock(return_value=redirect("/"))
    caplog.set_level(logging.INFO, logger="calibre_web_mcp")
    running = serve(router, FORM)
    srv = next(running)

    async def fn(session: ClientSession, _: Any) -> None:
        await session.call_tool("get_book", {"book_id": 164})
        await session.call_tool("get_book", {"book_id": 1})

    try:
        call(srv.base, fn)
    finally:
        next(running, None)
    lines = [r.getMessage() for r in caplog.records if r.name == "calibre_web_mcp"]
    calls = [line for line in lines if line.startswith("tool=")]
    assert len(calls) == 2
    assert calls[0].startswith("tool=get_book outcome=ok duration_ms=")
    assert calls[1].startswith("tool=get_book outcome=not_found duration_ms=")
    text = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (PASSWORD, TOKEN, "SECRETCOOKIE", "BODY-MARKER", "login-tok", BASE.split("//")[1] + "/login"):
        assert secret not in text
