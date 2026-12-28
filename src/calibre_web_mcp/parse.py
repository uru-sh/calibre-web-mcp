"""Calibre-Web's API answers in the shapes the tools return."""

from __future__ import annotations

import html
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any

from .errors import UpstreamError

TASK_STATUS = {0: "waiting", 1: "failed", 2: "started", 3: "finished", 4: "ended", 5: "cancelled"}
ACTIVE = ("waiting", "started")

_BOOK_HREF = re.compile(r"/book/(\d+)\b")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_BLOCKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "pre", "section", "article", "table", "br"}
_HIDDEN = {"script", "style", "template", "noscript"}


def number(value: Any) -> int | float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


def iso_time(value: Any) -> str | None:
    """A timestamp as ISO 8601, to the second."""
    try:
        return datetime.fromisoformat(value).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return None


def file_size(size: int) -> str:
    """10702067 as "10.2 MiB", the way Calibre-Web's pages show it."""
    if size < 1024:
        return f"{size} Bytes"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB"):
        value /= 1024
        if value < 1024 or unit == "GiB":
            break
    return f"{value:.1f} {unit}"


# ---- HTML inside a value (descriptions, task messages) -----------------------


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in _HIDDEN:
            self._hidden += 1
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN:
            self._hidden = max(0, self._hidden - 1)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def plain_text(fragment: Any) -> str:
    """The text of an HTML fragment, one line per block."""
    parser = _Text()
    parser.feed(str(fragment or ""))
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def description(fragment: Any, limit: int) -> tuple[str, bool]:
    """A book's description as plain text, and whether it was cut at `limit`."""
    text = plain_text(fragment)
    if len(text) > limit:
        return text[:limit].rstrip() + "…", True
    return text, False


# ---- books -------------------------------------------------------------------


def items(doc: Any, key: str = "items") -> list[dict[str, Any]]:
    rows = doc.get(key) if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise UpstreamError("a list from Calibre-Web has an unexpected shape")
    return rows


def _id(doc: dict[str, Any]) -> int:
    if not isinstance(doc.get("id"), int):
        raise UpstreamError("something in Calibre-Web's answer has no id")
    return doc["id"]


def book_ids(doc: Any) -> tuple[int, list[int]]:
    """(total, ids on this page) of a book list."""
    return int(doc.get("total") or 0), [_id(row) for row in items(doc)]


def _names(doc: dict[str, Any], key: str) -> list[str]:
    return [str(entry["name"]) for entry in doc.get(key) or []]


def book(doc: dict[str, Any]) -> dict[str, Any]:
    """What a list and get_book both say about a book, from /books/<id>."""
    out: dict[str, Any] = {"id": _id(doc), "title": str(doc.get("title") or ""), "authors": _names(doc, "authors")}
    if doc.get("series"):
        out["series"] = str(doc["series"]["name"])
        out["series_index"] = number(doc.get("series_index"))
    for key in ("tags", "languages", "publishers"):
        if names := _names(doc, key):
            out[key] = names
    out["read"] = doc.get("read") is True
    out["archived"] = doc.get("archived") is True
    if added := iso_time(doc.get("date_added")):
        out["added"] = added
    return out


def list_row(doc: dict[str, Any]) -> dict[str, Any]:
    out = book(doc)
    if publishers := out.pop("publishers", None):
        out["publisher"] = ", ".join(publishers)
    if not out["archived"]:
        del out["archived"]
    return out


def shelf_book(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"id": _id(row), "title": str(row.get("title") or ""), "authors": row.get("authors") or []}
    if row.get("series"):
        out["series"] = str(row["series"])
        out["series_index"] = number(row.get("series_index"))
    out["read"] = row.get("read") is True
    return out


def formats(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"format": str(f["format"]), "size": file_size(int(f["size_bytes"])), "bytes": int(f["size_bytes"])}
        for f in doc.get("formats") or []
    ]


# ---- shelves -----------------------------------------------------------------


def shelf(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _id(doc),
        "name": str(doc.get("name") or ""),
        "public": doc.get("is_public") is True,
        "books": int(doc.get("count") or 0),
    }


# ---- tasks -------------------------------------------------------------------


def tasks(rows: list[dict[str, Any]], user: str) -> list[dict[str, Any]]:
    """This user's tasks (an admin sees everyone's; the others are dropped)."""
    out = []
    for t in rows:
        if html.unescape(str(t.get("user", ""))).casefold() != user.casefold():
            continue
        # "E-mail: <a href="/book/164">Title</a> send to eReader"
        raw = str(t.get("taskMessage") or "")
        text = " ".join(plain_text(raw).split())
        kind, _, rest = text.partition(": ")
        link = _BOOK_HREF.search(raw)
        progress = _NUMBER.search(str(t.get("progress") or ""))
        task: dict[str, Any] = {
            "task_id": str(t.get("task_id") or ""),
            "kind": kind if rest else "task",
            "book_id": int(link.group(1)) if link else None,
            "description": rest or text,
            "status": TASK_STATUS.get(t.get("stat"), "unknown"),
            "progress_percent": number(progress.group()) if progress else None,
        }
        if t.get("starttime"):
            task["started"] = str(t["starttime"])
        if t.get("runtime"):
            task["runtime"] = " ".join(str(t["runtime"]).split())
        if t.get("error"):
            task["error"] = str(t["error"])[:500]
        out.append(task)
    return out
