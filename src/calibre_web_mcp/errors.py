"""Typed errors. Every failure a tool reports has a `kind` the model can act on.

The message is this server's own text. Anything Calibre-Web said (the text of a
message, a response body, the answer of its send route) goes under the
error's "untrusted" key instead, through `upstream_text`."""

from __future__ import annotations

from typing import Any

UPSTREAM_TEXT_LIMIT = 300


def upstream_text(**texts: str | None) -> dict[str, Any]:
    """Text Calibre-Web sent, for an error's detail or a result: {"untrusted": {...}}, or {} when it sent none."""
    said = {key: text.strip()[:UPSTREAM_TEXT_LIMIT] for key, text in texts.items() if text and text.strip()}
    return {"untrusted": said} if said else {}


class CalibreError(Exception):
    """Base of every error a tool returns to the model."""

    kind = "error"

    def __init__(self, message: str, **detail: Any) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": self.kind, "message": self.message}
        out.update(self.detail)
        return out


class Unavailable(CalibreError):
    """Calibre-Web refused the connection, timed out, or answered 5xx.

    `outcome="unknown"` when a write was already on the wire."""

    kind = "calibre_unavailable"


class AuthFailed(CalibreError):
    """Calibre-Web did not accept this server's credentials."""

    kind = "auth_failed"


class NotFound(CalibreError):
    kind = "not_found"


class InvalidArgument(CalibreError):
    kind = "invalid_argument"


class Forbidden(CalibreError):
    """Calibre-Web's permissions for this user do not allow it."""

    kind = "forbidden"


class NoEreader(CalibreError):
    """The Calibre-Web user has no e-reader address in their profile."""

    kind = "no_ereader_address"


class NoSendableFormat(CalibreError):
    kind = "no_sendable_format"


class AlreadyQueued(CalibreError):
    """A send of this book is already waiting or running."""

    kind = "already_queued"


class SendFailed(CalibreError):
    """Calibre-Web refused to queue the e-mail."""

    kind = "send_failed"


class UpstreamError(CalibreError):
    """Calibre-Web answered something this server does not understand."""

    kind = "upstream_error"
