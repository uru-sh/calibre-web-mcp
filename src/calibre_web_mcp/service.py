"""The library operations behind the tools, in Calibre-Web's own routes.

Every route is one the web UI itself uses, called as that user, so
Calibre-Web's permissions (download, public shelves, tag restrictions)
apply unchanged. Nothing here deletes a book, edits metadata or touches
users or settings.

Every text written by someone other than the person using the tools goes
under an "untrusted" key in the result: book titles, authors, series,
tags, publishers and descriptions (library metadata, much of it fetched
from the internet), shelf names (public shelves are named by other users;
the user's own go the same way, so there is one rule), task descriptions
and errors, and whatever Calibre-Web itself said back. Ids, counts, flags,
dates, ratings, formats, sizes and language names (Calibre-Web's own names
for ISO language codes) stay outside it.

A value taken from a Calibre-Web page is checked before it goes into a URL,
because every request carries this server's login (in header mode, a header
Calibre-Web trusts outright): a book's uuid must be a UUID, a send format
letters and digits only, and each goes in as one fully escaped path segment."""

from __future__ import annotations

import base64
import re
from typing import Any
from urllib.parse import quote

from . import parse
from .client import CSRF_PAGE, CalibreWeb, danger_flashes, redirect_path
from .config import FormAuth
from .errors import (
    AlreadyQueued,
    CalibreError,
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
SORTS: dict[str, dict[str, str]] = {
    # /ajax/listbooks orders by date added, newest first, when given no sort.
    "added": {},
    "title": {"sort": "sort", "order": "asc"},
    "author": {"sort": "author_sort", "order": "asc"},
    "series": {"sort": "series", "order": "asc"},
}
CONVERTED_FROM = {1: "MOBI", 2: "AZW3"}

# The keys of each kind of item whose text goes under "untrusted".
BOOK_TEXT = ("title", "authors", "series", "tags", "publisher")
SHELF_TEXT = ("name",)
# A task's kind is the label before the first ": " of Calibre-Web's task
# message, which also carries the book's title: it is cut from that text.
TASK_TEXT = ("kind", "description", "error")

_SHELF_LOCATION = re.compile(r"/shelf/(\d+)$")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def listbooks_window(offset: int, limit: int) -> tuple[int, int, int]:
    """(offset, limit, rows to skip) to ask /ajax/listbooks for.

    Without a search, listbooks turns the offset into a page number as a
    float, (offset / limit) + 1, and back, int(limit * (page - 1)), which
    truncates some offsets: offset 1 with limit 3 comes back as 0. So ask for
    a page size at least `limit` whose round trip lands on the offset, and
    keep the first `limit` rows."""
    if offset == 0:
        return 0, limit, 0
    for size in range(limit, limit + 1000):
        if int(size * ((offset / size + 1) - 1)) == offset:
            return offset, size, 0
    return 0, offset + limit, offset


# ---- URLs built from what Calibre-Web's pages say ---------------------------


def segment(value: str) -> str:
    """One URL path segment, every reserved character escaped, "/" included."""
    return quote(value, safe="")


def metadata_path(uuid: str | None) -> str | None:
    """/ajax/book/<uuid>, or None when the page's uuid is not a UUID (it is then never asked for)."""
    if not uuid or not _UUID.fullmatch(uuid):
        return None
    return f"/ajax/book/{segment(uuid)}"


def send_path(book_id: int, fmt: str, convert: int) -> str:
    """/send/<id>/<format>/<convert>, for a format of letters and digits and a convert of 0, 1 or 2 only."""
    if not parse.SEND_FORMAT.fullmatch(fmt) or convert not in parse.SEND_CONVERT:
        raise UpstreamError(
            "Calibre-Web's book page offered a send choice this server will not put in a URL "
            "(a format must be letters and digits); nothing was sent",
            **upstream_text(format=fmt),
        )
    return f"/send/{int(book_id)}/{segment(fmt)}/{int(convert)}"


# ---- shaping results ---------------------------------------------------------


def split_untrusted(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """`item` with the values under `keys` moved under "untrusted" (left out when there are none)."""
    out = {k: v for k, v in item.items() if k not in keys}
    said = {k: item[k] for k in keys if k in item}
    if said:
        out["untrusted"] = said
    return out


def _book(row: dict[str, Any]) -> dict[str, Any]:
    return split_untrusted(row, BOOK_TEXT)


def _shelf(shelf: dict[str, Any]) -> dict[str, Any]:
    return split_untrusted(shelf, SHELF_TEXT)


def _task(task: dict[str, Any]) -> dict[str, Any]:
    return split_untrusted(task, TASK_TEXT)


def _sendable(option: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"format": option["format"].upper()}
    if option["convert"] in CONVERTED_FROM:
        out["converted_from"] = CONVERTED_FROM[option["convert"]]
    return out


class Library:
    def __init__(self, calibre: CalibreWeb) -> None:
        self.cw = calibre

    async def health(self) -> tuple[bool, str]:
        return await self.cw.health()

    # ---- the catalogue ----------------------------------------------------

    async def _listbooks(self, offset: int, limit: int, query: str | None, sort: str) -> tuple[int, list[dict[str, Any]]]:
        params: dict[str, Any] = dict(SORTS[sort])
        if query:
            # A search slices its results in integers: no rounding to dodge.
            req_offset, req_limit, skip = offset, limit, 0
            params["search"] = query
        else:
            req_offset, req_limit, skip = listbooks_window(offset, limit)
        params.update(offset=req_offset, limit=req_limit)
        total, books = parse.listbooks(await self.cw.json("/ajax/listbooks", params))
        return total, [_book(b) for b in books[skip : skip + limit]]

    async def search_books(self, args: dict[str, Any]) -> dict[str, Any]:
        query = " ".join(str(args.get("query") or "").split()) or None
        sort = args.get("sort", "added")
        if sort not in SORTS:
            raise InvalidArgument(f"sort must be one of {', '.join(SORTS)}")
        offset, limit = int(args.get("offset", 0)), int(args.get("limit", 25))
        total, books = await self._listbooks(offset, limit, query, sort)
        out: dict[str, Any] = {"total": total, "offset": offset, "books": books}
        if query:
            out["query"] = query
        if books and offset + len(books) < total:
            out["next_offset"] = offset + len(books)
        return out

    async def recent_books(self, args: dict[str, Any]) -> dict[str, Any]:
        total, books = await self._listbooks(0, int(args.get("limit", 10)), None, "added")
        return {"total": total, "books": books}

    # ---- one book ---------------------------------------------------------

    async def _detail(self, book_id: int) -> dict[str, Any]:
        resp = await self.cw.get(f"/book/{book_id}")
        if redirect_path(resp) is not None:
            # Calibre-Web redirects to the start page for a book that does not
            # exist or that this user may not see.
            raise NotFound(f"no book {book_id} in this library (or not visible to this user)")
        if resp.status_code != 200:
            raise UpstreamError(f"Calibre-Web answered HTTP {resp.status_code} for book {book_id}")
        return parse.detail_page(resp.text, book_id)

    async def _metadata(self, book_id: int, uuid: str | None) -> dict[str, Any] | None:
        """/ajax/book/<uuid>: exact sizes and dates. Optional: the page has the rest.

        The route authenticates with HTTP Basic (or the reverse-proxy header),
        not the session cookie."""
        path = metadata_path(uuid)
        if path is None:
            return None
        headers = {}
        if isinstance(self.cw.auth, FormAuth):
            pair = f"{self.cw.auth.user}:{self.cw.auth.password}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        try:
            resp = await self.cw.get(path, headers=headers)
            if resp.status_code != 200:
                return None
            meta = parse.book_json(resp.json())
        except (CalibreError, ValueError):
            return None
        return meta if meta.get("id") == book_id else None

    async def get_book(self, args: dict[str, Any]) -> dict[str, Any]:
        book_id = int(args["book_id"])
        page = await self._detail(book_id)
        meta = await self._metadata(book_id, page["uuid"])
        out: dict[str, Any] = {"id": book_id}
        said: dict[str, Any] = {"title": page["title"], "authors": page["authors"]}
        if page["series"]:
            said["series"] = page["series"]
            out["series_index"] = meta["series_index"] if meta else None
        for key in ("tags", "publishers"):
            if page[key]:
                said[key] = page[key]
        if page["languages"]:
            out["languages"] = page["languages"]
        if meta:
            for key in ("published", "added", "rating"):
                if meta[key] is not None:
                    out[key] = meta[key]
        formats = []
        for f in page["formats"]:
            entry = dict(f)
            if meta and f["format"] in meta["sizes"]:
                entry["bytes"] = meta["sizes"][f["format"]]
            formats.append(entry)
        out["formats"] = formats
        out["read"] = page["read"]
        if page["archived"] is not None:
            out["archived"] = page["archived"]
        out["shelves"] = [_shelf(s) for s in page["shelves"]]
        out["ereader"] = {
            "address_configured": page["ereader_configured"],
            "sendable_formats": [_sendable(o) for o in page["sendable"]],
        }
        limit = min(int(args.get("max_description_chars", DESCRIPTION_LIMIT)), DESCRIPTION_MAX)
        description, cut = parse.html_to_text((meta or {}).get("comments") or page["description_html"], limit)
        if description:
            said["description"] = description
            if cut:
                out["description_truncated"] = True
        out["untrusted"] = said
        return out

    async def set_read_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Calibre-Web only toggles (POST /ajax/toggleread/<id>), and toggles
        any id, even one with no book behind it. So read the state first,
        toggle only when it differs, and read it again to confirm."""
        book_id, want = int(args["book_id"]), bool(args["read"])
        before = await self._detail(book_id)
        if before["read"] is None:
            raise UpstreamError("Calibre-Web's book page shows no read status for this user")
        if before["read"] == want:
            return {"book_id": book_id, "read": want, "changed": False}
        resp = await self.cw.post(f"/ajax/toggleread/{book_id}")
        if resp.status_code != 200:
            raise UpstreamError(
                f"Calibre-Web did not change the read status (HTTP {resp.status_code})", **upstream_text(response=resp.text)
            )
        after = await self._detail(book_id)
        if after["read"] != want:
            raise UpstreamError(
                "Calibre-Web toggled the read status but the book does not read as wanted; "
                "it may have been changed at the same time elsewhere",
                read=after["read"],
            )
        return {"book_id": book_id, "read": want, "changed": True}

    # ---- the e-reader -----------------------------------------------------

    async def _tasks(self) -> list[dict[str, Any]]:
        return parse.tasks(await self.cw.json("/ajax/emailstat"), self.cw.user)

    async def send_to_ereader(self, args: dict[str, Any]) -> dict[str, Any]:
        """POST /send/<id>/<format>/<convert>: Calibre-Web queues an e-mail of
        that format to every address in the user's eReader Email setting
        (convert 1 or 2 first converts MOBI or AZW3 to the format). The
        choices offered are the ones the book page offers."""
        book_id = int(args["book_id"])
        page = await self._detail(book_id)
        if page["ereader_configured"] is False:
            raise NoEreader(
                "this Calibre-Web user has no e-reader address: it is set in Calibre-Web's profile page (Send to eReader Email Address)"
            )
        options = page["sendable"]
        if not options:
            have = [f["format"] for f in page["formats"]]
            if have and not page["can_download"]:
                raise Forbidden("this Calibre-Web user lacks the download permission, which sending to an e-reader needs")
            if page["ereader_configured"] is None and not page["send_button"]:
                raise NoSendableFormat("Calibre-Web offers no way to send this book to an e-reader", formats=have)
            raise NoSendableFormat(
                "none of this book's formats can be e-mailed (EPUB, PDF and AZW can, within the size limit; "
                "MOBI and AZW3 only through a converter)",
                formats=have,
            )
        option = self._choose(options, args.get("format"))
        path = send_path(book_id, option["format"], option["convert"])
        active = [t for t in await self._tasks() if t["book_id"] == book_id and t["status"] in parse.ACTIVE]
        if active:
            raise AlreadyQueued("this book is already being sent; check get_send_status", tasks=[_task(t) for t in active])
        try:
            resp = await self.cw.post(path)
        except Unavailable as err:
            if err.detail.get("outcome") == "unknown":
                raise Unavailable(
                    "Calibre-Web did not answer in time; the book may have been queued: check get_send_status "
                    "before sending again",
                    outcome="unknown",
                ) from None
            raise
        if resp.status_code == 403:
            raise Forbidden("this Calibre-Web user lacks the download permission, which sending to an e-reader needs")
        try:
            doc = resp.json() if resp.status_code == 200 else None
        except ValueError:
            doc = None
        if not isinstance(doc, list) or not doc or not isinstance(doc[0], dict):
            raise UpstreamError(f"Calibre-Web's send answered HTTP {resp.status_code} without its usual result")
        message = str(doc[0].get("message") or "")
        if doc[0].get("type") != "success":
            raise SendFailed("Calibre-Web did not queue the e-mail", **upstream_text(message=message))
        out: dict[str, Any] = {"book_id": book_id, "queued": True, **_sendable(option)}
        try:
            mine = [t for t in await self._tasks() if t["book_id"] == book_id]
        except CalibreError:
            mine = []
        if mine:
            out["task"] = _task(mine[-1])
        out.update(upstream_text(message=message))
        return out

    @staticmethod
    def _choose(options: list[dict[str, Any]], wanted: Any) -> dict[str, Any]:
        if not wanted:
            return options[0]
        fmt = str(wanted).strip().upper()
        direct = [o for o in options if o["format"].upper() == fmt and o["convert"] == 0]
        converted = [o for o in options if o["format"].upper() == fmt]
        if direct or converted:
            return (direct or converted)[0]
        raise InvalidArgument(f"{fmt} cannot be sent for this book", sendable_formats=[_sendable(o) for o in options])

    async def get_send_status(self, args: dict[str, Any]) -> dict[str, Any]:
        tasks = list(reversed(await self._tasks()))
        if args.get("book_id") is not None:
            tasks = [t for t in tasks if t["book_id"] == int(args["book_id"])]
        return {"tasks": [_task(t) for t in tasks]}

    # ---- shelves ----------------------------------------------------------

    async def _sidebar(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return parse.sidebar_shelves(await self.cw.page(CSRF_PAGE))

    async def list_shelves(self, args: dict[str, Any]) -> dict[str, Any]:
        shelves, magic = await self._sidebar()
        return {"shelves": [_shelf(s) for s in shelves], "magic_shelves": [_shelf(m) for m in magic]}

    async def get_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        shelf_id, page_no = int(args["shelf_id"]), int(args.get("page", 1))
        resp = await self.cw.get(f"/shelf/{shelf_id}/stored/{page_no}")
        if redirect_path(resp) is not None:
            raise NotFound(f"no shelf {shelf_id} that this user can open")
        if resp.status_code != 200:
            raise UpstreamError(f"Calibre-Web answered HTTP {resp.status_code} for shelf {shelf_id}")
        books, has_next = parse.shelf_page(resp.text)
        shelves, _ = parse.sidebar_shelves(resp.text)
        shelf = next((s for s in shelves if s["id"] == shelf_id), {"id": shelf_id})
        out: dict[str, Any] = {"shelf": _shelf(shelf), "page": page_no, "books": [_book(b) for b in books]}
        if has_next:
            out["next_page"] = page_no + 1
        return out

    async def create_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        name = " ".join(str(args.get("name") or "").split())
        public = bool(args.get("public", False))
        if not name:
            raise InvalidArgument("a shelf needs a name")
        shelves, _ = await self._sidebar()
        for s in shelves:
            # Calibre-Web keeps private names unique per user and public names
            # unique among public shelves; the sidebar shows both kinds.
            if s["name"] == name and s["public"] == public:
                return {"created": False, "shelf": _shelf(s)}
        form = {"title": name}
        if public:
            form["is_public"] = "on"
        resp = await self.cw.post("/shelf/create", form)
        m = _SHELF_LOCATION.search(redirect_path(resp) or "")
        if m:
            return {"created": True, "shelf": _shelf({"id": int(m.group(1)), "name": name, "public": public, "books": 0})}
        # Refused. The reason is a flash: on this page if it re-rendered the
        # form, else waiting in the session for the next page.
        text = resp.text if resp.status_code == 200 else await self.cw.page(CSRF_PAGE)
        reasons = danger_flashes(text)
        detail = upstream_text(reason=reasons[-1]) if reasons else {}
        status = "" if reasons else f" (HTTP {resp.status_code})"
        if public and resp.status_code != 200:
            raise Forbidden(f"Calibre-Web did not create the public shelf{status}", **detail)
        raise InvalidArgument(f"Calibre-Web did not create the shelf{status}", **detail)

    async def _shelf_change(self, verb: str, args: dict[str, Any]) -> tuple[int, int, int, str]:
        shelf_id, book_id = int(args["shelf_id"]), int(args["book_id"])
        resp = await self.cw.post(f"/shelf/{verb}/{shelf_id}/{book_id}", xhr=True)
        # The body is only matched against Calibre-Web's fixed strings; it never reaches a result.
        return shelf_id, book_id, resp.status_code, resp.text[:300]

    async def add_to_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        shelf_id, book_id, status, text = await self._shelf_change("add", args)
        if status == 204:
            return {"shelf_id": shelf_id, "book_id": book_id, "on_shelf": True, "changed": True}
        # These 400 bodies are fixed English strings in shelf.py, never translated.
        if status == 400 and text.startswith("Book is already part of the shelf"):
            return {"shelf_id": shelf_id, "book_id": book_id, "on_shelf": True, "changed": False}
        if status == 400 and text.startswith("Invalid shelf"):
            raise NotFound(f"no shelf {shelf_id}")
        if status == 400 and "invalid Book Id" in text:
            raise NotFound(f"no book {book_id} in this library")
        if status == 403:
            raise Forbidden(f"this Calibre-Web user may not change shelf {shelf_id}")
        raise UpstreamError(f"Calibre-Web answered HTTP {status} adding to the shelf")

    async def remove_from_shelf(self, args: dict[str, Any]) -> dict[str, Any]:
        shelf_id, book_id, status, text = await self._shelf_change("remove", args)
        if status == 204:
            return {"shelf_id": shelf_id, "book_id": book_id, "on_shelf": False, "changed": True}
        if status == 410:
            return {"shelf_id": shelf_id, "book_id": book_id, "on_shelf": False, "changed": False}
        if status == 400 and text.startswith("Invalid shelf"):
            raise NotFound(f"no shelf {shelf_id}")
        if status == 403:
            raise Forbidden(f"this Calibre-Web user may not change shelf {shelf_id}")
        raise UpstreamError(f"Calibre-Web answered HTTP {status} removing from the shelf")
