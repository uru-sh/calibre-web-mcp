"""Tool definitions: names, descriptions, input schemas, annotations.

Annotations are honest so a client can ask before the ones that matter:
reads are readOnly; read status and shelf membership change state
reversibly and idempotently; creating a shelf is additive; sending to the
e-reader e-mails a book out of the library and cannot be taken back."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from mcp import types

from .service import SORTS, Library

BOOK_ID = {"type": "integer", "minimum": 1, "description": "A book id returned by another tool."}
SHELF_ID = {"type": "integer", "minimum": 1, "description": "A shelf id returned by list_shelves (not a magic shelf's)."}


def _schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


def _ann(title: str, read_only: bool, destructive: bool, idempotent: bool, open_world: bool = False) -> types.ToolAnnotations:
    return types.ToolAnnotations(
        title=title,
        readOnlyHint=read_only,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=open_world,
    )


READ = dict(read_only=True, destructive=False, idempotent=True)


@dataclass(frozen=True)
class ToolSpec:
    tool: types.Tool
    call: Callable[[Library, dict[str, Any]], Awaitable[dict[str, Any]]]


def _tool(
    name: str,
    description: str,
    schema: dict[str, Any],
    annotations: types.ToolAnnotations,
    call: Callable[[Library, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> ToolSpec:
    return ToolSpec(types.Tool(name=name, description=description, inputSchema=schema, annotations=annotations), call)


TOOLS: list[ToolSpec] = [
    _tool(
        "search_books",
        "Find books in the library, or list the whole library with no query. Calibre-Web matches the query as "
        "one piece of text inside a title, a tag, a series or a publisher, or as words that all appear in the "
        'authors\' names; it does not combine fields, so "dune herbert" finds nothing while "dune" or "frank '
        'herbert" do. Search for a title fragment or an author on its own. Sorted by date added, newest first, '
        "unless sort says otherwise. Paged: pass next_offset as offset for more. Each book has its id, title, "
        "authors, series, tags, languages, whether this user has read it, and the date it was added; "
        "get_book has formats, shelves and the description.",
        _schema(
            {
                "query": {"type": "string", "maxLength": 200},
                "sort": {"type": "string", "enum": list(SORTS), "description": "Default 'added' (newest first)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Default 25."},
                "offset": {"type": "integer", "minimum": 0, "maximum": 1000000},
            }
        ),
        _ann("Search the library", **READ),
        lambda lib, a: lib.search_books(a),
    ),
    _tool(
        "recent_books",
        "The books added to the library most recently, newest first.",
        _schema({"limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "Default 10."}}),
        _ann("Recently added books", **READ),
        lambda lib, a: lib.recent_books(a),
    ),
    _tool(
        "get_book",
        "One book: title, authors, series and number, tags, languages, publisher, publication date, date added, "
        "rating (0-5), formats with sizes, whether this user has read it or archived it, the shelves it is on, "
        "whether an e-reader address is configured and which formats can be sent to it, and the description "
        "(plain text, capped).",
        _schema(
            {
                "book_id": BOOK_ID,
                "max_description_chars": {"type": "integer", "minimum": 0, "maximum": 50000, "description": "Default 6000."},
            },
            ["book_id"],
        ),
        _ann("Look up a book", **READ),
        lambda lib, a: lib.get_book(a),
    ),
    _tool(
        "set_read_status",
        "Mark a book read (read=true) or unread (read=false) for this user. Idempotent: a book already in that "
        "state is left alone (changed=false).",
        _schema({"book_id": BOOK_ID, "read": {"type": "boolean"}}, ["book_id", "read"]),
        _ann("Mark read or unread", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.set_read_status(a),
    ),
    _tool(
        "send_to_ereader",
        "E-mail a book to the e-reader address configured in this user's Calibre-Web profile (a Kindle, for "
        "example). Only when the person asked for this book on their device. Sends the first format get_book "
        "lists as sendable unless format names another (e.g. EPUB, PDF, AZW; some are converted from MOBI or AZW3 "
        "first). Calibre-Web queues the e-mail and sends it in the background: the result says it was queued, "
        "and get_send_status follows it. Refused while a send of the same book is still waiting or running; "
        "fails with no_ereader_address when the profile has no e-reader address.",
        _schema({"book_id": BOOK_ID, "format": {"type": "string", "maxLength": 10}}, ["book_id"]),
        _ann("Send to e-reader", read_only=False, destructive=True, idempotent=False, open_world=True),
        lambda lib, a: lib.send_to_ereader(a),
    ),
    _tool(
        "get_send_status",
        "This user's recent Calibre-Web tasks, newest first: e-mails to the e-reader and conversions, each with "
        "its status (waiting, started, finished, failed, ended, cancelled), progress and error. Optionally only "
        "the ones for one book. Calibre-Web keeps these in memory, so a restart clears them.",
        _schema({"book_id": BOOK_ID}),
        _ann("E-reader send status", **READ),
        lambda lib, a: lib.get_send_status(a),
    ),
    _tool(
        "list_shelves",
        "The shelves this user can see (their own and public ones) with their book counts, and the magic "
        "shelves (rule-based lists such as unread books; read-only: books cannot be added to or removed from them).",
        _schema({}),
        _ann("List shelves", **READ),
        lambda lib, a: lib.list_shelves(a),
    ),
    _tool(
        "get_shelf",
        "The books on a shelf, in the shelf's order, a page at a time (pass next_page as page for more). Author "
        "names may be shortened here; get_book has them in full.",
        _schema({"shelf_id": SHELF_ID, "page": {"type": "integer", "minimum": 1, "maximum": 10000}}, ["shelf_id"]),
        _ann("Books on a shelf", **READ),
        lambda lib, a: lib.get_shelf(a),
    ),
    _tool(
        "create_shelf",
        "Create a shelf, private to this user unless public=true (public shelves need Calibre-Web's shelf-editing "
        "permission). If a shelf with this name and visibility already exists, returns it (created=false).",
        _schema({"name": {"type": "string", "minLength": 1, "maxLength": 200}, "public": {"type": "boolean"}}, ["name"]),
        _ann("Create a shelf", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.create_shelf(a),
    ),
    _tool(
        "add_to_shelf",
        "Put a book on a shelf. Idempotent: a book already there is left alone (changed=false).",
        _schema({"shelf_id": SHELF_ID, "book_id": BOOK_ID}, ["shelf_id", "book_id"]),
        _ann("Add to shelf", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.add_to_shelf(a),
    ),
    _tool(
        "remove_from_shelf",
        "Take a book off a shelf. The book stays in the library. Idempotent: a book not on the shelf is left "
        "alone (changed=false).",
        _schema({"shelf_id": SHELF_ID, "book_id": BOOK_ID}, ["shelf_id", "book_id"]),
        _ann("Remove from shelf", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.remove_from_shelf(a),
    ),
]

BY_NAME = {t.tool.name: t for t in TOOLS}
