"""Configuration: exactly one auth mode, or the server refuses to start."""

from __future__ import annotations

from pathlib import Path

import pytest

from calibre_web_mcp.config import ConfigError, FormAuth, HeaderAuth, load

BASE = {"MCP_BEARER_TOKEN": "0123456789abcdef", "CALIBRE_WEB_URL": "http://calibre-web:8083/"}


def env(**kw: str) -> dict[str, str]:
    return {**BASE, **kw}


def test_header_mode_defaults() -> None:
    s = load(env(CALIBRE_WEB_AUTH_MODE="header", CALIBRE_WEB_USER="reader"))
    assert s.auth == HeaderAuth(user="reader", header="Remote-User")
    assert s.url == "http://calibre-web:8083"
    assert (s.listen_host, s.listen_port) == ("0.0.0.0", 8080)


def test_header_mode_custom_header_and_listen() -> None:
    s = load(
        env(
            CALIBRE_WEB_AUTH_MODE="Header",
            CALIBRE_WEB_USER="reader",
            CALIBRE_WEB_AUTH_HEADER="X-Forwarded-User",
            MCP_LISTEN="[::1]:9000",
        )
    )
    assert s.auth == HeaderAuth(user="reader", header="X-Forwarded-User")
    assert (s.listen_host, s.listen_port) == ("::1", 9000)


def test_form_mode_password() -> None:
    s = load(env(CALIBRE_WEB_AUTH_MODE="form", CALIBRE_WEB_USER="reader", CALIBRE_WEB_PASSWORD="pw"))
    assert s.auth == FormAuth(user="reader", password="pw")
    assert "pw" not in repr(s) and "0123456789abcdef" not in repr(s)


def test_form_mode_password_file(tmp_path: Path) -> None:
    f = tmp_path / "pw"
    f.write_text("from-a-file\n")
    s = load(env(CALIBRE_WEB_AUTH_MODE="form", CALIBRE_WEB_USER="reader", CALIBRE_WEB_PASSWORD_FILE=str(f)))
    assert s.auth == FormAuth(user="reader", password="from-a-file")


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ({}, "CALIBRE_WEB_AUTH_MODE must be"),
        ({"CALIBRE_WEB_AUTH_MODE": "both", "CALIBRE_WEB_USER": "reader"}, "CALIBRE_WEB_AUTH_MODE must be"),
        ({"CALIBRE_WEB_AUTH_MODE": "header"}, "CALIBRE_WEB_USER must be set"),
        (
            {"CALIBRE_WEB_AUTH_MODE": "header", "CALIBRE_WEB_USER": "reader", "CALIBRE_WEB_PASSWORD": "pw"},
            "configure exactly one mode",
        ),
        (
            {
                "CALIBRE_WEB_AUTH_MODE": "form",
                "CALIBRE_WEB_USER": "reader",
                "CALIBRE_WEB_PASSWORD": "pw",
                "CALIBRE_WEB_AUTH_HEADER": "Remote-User",
            },
            "configure exactly one mode",
        ),
        ({"CALIBRE_WEB_AUTH_MODE": "form", "CALIBRE_WEB_USER": "reader"}, "needs CALIBRE_WEB_PASSWORD"),
        (
            {
                "CALIBRE_WEB_AUTH_MODE": "form",
                "CALIBRE_WEB_USER": "reader",
                "CALIBRE_WEB_PASSWORD": "pw",
                "CALIBRE_WEB_PASSWORD_FILE": "/x",
            },
            "not both",
        ),
        (
            {"CALIBRE_WEB_AUTH_MODE": "form", "CALIBRE_WEB_USER": "reader", "CALIBRE_WEB_PASSWORD_FILE": "/nonexistent/pw"},
            "cannot be read",
        ),
        (
            {"CALIBRE_WEB_AUTH_MODE": "header", "CALIBRE_WEB_USER": "reader", "CALIBRE_WEB_AUTH_HEADER": "Bad Header:"},
            "header name",
        ),
        ({"CALIBRE_WEB_AUTH_MODE": "header", "CALIBRE_WEB_USER": "reader\r\nX-Evil: 1"}, "single line"),
    ],
)
def test_refuses(extra: dict[str, str], needle: str) -> None:
    with pytest.raises(ConfigError, match=needle):
        load(env(**extra))


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"MCP_BEARER_TOKEN": ""}, "MCP_BEARER_TOKEN must be set"),
        ({"MCP_BEARER_TOKEN": "short"}, "MCP_BEARER_TOKEN must be set"),
        ({"CALIBRE_WEB_URL": ""}, "CALIBRE_WEB_URL must be set"),
        ({"CALIBRE_WEB_URL": "calibre-web:8083"}, "http:// or https://"),
        ({"CALIBRE_WEB_URL": "ftp://calibre-web"}, "http:// or https://"),
        ({"CALIBRE_WEB_URL": "http://user:pw@calibre-web"}, "must not carry credentials"),
        ({"CALIBRE_WEB_URL": "http://calibre-web/?x=1"}, "query or fragment"),
        ({"MCP_LISTEN": "8080"}, "host:port"),
        ({"MCP_LISTEN": "0.0.0.0:99999"}, "TCP port"),
    ],
)
def test_refuses_server_settings(over: dict[str, str], needle: str) -> None:
    with pytest.raises(ConfigError, match=needle):
        load({**env(CALIBRE_WEB_AUTH_MODE="header", CALIBRE_WEB_USER="reader"), **over})


def test_url_keeps_a_path_prefix() -> None:
    s = load(env(CALIBRE_WEB_AUTH_MODE="header", CALIBRE_WEB_USER="reader", CALIBRE_WEB_URL="https://books.example.org/calibre/"))
    assert s.url == "https://books.example.org/calibre"
