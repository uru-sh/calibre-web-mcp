"""Answers of Calibre-Web-Automated v5's API, for a mocked one.

Recorded from v5.0.0 (every key it sends, in its types), then given made-up
books, people and addresses: nothing here comes from a real library."""

from __future__ import annotations

import copy
from typing import Any

import httpx

API = "/api/v1"
ADDRESS = "reader@example.com"

BOOK: dict[str, Any] = {
    "added_by": None,
    "archived": False,
    "author_sort": "Writer, Ada",
    "authors": [{"id": 12, "name": "Ada Writer"}],
    "cover_srcset": "/cover/164/sm?c=1784600000 1x, /cover/164/md?c=1784600000 2x",
    "cover_url": "/cover/164/md?c=1784600000",
    "custom_columns": [],
    "date_added": "2026-07-21T05:23:52.400037+00:00",
    "description_html": "<div><p>Every light on the coast, <b>mapped</b>.</p></div>",
    "editable_columns": [],
    "formats": [
        {
            "converted_from": None,
            "download_url": "/download/164/epub/A Field Guide to Lighthouses - Ada Writer",
            "format": "EPUB",
            "plugin_reads": False,
            "read_url": "/read/164?format=epub",
            "size_bytes": 10702067,
        }
    ],
    "id": 164,
    "identifiers": [{"label": "ISBN", "type": "isbn", "url": "https://www.worldcat.org/isbn/0000000000", "val": "0000000000"}],
    "in_libraries": [],
    "languages": [{"id": "eng", "name": "English"}],
    "last_modified": "2026-07-21T05:24:10.120000+00:00",
    "pages": 274,
    "progress": None,
    "pubdate": "2026-06-09",
    "publishers": [{"id": 1, "name": "Example Press"}],
    "rating": 8,
    "read": False,
    "read_status": "unread",
    "reviews": {"average": None, "count": 0},
    "series": {"id": 4, "name": "Coastal Works"},
    "series_index": 2.0,
    "shelf_ids": [],
    "subtitle": None,
    "subtitle_column": None,
    "tags": [{"id": 1, "name": "Travel"}, {"id": 2, "name": "Maritime History"}],
    "title": "A Field Guide to Lighthouses",
    "title_sort": "Field Guide to Lighthouses, A",
}


def named(*names: str) -> list[dict[str, Any]]:
    return [{"id": i, "name": name} for i, name in enumerate(names, 1)]


def book(book_id: int = 164, **changes: Any) -> dict[str, Any]:
    """GET /books/<id>."""
    return {**copy.deepcopy(BOOK), "id": book_id, **changes}


def plain_book(book_id: int, title: str) -> dict[str, Any]:
    """A book with only what Calibre always has: no series, tags, publisher or rating."""
    return book(book_id, title=title, series=None, series_index=1.0, tags=[], publishers=[], rating=None)


def fmt(name: str, size: int = 1000) -> dict[str, Any]:
    return {**BOOK["formats"][0], "format": name, "size_bytes": size}


def row(book_id: int, title: str = "A Book", **changes: Any) -> dict[str, Any]:
    """A book in a list or on a shelf: fewer fields than GET /books/<id>, and flat."""
    return {
        "archived": False,
        "authors": ["Ada Writer"],
        "cover_srcset": "",
        "cover_url": f"/cover/{book_id}/md",
        "date_added": "2026-07-21T05:23:52.400037+00:00",
        "formats": ["EPUB"],
        "id": book_id,
        "last_modified": "2026-07-21T05:24:10.120000+00:00",
        "pages": 274,
        "progress": None,
        "read": False,
        "read_status": "unread",
        "series": None,
        "series_id": None,
        "series_index": 1.0,
        "title": title,
        **changes,
    }


def listing(ids: list[int], total: int | None = None, **params: Any) -> dict[str, Any]:
    """GET /books, /search and /table."""
    total = len(ids) if total is None else total
    per_page = params.get("per_page", 60)
    return {
        "items": [row(i, f"Book {i}") for i in ids],
        "page": params.get("page", 1),
        "pages": -(-total // per_page),
        "per_page": per_page,
        "sort": "new",
        "total": total,
    }


def shelf(shelf_id: int, name: str, count: int = 0, public: bool = False, **changes: Any) -> dict[str, Any]:
    return {
        "count": count,
        "id": shelf_id,
        "is_owner": True,
        "is_public": public,
        "kobo_sync": False,
        "name": name,
        **changes,
    }


def magic(shelf_id: int, name: str, count: int = 0) -> dict[str, Any]:
    rule = {"field": "read_status", "id": "read_status", "input": "radio", "operator": "equal", "type": "integer", "value": 2}
    return {
        **shelf(shelf_id, name, count),
        "icon": "📖",
        "is_system": True,
        "rules": {"condition": "AND", "rules": [rule]},
    }


def shelf_page(of: dict[str, Any], rows: list[dict[str, Any]], page: int = 1, pages: int = 1) -> dict[str, Any]:
    """GET /shelves/<id>."""
    return {**of, "books": {"items": rows, "page": page, "pages": pages, "per_page": 60, "total": of["count"]}, "sort": "stored"}


def ereaders(*options: tuple[str, int], emails: tuple[str, ...] = (ADDRESS,), can_send: bool = True) -> dict[str, Any]:
    """GET /ereaders?book_id=."""
    return {
        "allow_additional_emails": True,
        "book_id": 164,
        "can_send": can_send,
        "emails": list(emails),
        "ereaders": [{"address": e, "label": e} for e in emails],
        "formats": [{"convert": c, "format": f, "text": f"Send {f} to eReader"} for f, c in options],
        "mail_configured": True,
        "subject": "",
    }


def task(user: str, book_id: int, title: str, stat: int, error: str = "", kind: str = "E-mail") -> dict[str, Any]:
    names = {0: "Waiting", 1: "Failed", 2: "Started", 3: "Finished", 4: "Ended", 5: "Cancelled"}
    return {
        "error": error,
        "is_cancellable": False,
        "progress": "100 %" if stat == 3 else "0 %",
        "recipient": ADDRESS,
        "runtime": " 3s",
        "starttime": "2026-11-04 21:10",
        "stat": stat,
        "status": names[stat],
        "taskMessage": f'{kind}: <a href="/book/{book_id}">{title}</a> send to eReader',
        "task_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
        "user": user,
    }


def queued(*tasks: dict[str, Any], fmt: str = "Epub", convert: int = 0) -> httpx.Response:
    """POST /books/<id>/send."""
    doc = {"queued": True, "book_id": 164, "format": fmt, "convert": convert, "recipients": [ADDRESS], "tasks": list(tasks)}
    return httpx.Response(202, json=doc)


# ---- responses ---------------------------------------------------------------


def ok(doc: Any, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(status, json=doc, headers=headers)


def items(*entries: dict[str, Any]) -> httpx.Response:
    return ok({"items": list(entries)})


def error(status: int, code: str, message: str = "") -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}})


def csrf(token: str = "tok", **headers: str) -> httpx.Response:
    return ok({"csrf_token": token}, **headers)


def unauthorized() -> httpx.Response:
    return error(401, "unauthorized", "Authentication required")


def html_page(status: int, title: str = "Bad Request") -> httpx.Response:
    """Calibre-Web's own error page: what a missing or stale CSRF token gets."""
    text = f'<!DOCTYPE html><html class="http-error"><head><title>{status} {title}</title></head><body></body></html>'
    return httpx.Response(status, text=text, headers={"content-type": "text/html; charset=utf-8"})
