"""Tool definitions: names, descriptions, input schemas, annotations.

Each description says first what the tool does to the world: a read says it
changes nothing; a write says what it changes and how, or whether, it can be
undone. The annotations say the same to a client:

- reads are readOnly and closed-world (this one library);
- set_read_status, create_shelf and add_to_shelf change state in ways the
  same tools or the web UI can reverse, and are idempotent;
- remove_from_shelf is destructive: it deletes the book's entry on the
  shelf, and putting it back puts it at the end of the shelf's order;
- send_to_ereader is destructive, open-world and not idempotent: it e-mails
  the file out of the library, an e-mail cannot be recalled, and each call
  sends another."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import jsonschema
from mcp import types

from .service import DESCRIPTION_LIMIT, DESCRIPTION_MAX, SORTS, Library

BOOK_ID = {"type": "integer", "minimum": 1, "description": "A book id returned by another tool."}
SHELF_ID = {"type": "integer", "minimum": 1, "description": "A shelf id returned by list_shelves (not a magic shelf's)."}


def _schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


def _ann(title: str, read_only: bool, destructive: bool, idempotent: bool, open_world: bool = False) -> types.ToolAnnotations:
    return types.ToolAnnotations(
        title=title,
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )


READ = dict(read_only=True, destructive=False, idempotent=True)


@dataclass(frozen=True)
class ToolSpec:
    tool: types.Tool
    call: Callable[[Library, dict[str, Any]], Awaitable[dict[str, Any]]]
    validator: jsonschema.protocols.Validator

    def problem(self, arguments: dict[str, Any]) -> str | None:
        """What is wrong with the arguments by the tool's input schema, or None when they fit."""
        err = jsonschema.exceptions.best_match(self.validator.iter_errors(arguments))
        return None if err is None else err.message


def _tool(
    name: str,
    description: str,
    schema: dict[str, Any],
    annotations: types.ToolAnnotations,
    call: Callable[[Library, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> ToolSpec:
    validator = jsonschema.validators.validator_for(schema)
    validator.check_schema(schema)
    tool = types.Tool(name=name, description=description, input_schema=schema, annotations=annotations)
    return ToolSpec(tool, call, validator(schema))


TOOLS: list[ToolSpec] = [
    _tool(
        "search_books",
        "Read-only: finds books in the Calibre-Web library, or lists the whole library when there is no query; "
        "changes nothing. Calibre-Web matches the query as one piece of text inside a title, a tag, a series or a "
        "publisher, or as words that all appear in the authors' names; it does not combine fields, so "
        '"dune herbert" finds nothing while "dune" or "frank herbert" do. Search for a title fragment or an author '
        "on its own. Sorted by date added, newest first, unless sort says otherwise. Paged: pass next_offset as "
        "offset for more. Each book has its id, series number, languages, whether this user has read it and the "
        "date it was added, and under 'untrusted' its title, authors, series, tags and publisher. get_book has "
        "formats, shelves and the description.",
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
        "Read-only: the books added to the library most recently, newest first, each shaped as in search_books; changes nothing.",
        _schema({"limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "Default 10."}}),
        _ann("Recently added books", **READ),
        lambda lib, a: lib.recent_books(a),
    ),
    _tool(
        "get_book",
        "Read-only: one book in full; changes nothing. Its id, series number, languages, publication date, date "
        "added, rating (0-5), formats with sizes, whether this user has read or archived it, the shelves it is on "
        "(each with its id, and its name under that shelf's 'untrusted'), and whether an e-reader address is "
        "configured with the formats that can be sent to it. Under 'untrusted': the title, authors, series, tags, "
        "publishers and description (plain text, cut at max_description_chars; description_truncated says so).",
        _schema(
            {
                "book_id": BOOK_ID,
                "max_description_chars": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": DESCRIPTION_MAX,
                    "description": f"Default {DESCRIPTION_LIMIT}.",
                },
            },
            ["book_id"],
        ),
        _ann("Look up a book", **READ),
        lambda lib, a: lib.get_book(a),
    ),
    _tool(
        "set_read_status",
        "Changes this user's read flag on one book in Calibre-Web: read=true marks it read, read=false marks it "
        "unread, as the book page's Mark As Read does. Undo it by calling again with the opposite value. Nothing "
        "else about the book changes. A book already in that state is left alone (changed=false).",
        _schema({"book_id": BOOK_ID, "read": {"type": "boolean"}}, ["book_id", "read"]),
        _ann("Mark read or unread", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.set_read_status(a),
    ),
    _tool(
        "send_to_ereader",
        "E-mails the book file now, out of the library, to the e-reader address in this user's Calibre-Web profile "
        "(a Kindle's, for example). It cannot be undone: a sent e-mail cannot be recalled, and every call sends "
        "another. Call it only when the person asked for this book on their device. Sends the first format "
        "get_book lists as sendable unless format names another (e.g. EPUB, PDF, AZW; some are converted from MOBI "
        "or AZW3 first). Calibre-Web queues the e-mail and its background worker sends it, after any conversion: "
        "the result says it was queued, and get_send_status follows it. Refused while a send of the same book is "
        "still waiting or running (already_queued); fails with no_ereader_address when the profile has no "
        "e-reader address.",
        _schema(
            {
                "book_id": BOOK_ID,
                "format": {
                    "type": "string",
                    "maxLength": 10,
                    "pattern": "^[A-Za-z0-9]+$",
                    "description": "One of get_book's sendable formats, e.g. EPUB. Default: the first one.",
                },
            },
            ["book_id"],
        ),
        _ann("Send to e-reader", read_only=False, destructive=True, idempotent=False, open_world=True),
        lambda lib, a: lib.send_to_ereader(a),
    ),
    _tool(
        "get_send_status",
        "Read-only: this user's recent Calibre-Web tasks, newest first; changes nothing. E-mails to the e-reader and "
        "conversions, each with its task_id, book_id, status (waiting, started, finished, failed, ended, "
        "cancelled), progress and start time, and under 'untrusted' its kind, description and error. Optionally "
        "only the ones for one book. Calibre-Web keeps these in memory, so a restart clears them.",
        _schema({"book_id": BOOK_ID}),
        _ann("E-reader send status", **READ),
        lambda lib, a: lib.get_send_status(a),
    ),
    _tool(
        "list_shelves",
        "Read-only: the shelves this user can see, their own and public ones; changes nothing. Each has its id, "
        "whether it is public, its book count and, under 'untrusted', its name (public shelves are named by other "
        "users). Also the magic shelves: rule-based lists such as unread books, which no tool can change.",
        _schema({}),
        _ann("List shelves", **READ),
        lambda lib, a: lib.list_shelves(a),
    ),
    _tool(
        "get_shelf",
        "Read-only: the books on a shelf, a page at a time (pass next_page as page for more), in the order the user "
        "last chose for shelves in the web UI; changes nothing. Each book has its id, series number and whether "
        "this user has read it, and under 'untrusted' its title, authors and series. Author names may be shortened "
        "here; get_book has them in full.",
        _schema({"shelf_id": SHELF_ID, "page": {"type": "integer", "minimum": 1, "maximum": 10000}}, ["shelf_id"]),
        _ann("Books on a shelf", **READ),
        lambda lib, a: lib.get_shelf(a),
    ),
    _tool(
        "create_shelf",
        "Creates a new, empty shelf in Calibre-Web, private to this user unless public=true (a public shelf is "
        "visible to every user, and making one needs Calibre-Web's shelf-editing permission). No tool here deletes "
        "a shelf: undoing this means deleting the shelf in Calibre-Web's web UI. If a shelf with this name and "
        "visibility already exists, nothing is created and that shelf is returned (created=false).",
        _schema({"name": {"type": "string", "minLength": 1, "maxLength": 200}, "public": {"type": "boolean"}}, ["name"]),
        _ann("Create a shelf", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.create_shelf(a),
    ),
    _tool(
        "add_to_shelf",
        "Puts a book on a shelf, at the end of the shelf's own order; the book itself does not change. Undo it with "
        "remove_from_shelf. A book already on the shelf is left alone (changed=false).",
        _schema({"shelf_id": SHELF_ID, "book_id": BOOK_ID}, ["shelf_id", "book_id"]),
        _ann("Add to shelf", read_only=False, destructive=False, idempotent=True),
        lambda lib, a: lib.add_to_shelf(a),
    ),
    _tool(
        "remove_from_shelf",
        "Takes a book off a shelf; the book stays in the library and on its other shelves. Undo it with "
        "add_to_shelf, which puts the book back at the end of the shelf's own order rather than where it was. A "
        "book not on the shelf is left alone (changed=false).",
        _schema({"shelf_id": SHELF_ID, "book_id": BOOK_ID}, ["shelf_id", "book_id"]),
        _ann("Remove from shelf", read_only=False, destructive=True, idempotent=True),
        lambda lib, a: lib.remove_from_shelf(a),
    ),
]

BY_NAME = {t.tool.name: t for t in TOOLS}
