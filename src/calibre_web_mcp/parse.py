"""Reading Calibre-Web's answers: its JSON where it has some, its pages where not.

Only structure is read from HTML (element ids, classes, data-* attributes,
hrefs), never translated text, so the parsers work in every UI language.
The shapes are Calibre-Web-Automated v4.0.8's (templates/detail.html,
layout.html, shelf.html; web.py's /ajax/listbooks; opds.py's
/ajax/book/<uuid> with templates/json.txt; tasks_status.py).

The results are flat: service.py decides which of their text goes under a
tool result's "untrusted" key."""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag

from .errors import UpstreamError

TASK_STATUS = {0: "waiting", 1: "failed", 2: "started", 3: "finished", 4: "ended", 5: "cancelled"}
ACTIVE = ("waiting", "started")
# A format that may go into the send route's URL: letters and digits only
# (EPUB, PDF, AZW and the like). Use with fullmatch.
SEND_FORMAT = re.compile(r"[A-Za-z0-9]{1,20}")
# The values a send's convert segment may take: 0 none, 1 from MOBI, 2 from AZW3.
SEND_CONVERT = (0, 1, 2)

_COUNT_TITLE = re.compile(r"^(.*) \((\d+)\)$", re.S)
_SHELF_HREF = re.compile(r"/shelf/(\d+)$")
_MAGIC_HREF = re.compile(r"/magicshelf/(\d+)$")
_BOOK_HREF = re.compile(r"/book/(\d+)\b")
_PRIMARY_EMAIL = re.compile(r"window\.cwaUserData\.primaryEmail\s*=\s*(null|\")")
# "EPUB (10.2 MiB)": a Calibre format name (ORIGINAL_EPUB has an underscore)
# and Jinja's filesizeformat. Anything else is not a format pill.
_FORMAT_PILL = re.compile(r"([A-Za-z0-9_]{1,20})\s*\(([^()]{1,30})\)")
_NUMBER = re.compile(r"(\d+(?:[.,]\d+)?)")
_BLOCKS = ["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "pre", "section", "article", "table"]


def soup(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "html.parser")


def number(value: Any) -> int | float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


def iso_time(value: Any) -> str | None:
    """Calibre's '2026-07-21 05:23:52.400037+00:00' as ISO 8601, to the second."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).isoformat(timespec="seconds")
    except ValueError:
        return None


def iso_date(value: Any) -> str | None:
    """A publication date; Calibre's 0101-01-01 means none."""
    stamp = iso_time(value)
    if stamp is None or stamp.startswith("0101-01-01"):
        return None
    return stamp[:10]


def html_to_text(fragment: str | None, limit: int) -> tuple[str | None, bool]:
    """A description (Calibre stores HTML) as plain text, capped at `limit`."""
    if not fragment:
        return None, False
    doc = soup(fragment)
    for tag in doc(["script", "style", "template", "noscript"]):
        tag.decompose()
    for br in doc("br"):
        br.replace_with("\n")
    for tag in doc(_BLOCKS):
        tag.append("\n")
    blocks = []
    for line in doc.get_text("").splitlines():
        line = " ".join(line.split())
        if line:
            blocks.append(line)
    text = "\n".join(blocks)
    if not text:
        return None, False
    if len(text) > limit:
        return text[:limit].rstrip() + "…", True
    return text, False


def shorten_title(s: str, nchar: int) -> str:
    """Calibre-Web's `shortentitle` Jinja filter (jinjia.py), to compare sidebar text against."""
    res = ""
    suml = 0
    for word in s.split():
        if suml >= 60:
            res += "..."
            break
        if len(word) > nchar:
            res += word[: nchar - 3] + "[..] "
            suml += nchar + 3
        else:
            res += word + " "
            suml += len(word) + 1
    return res.strip()


# ---- /ajax/listbooks ---------------------------------------------------------


def _split(value: Any, sep: str) -> list[str]:
    return [p.strip() for p in str(value or "").split(sep) if p.strip()]


def book_row(row: dict[str, Any]) -> dict[str, Any]:
    """One row of /ajax/listbooks. Lists arrive joined into strings: authors
    with ' & ' (and ',' inside a name stored as '|'), tags and languages
    with ','. Datetime columns arrive empty; atom_timestamp is the date added."""
    try:
        book_id = int(row["id"])
    except (KeyError, TypeError, ValueError):
        raise UpstreamError("a book in Calibre-Web's list has no id") from None
    out: dict[str, Any] = {
        "id": book_id,
        "title": str(row.get("title") or ""),
        "authors": [a.replace("|", ",") for a in _split(row.get("authors"), " & ")],
    }
    series = str(row.get("series") or "").strip()
    if series:
        out["series"] = series
        out["series_index"] = number(row.get("series_index"))
    tags = _split(row.get("tags"), ",")
    if tags:
        out["tags"] = tags
    languages = _split(row.get("languages"), ",")
    if languages:
        out["languages"] = languages
    publisher = str(row.get("publishers") or "").strip()
    if publisher:
        out["publisher"] = publisher
    out["read"] = row.get("read_status") is True
    if row.get("is_archived") is True:
        out["archived"] = True
    added = iso_time(row.get("atom_timestamp"))
    if added:
        out["added"] = added
    return out


def listbooks(doc: Any) -> tuple[int, list[dict[str, Any]]]:
    if not isinstance(doc, dict) or not isinstance(doc.get("rows"), list):
        raise UpstreamError("Calibre-Web's book list has an unexpected shape")
    try:
        total = int(doc.get("total", 0))
    except (TypeError, ValueError):
        total = 0
    return total, [book_row(r) for r in doc["rows"] if isinstance(r, dict)]


# ---- /book/<id> --------------------------------------------------------------


def detail_page(text: str, book_id: int) -> dict[str, Any]:
    """The book page: the per-user state no JSON endpoint has (read, archived,
    shelves, what can be sent to the e-reader) and the series name."""
    doc = soup(text)
    title_el = doc.find(id="title")
    if not isinstance(title_el, Tag):
        raise UpstreamError("Calibre-Web's book page has an unexpected shape (no title)")
    out: dict[str, Any] = {"title": title_el.get_text(" ", strip=True)}

    author_el = title_el.find_next("p", class_="author")
    out["authors"] = [a.get_text(" ", strip=True) for a in author_el.find_all("a")] if isinstance(author_el, Tag) else []

    series_el = doc.find(id="book_of")
    link = series_el.find("a") if isinstance(series_el, Tag) else None
    out["series"] = link.get_text(" ", strip=True) if isinstance(link, Tag) else None

    uuid_el = doc.select_one("[data-uuid]")
    out["uuid"] = str(uuid_el["data-uuid"]) if uuid_el is not None else None

    read_el = doc.find("input", id="have_read_cb")
    out["read"] = read_el.has_attr("checked") if isinstance(read_el, Tag) else None
    archived_el = doc.find("input", id="archived_cb")
    out["archived"] = archived_el.has_attr("checked") if isinstance(archived_el, Tag) else None

    shelves = []
    for pill in doc.select("#detail-shelves a.shelf-pill[data-shelf-id]"):
        try:
            shelves.append({"id": int(str(pill["data-shelf-id"])), "name": str(pill.get("data-shelf-name", ""))})
        except ValueError:
            continue
    out["shelves"] = shelves

    # Tags from the page, not the JSON: the page drops the tags this user's
    # allowed/denied tag settings hide, /ajax/book/<uuid> does not.
    tags = []
    for pill in doc.select("#detail-tags a.meta-pill"):
        label = pill.get("data-tag") or (pill.select_one(".tag-label") or pill).get_text(" ", strip=True)
        if label and str(label) not in tags:
            tags.append(str(label))
    out["tags"] = tags
    out["languages"] = [p.get_text(" ", strip=True) for p in doc.select(".languages .meta-pill")]
    out["publishers"] = [p.get_text(" ", strip=True) for p in doc.select(".publishers .meta-pill")]

    formats = []
    for pill in doc.select(".formats .meta-pill"):
        m = _FORMAT_PILL.fullmatch(pill.get_text(" ", strip=True))
        if m:
            formats.append({"format": m.group(1).upper(), "size": m.group(2).strip()})
    out["formats"] = formats

    out["can_download"] = any(f"/download/{book_id}/" in str(a.get("href", "")) for a in doc.find_all("a"))

    email = _PRIMARY_EMAIL.search(text)
    out["ereader_configured"] = None if email is None else email.group(1) == '"'

    # Only choices that can go into the send route's URL as they are: a
    # format of letters and digits, and a convert value the route knows.
    sendable = []
    for option in doc.select("select#format_selection option"):
        choice = _send_option(option.get("value"), option.get("data-convert"))
        if choice:
            sendable.append(choice)
    if not sendable:
        button = doc.select_one("#sendToEReaderBtn[data-book-format]")
        choice = _send_option(button.get("data-book-format"), button.get("data-convert")) if button is not None else None
        if choice:
            sendable.append(choice)
    out["send_button"] = doc.find(id="sendToEReaderBtn") is not None
    out["sendable"] = sendable

    desc = doc.select_one(".book-detail-description")
    if isinstance(desc, Tag):
        heading = desc.find("h3")
        if isinstance(heading, Tag):
            heading.decompose()
        out["description_html"] = desc.decode_contents()
    else:
        out["description_html"] = None
    return out


def _convert(value: Any) -> int:
    try:
        return int(str(value))
    except ValueError:
        return 0


def _send_option(fmt: Any, convert: Any) -> dict[str, Any] | None:
    name = str(fmt or "").strip()
    how = _convert(convert)
    if not SEND_FORMAT.fullmatch(name) or how not in SEND_CONVERT:
        return None
    return {"format": name, "convert": how}


# ---- /ajax/book/<uuid> -------------------------------------------------------


def book_json(doc: Any) -> dict[str, Any]:
    """Calibre-Web's metadata document (built for Calibre Companion)."""
    if not isinstance(doc, dict):
        raise UpstreamError("Calibre-Web's book metadata has an unexpected shape")
    sizes = {}
    for fmt, meta in (doc.get("format_metadata") or {}).items():
        if isinstance(meta, dict) and isinstance(meta.get("size"), int):
            sizes[str(fmt).upper()] = meta["size"]
    rating = number(doc.get("rating"))
    return {
        "id": doc.get("application_id"),
        "title": doc.get("title"),
        "authors": [str(a) for a in doc.get("authors") or []],
        "tags": [str(t) for t in doc.get("tags") or []],
        "languages": [str(lang) for lang in doc.get("languages") or []],
        "publishers": [str(p) for p in doc.get("publishers") or []],
        "series_index": number(doc.get("series_index")),
        "published": iso_date(doc.get("pubdate")),
        "added": iso_time(doc.get("timestamp")),
        "modified": iso_time(doc.get("last_modified")),
        # Calibre stores 0-10, shown as 0-5 stars.
        "rating": number(rating / 2) if rating else None,
        "sizes": sizes,
        "formats": [str(f).upper() for f in doc.get("formats") or []],
        "comments": doc.get("comments") if isinstance(doc.get("comments"), str) else None,
    }


# ---- the sidebar every layout page carries ----------------------------------


def _own_text(a: Tag) -> str:
    return " ".join("".join(str(c) for c in a.children if isinstance(c, NavigableString)).split())


def _sidebar_entry(a: Tag, shelf_id: int) -> dict[str, Any] | None:
    m = _COUNT_TITLE.match(str(a.get("title", "")))
    if not m:
        return None
    name, count = m.group(1), int(m.group(2))
    # The link reads "<name, shortened> [(Public), translated] (<count>)";
    # anything after the shortened name is the public marker.
    shown = _own_text(a)
    short = shorten_title(name, 40)
    public = shown != short and shown.startswith(short)
    return {"id": shelf_id, "name": name, "public": public, "books": count}


def sidebar_shelves(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The shelves this user can see (theirs and public ones), and magic shelves."""
    doc = soup(text)
    shelves, magic, seen = [], [], set()
    for span in doc.select("a > span.glyphicon-list.shelf"):
        a = span.parent
        m = _SHELF_HREF.search(str(a.get("href", "")))
        if m and ("shelf", m.group(1)) not in seen:
            entry = _sidebar_entry(a, int(m.group(1)))
            if entry:
                seen.add(("shelf", m.group(1)))
                shelves.append(entry)
    for a in doc.find_all("a", href=_MAGIC_HREF, title=True):
        m = _MAGIC_HREF.search(str(a["href"]))
        if m and ("magic", m.group(1)) not in seen:
            entry = _sidebar_entry(a, int(m.group(1)))
            if entry:
                seen.add(("magic", m.group(1)))
                magic.append(entry)
    return shelves, magic


# ---- /shelf/<id> -------------------------------------------------------------


def shelf_page(text: str) -> tuple[list[dict[str, Any]], bool]:
    doc = soup(text)
    books = []
    for div in doc.select("div.book"):
        link = div.select_one("a[data-book-id]")
        if link is None:
            continue
        try:
            book_id = int(str(link["data-book-id"]))
        except ValueError:
            continue
        title_el = div.select_one("p.title")
        title = str(title_el.get("title") or title_el.get_text(" ", strip=True)) if isinstance(title_el, Tag) else ""
        book: dict[str, Any] = {
            "id": book_id,
            "title": title,
            "authors": [a.get_text(" ", strip=True) for a in div.select("p.author a.author-name")],
        }
        series_el = div.select_one("p.series")
        if isinstance(series_el, Tag):
            series_link = series_el.find("a")
            if isinstance(series_link, Tag):
                book["series"] = series_link.get_text(" ", strip=True)
                rest = series_el.get_text(" ", strip=True).replace(book["series"], "", 1)
                m = _NUMBER.search(rest)
                if m:
                    book["series_index"] = number(m.group(1).replace(",", "."))
        book["read"] = div.select_one(".badge.read") is not None
        books.append(book)
    has_next = doc.select_one(".pagination .page-next a") is not None
    return books, has_next


# ---- /ajax/emailstat ---------------------------------------------------------


def tasks(doc: Any, user: str) -> list[dict[str, Any]]:
    """This user's tasks (an admin sees everyone's; the others are dropped)."""
    if not isinstance(doc, list):
        raise UpstreamError("Calibre-Web's task list has an unexpected shape")
    out = []
    for t in doc:
        if not isinstance(t, dict) or html.unescape(str(t.get("user", ""))).casefold() != user.casefold():
            continue
        raw = str(t.get("taskMessage") or "")
        text = " ".join(soup(raw).get_text(" ").split())
        kind, _, rest = text.partition(": ")
        book = _BOOK_HREF.search(raw)
        progress = _NUMBER.search(str(t.get("progress") or ""))
        stat = t.get("stat")
        task: dict[str, Any] = {
            "task_id": str(t.get("task_id") or ""),
            "kind": kind if rest else "task",
            "book_id": int(book.group(1)) if book else None,
            "description": rest or text,
            "status": TASK_STATUS.get(stat, "unknown") if isinstance(stat, int) else "unknown",
            "progress_percent": number(progress.group(1)) if progress else None,
        }
        if t.get("starttime"):
            task["started"] = str(t["starttime"])
        if t.get("runtime"):
            task["runtime"] = " ".join(str(t["runtime"]).split())
        if t.get("error"):
            task["error"] = str(t["error"])[:500]
        out.append(task)
    return out
