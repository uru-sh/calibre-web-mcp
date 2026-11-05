"""Shared fixtures: settings for both auth modes and a Calibre-Web mocked with respx."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

sys.path.insert(0, str(Path(__file__).parent))

from calibre_web_mcp.client import CalibreWeb  # noqa: E402
from calibre_web_mcp.config import FormAuth, HeaderAuth, Settings  # noqa: E402
from calibre_web_mcp.service import Library  # noqa: E402

BASE = "http://calibre.test:8083"
USER = "reader"
PASSWORD = "correct horse battery staple"
TOKEN = "test-token-0123456789abcdef"
HEADER = HeaderAuth(user=USER, header="Remote-User")
FORM = FormAuth(user=USER, password=PASSWORD)


def settings(auth: HeaderAuth | FormAuth = HEADER, url: str = BASE) -> Settings:
    return Settings(token=TOKEN, listen_host="127.0.0.1", listen_port=0, url=url, auth=auth)


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def router() -> Iterator[respx.Router]:
    r = respx.Router(base_url=BASE, assert_all_called=False)
    yield r


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def make(router: respx.Router, clock: Clock) -> Callable[..., tuple[CalibreWeb, Library]]:
    def build(auth: HeaderAuth | FormAuth = HEADER, url: str = BASE) -> tuple[CalibreWeb, Library]:
        cw = CalibreWeb(settings(auth, url), transport=httpx.MockTransport(router.handler), clock=clock)
        return cw, Library(cw)

    return build


def html(text: str, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(status, text=text, headers={"content-type": "text/html; charset=utf-8", **headers})


def redirect(location: str, status: int = 302, **headers: str) -> httpx.Response:
    return httpx.Response(
        status,
        text="<a>Redirecting...</a>",
        headers={"location": location, "content-type": "text/html; charset=utf-8", **headers},
    )


def requests_to(router: respx.Router, method: str, path: str) -> list[httpx.Request]:
    return [c.request for c in router.calls if c.request.method == method and c.request.url.path == path]
