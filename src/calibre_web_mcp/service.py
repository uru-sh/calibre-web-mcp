"""The library operations behind the tools, on Calibre-Web-Automated v5's JSON API.

Every route is one the web UI itself uses, called as that user, so
Calibre-Web's permissions (download, public shelves, tag restrictions)
apply unchanged. Nothing here deletes a book, edits metadata or touches
users or settings. Only ids, checked to be integers, go into a URL's path.

Every text written by someone other than the person using the tools goes
under an "untrusted" key in the result: book titles, authors, series,
tags, publishers and descriptions (library metadata, much of it fetched
from the internet), shelf names (public shelves are named by other users;
the user's own go the same way, so there is one rule), task descriptions
and errors, and whatever Calibre-Web itself said back. Ids, counts, flags,
dates, ratings, formats, sizes and language names (Calibre-Web's own names
for ISO language codes) stay outside it."""

from __future__ import annotations

import asyncio
from typing import Any

from . import parse
from .client import CalibreWeb, refusal
from .errors import (
    AlreadyQueued,
    Forbidden,
    InvalidArgument,
    NoEreader,
    NoSendableFormat,
    NotFound,
    SendFailed,
    Unavailable,
    UpstreamError,
    upstream_text,
)

DESCRIPTION_LIMIT = 6000
DESCRIPTION_MAX = 8000
# Our sort names to those of /books and /search. Neither sorts the library by
# series name; only the table behind the web UI's book editor does.
SORTS = {"added": "new", "title": "abc", "author": "authaz", "series": None}
CONVERTED_FROM = {1: "MOBI", 2: "AZW3"}
# How many books of a list are looked up at the same time.
LOOKUPS = 8

# The keys of each kind of item whose text goes under "untrusted".
BOOK_TEXT = ("title", "authors", "series", "tags", "publisher", "publishers")
SHELF_TEXT = ("name",)
# A task's kind is the label before the first ": " of Calibre-Web's task
# message, which also carries the book's title: it is cut from that text.
TASK_TEXT = ("kind", "description", "error")

NO_DOWNLOAD = "this Calibre-Web user lacks the download permission, which sending to an e-reader needs"
NO_ADDRESS = "this Calibre-Web user has no e-reader address: it is set in Calibre-Web's profile page (eReader email)"


# ---- shaping results ---------------------------------------------------------


def split_untrusted(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """`item` with the values under `keys` moved under "untrusted" (left out when there are none)."""
    out = {k: v for k, v in item.items() if k not in keys}
    said = {k: item[k] for k in keys if k in item}
    if said:
        out["untrusted"] = said
    return out


def _shelf(doc: dict[str, Any]) -> dict[str, Any]:
    return split_untrusted(parse.shelf(doc), SHELF_TEXT)


def _task(task: dict[str, Any]) -> dict[str, Any]:
    return split_untrusted(task, TASK_TEXT)


def _sendable(option: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"format": str(option["format"]).upper()}
    if option["convert"] in CONVERTED_FROM:
        out["converted_from"] = CONVERTED_FROM[option["convert"]]
    return out


def _refused(what: str, status: int, doc: dict[str, Any]) -> UpstreamError:
    return UpstreamError(f"Calibre-Web did not {what} (HTTP {status})", **upstream_text(reason=refusal(doc)[1]))


class Library:
    def __init__(self, calibre: CalibreWeb) -> None:
        self.cw = calibre

    async def health(self) -> tuple[bool, str]:
        return await self.cw.health()

    # ---- the catalogue ----------------------------------------------------

    async def _ids(self, sort: str, query: str | None, page: int, per_page: int) -> tuple[int, list[int]]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if query:
            params["q"] = query
        if sort == "series":
            status, doc = await self.cw.call("GET", "/table", {**params, "sort": "series", "order": "asc"})
            if status == 403:
                raise Forbidden("sorting by series needs Calibre-Web's edit permission for this user; use another sort")
            if status != 200:
                raise _refused("list the books", status, doc)
        else:
            doc = await self.cw.get("/search" if query else "/books", {**params, "sort": SORTS[sort]})
        return parse.book_ids(doc)

    async def _list(self, sort: str, query: str | None, offset: int, limit: int) -> tuple[int, int, list[dict[str, Any]]]:
        """(total, rows the list held, books). The API pages by number, so an
        offset between two pages takes both. Its rows have no tags, languages
        or publisher, so each book is looked up."""
        page, skip = offset // limit + 1, offset % limit
        total, ids = await self._ids(sort, query, page, limit)
        ids = ids[skip:]
        if skip and page * limit < total:
            ids += (await self._ids(sort, query, page + 1, limit))[1][:skip]
        slots = asyncio.Semaphore(LOOKUPS)

        async def look_up(book_id: int) -> dict[str, Any] | None:
            async with slots:
                try:
                    return split_untrusted(parse.list_row(await self._book(book_id)), BOOK_TEXT)
                except NotFound:
                    return None  # deleted since the list was read

        books = await asyncio.gather(*(look_up(i) for i in ids))
        return total, len(ids), [b for b in books if b is not None]

    async def search_books(self, args: dict[str, Any]) -> dict[str, Any]:
        query = " ".join(str(args.get("query") or "").split()) or None
        sort = args.get("sort", "added")
        if sort not in SORTS:
            raise InvalidArgument(f"sort must be one of {', '.join(SORTS)}")
        offset, limit = int(args.get("offset", 0)), int(args.get("limit", 25))
        total, listed, books = await self._list(sort, query, offset, limit)
        out: dict[str, Any] = {"total": total, "offset": offset, "books": books}
        if query:
            out["query"] = query
        if listed and offset + listed < total:
            out["next_offset"] = offset + listed
        return out

    async def recent_books(self, args: dict[str, Any]) -> dict[str, Any]:
        total, _, books = await self._list("added", None, 0, int(args.get("limit", 10)))
        return {"total": total, "books": books}

    # ---- one book ---------------------------------------------------------

    async def _book(self, book_id: int) -> dict[str, Any]:
        return await self.cw.get(f"/books/{book_id}", missing=f"no book {book_id} in this library (or not visible to this user)")

    async def _ereader(self, book_id: int) -> dict[str, Any]:
        """The user's addresses (never returned by a tool) and what of this book can be sent."""
        return await self.cw.get("/ereaders", {"book_id": book_id}, missing=f"no book {book_id} in this library")

    async def get_book(self, args: dict[str, Any]) -> dict[str, Any]:
        book_id = int(args["book_id"])
        doc = await self._book(book_id)
        ereader = await self._ereader(book_id)
        out = split_untrusted(parse.book(doc), BOOK_TEXT)
        if doc.get("pubdate"):
            out["published"] = doc["pubdate"]
        if doc.get("rating"):
            out["rating"] = parse.number(doc["rating"] / 2)  # Calibre stores half stars, 0-10
        out["formats"] = parse.formats(doc)
        on = set(doc.get("shelf_ids") or [])
        shelves = parse.items(await self.cw.get("/shelves")) if on else []
        out["shelves"] = [split_untrusted({"id": s["id"], "name": s["name"]}, SHELF_TEXT) for s in shelves if s["id"] in on]
        out["ereader"] = {
            "address_configured": bool(ereader["emails"]),
            "sendable_formats": [_sendable(o) for o in ereader["formats"]] if ereader["can_send"] else [],
        }
        limit = min(int(args.get("max_description_chars", DESCRIPTION_LIMIT)), DESCRIPTION_MAX)
        text, cut = parse.description(doc.get("description_html"), limit)
        if text:
            out["untrusted"]["description"] = text
            if cut:
                out["description_truncated"] = True
        return out

    async def set_read_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Reads the state first: writing "unread" over a book in progress
        would throw its progress away, and it is unread already."""
        book_id, want = int(args["book_id"]), bool(args["read"])
        if ((await self._book(book_id)).get("read") is True) == want:
            return {"book_id": book_id, "read": want, "changed": False}
        status, doc = await self.cw.call("POST", f"/books/{book_id}/read", body={"status": "finished" if want else "unread"})
        if status != 200 or doc.get("read") is not want:
            raise _refused("change the read status", status, doc)
        return {"book_id": book_id, "read": want, "changed": True}

    # ---- the e-reader -----------------------------------------------------

    async def _tasks(self) -> list[dict[str, Any]]:
        return parse.tasks(parse.items(await self.cw.get("/tasks")), self.cw.user)

    async def send_to_ereader(self, args: dict[str, Any]) -> dict[str, Any]:
        """Calibre-Web queues an e-mail of the format to the addresses in the
        user's profile (convert 1 or 2 first converts MOBI or AZW3 to it). No
        address is ever passed, so it can go nowhere else."""
        book_id = int(args["book_id"])
        ereader = await self._ereader(book_id)
        if not ereader["can_send"]:
            raise Forbidden(NO_DOWNLOAD)
        if not ereader["emails"]:
            raise NoEreader(NO_ADDRESS)
        options = ereader["formats"]
        if not options:
            raise NoSendableFormat(
                "none of this book's formats can be e-mailed (EPUB, PDF and AZW can, within the size limit; "
                "MOBI and AZW3 only through a converter)",
                formats=[f["format"] for f in parse.formats(await self._book(book_id))],
            )
        option = self._choose(options, args.get("format"))
        active = [t for t in await self._tasks() if t["book_id"] == book_id and t["status"] in parse.ACTIVE]
        if active:
            raise AlreadyQueued("this book is already being sent; check get_send_status", tasks=[_task(t) for t in active])
        body = {"format": option["format"], "convert": option["convert"]}
        try:
            status, doc = await self.cw.call("POST", f"/books/{book_id}/send", body=body)
        except Unavailable as err:
            if err.detail.get("outcome") == "unknown":
                raise Unavailable(
                    "Calibre-Web did not answer in time; the book may have been queued: check get_send_status "
                    "before sending again",
                    outcome="unknown",
                ) from None
            raise
        code, reason = refusal(doc)
        if status == 403:
            raise Forbidden(NO_DOWNLOAD)
        if status == 404:
            raise NotFound(f"no book {book_id} in this library")
        if code == "no_ereader_email":
            raise NoEreader(NO_ADDRESS)
        if status != 202 or doc.get("queued") is not True:
            raise SendFailed(f"Calibre-Web did not queue the e-mail (HTTP {status})", **upstream_text(message=reason))
        out: dict[str, Any] = {"book_id": book_id, "queued": True, **_sendable(option)}
        mine = [t for t in parse.tasks(parse.items(doc, "tasks"), self.cw.user) if t["book_id"] == book_id]
        if mine:
            out["task"] = _task(mine[-1])
        return out

    @staticmethod
    def _choose(options: list[dict[str, Any]], wanted: Any) -> dict[str, Any]:
        if not wanted:
            return options[0]
        fmt = str(wanted).strip().upper()
        matching = [o for o in options if str(o["format"]).upper() == fmt]
        if not matching:
            raise InvalidArgument(f"{fmt} cannot be sent for this book", sendable_formats=[_sendable(o) for o in options])
        # The file as it is, rather than one made by converting another.
        return min(matching, key=lambda o: o["convert"])

    async def get_send_status(self, args: dict[str, Any]) -> dict[str, Any]:
        tasks = list(reversed(await self._tasks()))
        if args.get("book_id") is not None:
            tasks = [t for t in tasks if t["book_id"] == int(args["book_id"])]
        return {"tasks": [_task(t) for t in tasks]}

    # ---- shelves ----------------------------------------------------------

    async def list_shelves(self, args: dict[str, Any]) -> dict[str, Any]:
        shelves = parse.items(await self.cw.get("/shelves"))
        magic = parse.items(await self.cw.get("/magic-shelves"))
        return {"shelves": [_shelf(s) for s in shelves], "magic_shelves": [_shelf(m) for m in magic]}

    async def get_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        shelf_id, page = int(args["shelf_id"]), int(args.get("page", 1))
        doc = await self.cw.get(
            f"/shelves/{shelf_id}", {"page": page, "sort": "stored"}, missing=f"no shelf {shelf_id} that this user can open"
        )
        listing = doc.get("books") or {}
        books = [split_untrusted(parse.shelf_book(b), BOOK_TEXT) for b in parse.items(listing)]
        out: dict[str, Any] = {"shelf": _shelf(doc), "page": page, "books": books}
        if page < int(listing.get("pages") or 0):
            out["next_page"] = page + 1
        return out

    async def create_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        name = " ".join(str(args.get("name") or "").split())
        public = bool(args.get("public", False))
        if not name:
            raise InvalidArgument("a shelf needs a name")
        for s in parse.items(await self.cw.get("/shelves")):
            # Private names are unique per user and public names among public shelves.
            if s.get("name") == name and s.get("is_public") is public:
                return {"created": False, "shelf": _shelf(s)}
        status, doc = await self.cw.call("POST", "/shelves", body={"name": name, "is_public": public})
        if status == 201:
            return {"created": True, "shelf": _shelf(doc)}
        reason = upstream_text(reason=refusal(doc)[1])
        if status == 403:
            raise Forbidden(f"Calibre-Web did not create the {'public ' if public else ''}shelf", **reason)
        raise InvalidArgument(f"Calibre-Web did not create the shelf (HTTP {status})", **reason)

    async def add_to_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        shelf_id, book_id = int(args["shelf_id"]), int(args["book_id"])
        status, doc = await self.cw.call("POST", f"/shelves/{shelf_id}/books", body={"book_ids": [book_id]})
        if status == 404:
            raise NotFound(f"no shelf {shelf_id}")
        if status == 403:
            raise Forbidden(f"this Calibre-Web user may not change shelf {shelf_id}")
        outcome = next((r.get("status") for r in doc.get("results") or [] if r.get("book_id") == book_id), None)
        if outcome == "not_found":
            raise NotFound(f"no book {book_id} in this library")
        if status != 200 or outcome not in ("added", "already_present"):
            raise _refused("add the book to the shelf", status, doc)
        return {"shelf_id": shelf_id, "book_id": book_id, "on_shelf": True, "changed": outcome == "added"}

    async def remove_from_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        shelf_id, book_id = int(args["shelf_id"]), int(args["book_id"])
        status, doc = await self.cw.call("DELETE", f"/shelves/{shelf_id}/books/{book_id}")
        if status == 403:
            raise Forbidden(f"this Calibre-Web user may not change shelf {shelf_id}")
        if status == 404:
            # The same answer for "not on this shelf" and "no such shelf".
            await self.cw.get(f"/shelves/{shelf_id}", {"per_page": 1}, missing=f"no shelf {shelf_id}")
        elif status != 204:
            raise _refused("take the book off the shelf", status, doc)
        return {"shelf_id": shelf_id, "book_id": book_id, "on_shelf": False, "changed": status == 204}
