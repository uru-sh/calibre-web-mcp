"""Settings from the environment. Anything ambiguous refuses to start."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

MIN_TOKEN = 16
DEFAULT_LISTEN = "0.0.0.0:8080"
DEFAULT_HEADER = "Remote-User"
MODES = ("header", "form")
# RFC 9110 field-name: a token.
_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class HeaderAuth:
    """Calibre-Web's reverse-proxy login: the header names the user."""

    user: str
    header: str

    def describe(self) -> str:
        return f"reverse-proxy header {self.header}"


@dataclass(frozen=True)
class FormAuth:
    """Calibre-Web's own login form, then its session cookie."""

    user: str
    password: str = field(repr=False)

    def describe(self) -> str:
        return "form login"


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    listen_host: str
    listen_port: int
    url: str
    auth: HeaderAuth | FormAuth


def _port(name: str, value: str) -> int:
    if not value.strip().isdigit() or not 0 < int(value) < 65536:
        raise ConfigError(f"{name} must be a TCP port")
    return int(value)


def _listen(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not host:
        raise ConfigError("MCP_LISTEN must be host:port")
    return host.strip("[]"), _port("MCP_LISTEN", port)


def _url(value: str) -> str:
    value = value.strip()
    if not value:
        raise ConfigError("CALIBRE_WEB_URL must be set, e.g. http://calibre-web:8083")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("CALIBRE_WEB_URL must be an http:// or https:// URL")
    if parts.username or parts.password:
        raise ConfigError("CALIBRE_WEB_URL must not carry credentials; use the CALIBRE_WEB_* auth variables")
    if parts.query or parts.fragment:
        raise ConfigError("CALIBRE_WEB_URL must not have a query or fragment")
    return value.rstrip("/")


def _clean(name: str, value: str) -> str:
    if any(c in value for c in "\r\n\0"):
        raise ConfigError(f"{name} must be a single line")
    return value


def _password(env: Mapping[str, str]) -> str:
    direct = env.get("CALIBRE_WEB_PASSWORD", "")
    path = env.get("CALIBRE_WEB_PASSWORD_FILE", "").strip()
    if direct and path:
        raise ConfigError("set CALIBRE_WEB_PASSWORD or CALIBRE_WEB_PASSWORD_FILE, not both")
    if path:
        try:
            direct = Path(path).read_text().rstrip("\r\n")
        except OSError as exc:
            raise ConfigError(f"CALIBRE_WEB_PASSWORD_FILE cannot be read: {exc.strerror}") from None
    if not direct:
        raise ConfigError("CALIBRE_WEB_AUTH_MODE=form needs CALIBRE_WEB_PASSWORD or CALIBRE_WEB_PASSWORD_FILE")
    return _clean("the Calibre-Web password", direct)


def load_auth(env: Mapping[str, str]) -> HeaderAuth | FormAuth:
    """Exactly one way to log in to Calibre-Web, or ConfigError."""
    mode = env.get("CALIBRE_WEB_AUTH_MODE", "").strip().lower()
    if mode not in MODES:
        raise ConfigError(
            "CALIBRE_WEB_AUTH_MODE must be 'header' (Calibre-Web's reverse-proxy login: a header names the user) "
            "or 'form' (the login form, with CALIBRE_WEB_PASSWORD)"
        )
    user = _clean("CALIBRE_WEB_USER", env.get("CALIBRE_WEB_USER", "").strip())
    if not user:
        raise ConfigError("CALIBRE_WEB_USER must be set: the Calibre-Web user this server acts as")
    password_given = bool(env.get("CALIBRE_WEB_PASSWORD", "") or env.get("CALIBRE_WEB_PASSWORD_FILE", "").strip())
    header_given = bool(env.get("CALIBRE_WEB_AUTH_HEADER", "").strip())
    if mode == "header":
        if password_given:
            raise ConfigError(
                "CALIBRE_WEB_AUTH_MODE=header but a password is set: configure exactly one mode "
                "(unset CALIBRE_WEB_PASSWORD/CALIBRE_WEB_PASSWORD_FILE, or use CALIBRE_WEB_AUTH_MODE=form)"
            )
        header = env.get("CALIBRE_WEB_AUTH_HEADER", "").strip() or DEFAULT_HEADER
        if not _TOKEN.match(header):
            raise ConfigError("CALIBRE_WEB_AUTH_HEADER must be an HTTP header name")
        return HeaderAuth(user=user, header=header)
    if header_given:
        raise ConfigError(
            "CALIBRE_WEB_AUTH_MODE=form but CALIBRE_WEB_AUTH_HEADER is set: configure exactly one mode "
            "(unset CALIBRE_WEB_AUTH_HEADER, or use CALIBRE_WEB_AUTH_MODE=header)"
        )
    return FormAuth(user=user, password=_password(env))


def load(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    token = env.get("MCP_BEARER_TOKEN", "")
    if len(token) < MIN_TOKEN:
        raise ConfigError(f"MCP_BEARER_TOKEN must be set (at least {MIN_TOKEN} characters)")
    host, port = _listen(env.get("MCP_LISTEN", DEFAULT_LISTEN))
    url = _url(env.get("CALIBRE_WEB_URL", ""))
    return Settings(token=token, listen_host=host, listen_port=port, url=url, auth=load_auth(env))
