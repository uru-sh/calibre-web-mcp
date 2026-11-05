"""Calibre-Web-Automated v4.0.8's pages and JSON, rebuilt with made-up data.

The markup follows the templates (layout.html, detail.html, shelf.html,
login.html, http_error.html) as the live app renders them, including the
noise around the parts the parsers read: a second csrf input, the theme's
stylesheet, scripts, magic shelves, flashes."""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from typing import Any

CSRF = "IjAwMTEyMjMzNDQ1NTY2Nzc4ODk5YWFiYmNjZGRlZWZmIg.aaaaaa.bbbbbbbbbbbbbbbbbbbbbbbbbbb"


def e(s: str) -> str:
    return html.escape(s, quote=True)


def shorten(s: str, nchar: int = 40) -> str:
    # Jinja's shortentitle, written out again here rather than imported.
    res, suml = "", 0
    for w in s.split():
        if suml >= 60:
            res += "..."
            break
        if len(w) > nchar:
            res += w[: nchar - 3] + "[..] "
            suml += nchar + 3
        else:
            res += w + " "
            suml += len(w) + 1
    return res.strip()


@dataclass
class Shelf:
    id: int
    name: str
    books: int = 0
    public: bool = False


@dataclass
class Magic:
    id: int
    name: str
    books: int = 0
    icon: str = "📖"
    public: bool = False


def layout(
    body: str,
    *,
    csrf: str | None = CSRF,
    shelves: list[Shelf] | None = None,
    magic: list[Magic] | None = None,
    email: str | None = "reader@example.com",
    flashes: list[tuple[str, str]] | None = None,
    title: str = "Calibre-Web",
) -> str:
    csrf_input = f'<input type="hidden" name="csrf_token" value="{csrf}">' if csrf else ""
    flash_html = ""
    for category, message in flashes or []:
        if category == "error":
            flash_html += f'<div class="row-fluid text-center" >\n<div id="flash_danger" class="alert alert-danger">{e(message)}</div>\n</div>\n'
        elif category == "success":
            flash_html += f'<div class="row-fluid text-center">\n<div id="flash_success" class="alert alert-success">{e(message)}</div>\n</div>\n'
    shelf_items = ""
    for s in shelves or []:
        public = " (Public)" if s.public else ""
        shelf_items += (
            f'<li><a href="/shelf/{s.id}" title="{e(s.name)} ({s.books})"><span class="glyphicon glyphicon-list shelf"></span> '
            f'{e(shorten(s.name))}{public} <span style="font-size: 80%; color: #888;">({s.books})</span></a></li>\n'
        )
    magic_items = ""
    for m in magic or []:
        public = " (Public)" if m.public else ""
        magic_items += (
            f'<li><a href="/magicshelf/{m.id}" title="{e(m.name)} ({m.books})"><span style="font-size: 14px;">{m.icon}</span> '
            f'{e(shorten(m.name))}{public} <span style="font-size: 80%; color: #888;">({m.books})</span></a></li>\n'
        )
    primary = f'window.cwaUserData.primaryEmail = "{e(email)}";' if email else "window.cwaUserData.primaryEmail = null;"
    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <title>Calibre-Web | {e(title)}</title>
    <meta charset="utf-8">
    <link href="/static/css/libs/bootstrap.min.css" rel="stylesheet" media="screen">
    <link href="/static/css/caliBlur.css" rel="stylesheet" media="screen">
    <style>.meta-pill.shelf-pill {{ position: relative; }}</style>
  </head>
  <body class="book">
    <div class="navbar navbar-default navbar-static-top" role="navigation">
    {csrf_input}
    <form class="navbar-form navbar-left" role="search" action="/search" method="GET">
      {csrf_input}
      <input type="text" class="form-control" id="query" name="query" placeholder="Search Library" value="">
    </form>
    </div>
    {flash_html}
    <div class="container-fluid">
      <div class="col-sm-2">
        <nav class="navigation">
          <ul class="list-unstyled" id="scnd-nav">
            <li class="nav-head hidden-xs">Browse</li>
            <li id="nav_new" class="active"><a href="/"><span class="glyphicon glyphicon-book"></span> Books</a></li>
            <li class="nav-head hidden-xs public-shelves">Shelves</li>
            {shelf_items}
            <li id="nav_createshelf" class="create-shelf"><a href="/shelf/create">Create Shelf</a></li>
            <li class="nav-head hidden-xs" style="margin-top: 1rem;">Magic Shelves ✨</li>
            {magic_items}
            <li id="nav_createmagicshelf" class="create-shelf"><a href="/magicshelf" style="display: flex; align-items: center;">Create Magic Shelf</a></li>
          </ul>
        </nav>
      </div>
      <div class="col-sm-10">
{body}
      </div>
    </div>
      <script>
        window.scriptRoot = "";
        window.cwaUserData = {{}};
        {primary}
        window.cwaUserData.canEditBooks = true;
      </script>
  </body>
</html>
"""


@dataclass
class Book:
    id: int = 164
    title: str = "A Field Guide to Lighthouses"
    authors: list[tuple[int, str]] = field(default_factory=lambda: [(131, "Ada Writer")])
    series: tuple[int, str, str] | None = (4, "Coastal Works", "2")
    uuid: str = "5719d3dc-922f-471d-9fcd-286593d6f79f"
    formats: list[tuple[str, str]] = field(default_factory=lambda: [("EPUB", "10.2 MiB")])
    tags: list[str] = field(default_factory=lambda: ["Travel", "Maritime History"])
    languages: list[str] = field(default_factory=lambda: ["English"])
    publisher: str | None = "Example Press"
    read: bool = False
    archived: bool = False
    shelves: list[tuple[int, str]] = field(default_factory=list)
    send_options: list[tuple[str, int]] = field(default_factory=lambda: [("Epub", 0)])
    additional_emails: bool = True
    can_download: bool = True
    editor: bool = True
    description: str | None = "<p>Every light on the coast, <b>mapped</b>.</p>"


def detail(book: Book, *, email: str | None = "reader@example.com", shelves: list[Shelf] | None = None, **kw: Any) -> str:
    b = book
    downloads = ""
    if b.can_download and b.formats:
        for fmt, _ in b.formats:
            downloads += (
                f'<a href="/download/{b.id}/{fmt.lower()}/{b.id}.{fmt.lower()}" class="btn btn-primary action-icon-btn" '
                f'role="button" title="Download {fmt}" aria-label="Download {fmt}"><span class="glyphicon glyphicon-download"></span></a>\n'
            )
    send = ""
    if b.can_download and b.formats and email and b.send_options:
        if b.additional_emails:
            send = (
                f'<button id="sendToEReaderBtn" type="button" class="btn btn-primary action-icon-btn" data-toggle="modal" '
                f'data-target="#emailSelectModal" data-book-id="{b.id}" title="Send to eReader" aria-label="Send to eReader">'
                '<span class="glyphicon glyphicon-send"></span></button>'
            )
        else:
            fmt, conv = b.send_options[0]
            send = (
                f'<button id="sendToEReaderBtn" type="button" class="btn btn-primary action-icon-btn" data-direct-send="true" '
                f'data-book-id="{b.id}" data-book-format="{fmt}" data-convert="{conv}" data-selected-emails="{e(email)}" '
                'title="Send to eReader" aria-label="Send to eReader"><span class="glyphicon glyphicon-send"></span></button>'
            )
    authors = " &amp; ".join(f'<a href="/author/stored/{aid}">{e(name)}</a>' for aid, name in b.authors)
    series = ""
    if b.series:
        sid, sname, index = b.series
        series = f"<p id=\"book_of\">Book {index} of <a href='/series/stored/{sid}'>{e(sname)}</a></p>"
    fmt_pills = "".join(
        f'<a href="/download/{b.id}/{fmt.lower()}/{b.id}.{fmt.lower()}" class="meta-pill meta-link" role="button">\n  {fmt} ({size})\n</a>\n'
        if b.can_download
        else f'<span class="meta-pill">{fmt} ({size})</span>\n'
        for fmt, size in b.formats
    )
    formats = (
        f'<div class="formats meta-chip"><span>File sizes</span><span class="meta-value">{fmt_pills}</span></div>'
        if b.formats
        else ""
    )
    langs = "".join(f'<span class="meta-pill">{e(x)}</span>' for x in b.languages)
    languages = (
        f'<div class="languages meta-chip"><span>Languages</span><span class="meta-value">{langs}</span></div>'
        if b.languages
        else ""
    )
    if b.editor:
        tag_pills = "".join(
            f'<a href="/category/stored/{i}" class="meta-pill meta-link tag-pill" role="button" data-tag="{e(t)}">'
            f'<span class="tag-label">{e(t)}</span><button type="button" class="tag-remove" aria-label="Remove tag">&times;</button></a>'
            for i, t in enumerate(b.tags)
        )
        tag_pills += '<button type="button" class="meta-pill tag-add" id="add-tag-pill" data-label="Add tag">+ Add tag</button>'
    else:
        tag_pills = "".join(
            f'<a href="/category/stored/{i}" class="meta-pill meta-link" role="button">{e(t)}</a>' for i, t in enumerate(b.tags)
        )
    tags = (
        f'<div class="tags meta-chip" id="detail-tags" data-book-id="{b.id}" data-update-url="/ajax/editbooks/tags">'
        f'<span class="glyphicon glyphicon-tags"></span>{tag_pills}</div>'
    )
    shelf_pills = "".join(
        f'<a href="/shelf/{sid}" class="meta-pill meta-link shelf-pill" role="button" data-shelf-id="{sid}" '
        f'data-shelf-name="{e(name)}" data-add-href="/shelf/add/{sid}/{b.id}" data-remove-href="/shelf/remove/{sid}/{b.id}">'
        f'<span class="shelf-label">{e(name)}</span><button type="button" class="shelf-remove" aria-label="Remove from shelf">&times;</button></a>'
        for sid, name in b.shelves
    )
    shelves_html = (
        f'<div class="shelves meta-chip" id="detail-shelves" data-book-id="{b.id}"><span class="glyphicon glyphicon-list"></span>'
        f'{shelf_pills}<button type="button" class="meta-pill shelf-add" id="add-shelf-pill" data-label="Add to shelf">+ Add to shelf</button></div>'
    )
    publisher = (
        f'<div class="publishers meta-chip"><span>Publisher:</span><a href="/publisher/stored/" class="meta-pill meta-link">{e(b.publisher)}</a></div>'
        if b.publisher
        else ""
    )
    checked = " checked" if b.read else ""
    archived = " checked" if b.archived else ""
    description = (
        f'<div class="book-detail-description"><h3 id="decription">Description:</h3>\n{b.description}\n</div>'
        if b.description
        else ""
    )
    modal = ""
    if b.can_download and b.formats and email and b.send_options and b.additional_emails:
        options = "".join(
            f'<option value="{fmt}" data-convert="{conv}">\n  Send {fmt} to eReader\n</option>' for fmt, conv in b.send_options
        )
        modal = f"""
<div class="modal fade" id="emailSelectModal" data-book-id="{b.id}" tabindex="-1" role="dialog">
  <form id="emailSelectForm">
    <div class="checkbox"><label for="email-1"><input type="checkbox" id="email-1" name="selected_emails" value="{e(email)}" checked> {e(email)}</label></div>
    <textarea id="custom_emails" name="custom_emails" class="form-control" rows="3"></textarea>
    <label for="format_selection">Select format:</label>
    <select id="format_selection" name="format_selection" class="form-control">{options}</select>
  </form>
</div>"""
    body = f"""
<div class="discover" style="margin: 0px !important;">
<h2>{e(b.title)}</h2>
<div class="single">
  <div class="book-detail-page"><div class="book-detail-card"><div class="book-detail-main">
    <div class="book-detail-cover cover"><img id="detailcover" title="{e(b.title)}" src="/cover/{b.id}/og?c=1784611965"/></div>
    <div class="book-detail-meta">
      <div class="book-detail-actions"><div class="book-action-bar" role="toolbar"><div class="action-group" role="group">
        {downloads}
        {send}
        <a target="_blank" href="/read/{b.id}/epub" class="btn btn-primary action-icon-btn" role="button" title="Read in Browser"><span class="glyphicon glyphicon-book"></span></a>
        <button type="button" class="btn btn-default action-icon-btn" id="toggle-read-btn" title="Mark As Read" data-toast-on="Marked as read" data-toast-off="Marked as unread"><span id="read-icon" class="glyphicon glyphicon-eye-close"></span></button>
      </div></div></div>
      <h2 id="title">{e(b.title)}</h2>
      <p class="author">{authors}</p>
      <div class="rating" id="detail-rating-block"><input type="number" name="rating" id="detail-rating" class="rating input-lg" data-book-id="{b.id}" value="0" /></div>
      {series}
      <div class="book-metadata">
        <div class="book-id meta-chip"><span>ID:</span><span class="meta-value">{b.id}</span></div>
        <div class="book-uuid meta-chip"><span>UUID:</span><button type="button" class="meta-pill uuid-copy" data-uuid="{b.uuid}" data-toast="UUID copied to clipboard" aria-label="Copy UUID">Copy UUID</button></div>
        <div class="book-date-added meta-chip"><span>Date added:</span><span class="meta-value">Jul 21, 2026</span></div>
        {formats}
        {languages}
        {tags}
        {shelves_html}
        {publisher}
      </div>
      <div class="meta-actions" style="display:none;">
        <form id="have_read_form" action="/ajax/toggleread/{b.id}" method="POST">
          <input type="hidden" name="csrf_token" value="{kw.get("csrf", CSRF)}">
          <input id="have_read_cb" data-checked="Mark As Unread"
                 data-unchecked="Mark As Read" type="checkbox"
                 {checked}>
        </form>
        <form id="archived_form" action="/ajax/togglearchived/{b.id}" method="POST">
          <input type="hidden" name="csrf_token" value="{kw.get("csrf", CSRF)}">
          <input id="archived_cb" data-checked="Restore from archive" data-unchecked="Add to archive" type="checkbox" {archived}>
        </form>
      </div>
    </div>
  </div>
  {description}
  <div id="shelf-action-errors" class="pull-left" role="alert"></div>
  </div></div>
  {modal}
</div>
</div>"""
    return layout(body, email=email, shelves=shelves, title=b.title, **kw)


@dataclass
class ShelfBook:
    id: int
    title: str
    authors: list[str] = field(default_factory=lambda: ["Ada Writer"])
    series: tuple[str, str] | None = None
    read: bool = False


def shelf_page(shelf: Shelf, books: list[ShelfBook], *, page: int = 1, has_next: bool = False, **kw: Any) -> str:
    entries = ""
    for b in books:
        authors = "".join(f'<a class="author-name" href="/author/stored/1">{e(shorten(a, 30))}</a>' for a in b.authors)
        series = (
            f'<p class="series">\n<a href="/series/stored/2">\n  {e(b.series[0])}\n</a>\n({b.series[1]})\n</p>'
            if b.series
            else ""
        )
        badge = '<span class="badge read glyphicon glyphicon-ok"></span>' if b.read else ""
        entries += f"""
    <div class="col-sm-3 col-lg-2 col-xs-6 book isotope-item session">
      <div class="cover">
        <a href="/book/{b.id}" data-toggle="modal" data-target="#bookDetailsModal" data-remote="false" data-book-id="{b.id}" data-book-formats="epub" class="book-cover-link">
          <span class="img" title="{e(b.title)}"><img src="/cover/{b.id}" alt="{e(b.title)}"/>{badge}</span>
        </a>
      </div>
      <div class="meta">
        <a href="/book/{b.id}" data-toggle="modal" data-target="#bookDetailsModal" data-remote="false">
          <p title="{e(b.title)}" class="title">{e(shorten(b.title, 20))}</p>
        </a>
        <p class="author">{authors}</p>
        {series}
      </div>
    </div>"""
    pagination = ""
    if has_next or page > 1:
        prev = (
            f'<li class="page-item page-previous"><a class="page-link" href="/shelf/{shelf.id}/stored/{page - 1}">&laquo;</a></li>'
            if page > 1
            else ""
        )
        nxt = (
            f'<li class="page-item page-next"><a class="page-link next" aria-label="next page" href="/shelf/{shelf.id}/stored/{page + 1}">&raquo;</a></li>'
            if has_next
            else ""
        )
        pagination = f'<div class="pagination">{prev}<li class="page-item active">{page}</li>{nxt}</div>'
    body = f"""
<div class="discover">
  <h2>Shelf: &#39;{e(shelf.name)}&#39;</h2>
  <a id="shelf_down" href="/simpleshelf/{shelf.id}" class="btn btn-primary">Download </a>
  <div class="row display-flex">{entries}
  </div>
</div>
{pagination}"""
    kw.setdefault("shelves", [shelf])
    return layout(body, **kw)


def login_page(*, csrf: str = CSRF, flashes: list[tuple[str, str]] | None = None) -> str:
    body = f"""
<div class="cwa-login"><div class="cwa-login-card">
  <form method="POST" role="form" class="cwa-login-form">
    <input type="hidden" name="next" value="/">
    <input type="hidden" name="csrf_token" value="{csrf}">
    <input type="text" id="username" name="username" value="">
    <input type="password" id="password" name="password" value="">
    <input type="checkbox" name="remember_me" checked>
  </form>
</div></div>"""
    return layout(body, csrf=None, flashes=flashes, email=None, title="Login")


def http_error(code: int, name: str) -> str:
    return f"""<!DOCTYPE html>
<html class="http-error">
  <head><title>Calibre-Web | HTTP Error (Error {code})</title></head>
  <body><div class="container-fluid"><div class="row"><div class="col">
    <h1  class="text-center">Calibre-Web</h1>
    <h1  class="text-center">Error {code}</h1>
    <h3>{name}</h3>
  </div></div></div></body>
</html>"""


def list_row(book_id: int, title: str, **kw: Any) -> dict[str, Any]:
    """A row of /ajax/listbooks as db.AlchemyEncoder writes it."""
    row: dict[str, Any] = {
        "DEFAULT_PUBDATE": "",
        "atom_timestamp": "2026-07-21T05:23:52+00:00",
        "author_sort": "Writer, Ada",
        "authors": "Ada Writer",
        "comments": "A long description that list results leave out.",
        "custom_extra_fill": [],
        "data": f"{title} - Ada Writer",
        "has_cover": 1,
        "id": book_id,
        "identifiers": "",
        "is_archived": False,
        "isbn": "",
        "languages": "English",
        "last_modified": "",
        "path": f"Ada Writer/{title} ({book_id})",
        "pubdate": "",
        "publishers": "",
        "ratings": "",
        "read_status": False,
        "registry": "",
        "series": "",
        "series_index": 1.0,
        "sort": title,
        "tags": "",
        "timestamp": "",
        "title": title,
        "uuid": f"00000000-0000-4000-8000-{book_id:012d}",
    }
    row.update(kw)
    return row


def listbooks(rows: list[dict[str, Any]], total: int | None = None) -> dict[str, Any]:
    n = len(rows) if total is None else total
    return {"totalNotFiltered": n, "total": n, "rows": rows}


def book_json(book: Book, *, sizes: dict[str, int] | None = None, raw_size: str | None = None) -> str:
    """/ajax/book/<uuid> as templates/json.txt renders it (whitespace included)."""
    sizes = sizes or {"EPUB": 10702067}
    fmt_meta = ",\n".join(
        f'    "{fmt}": {{\n      "mtime": "2026-07-21 05:32:45.891390+00:00",\n      "size": {raw_size or sizes.get(fmt, 1000)},\n      "path": ""\n    }}'
        for fmt, _ in book.formats
    )
    return (
        "{\n"
        '  "pubdate": "2026-06-09 00:00:00+00:00",\n'
        f'  "title": {json.dumps(book.title)},\n'
        f'  "format_metadata": {{\n  \n{fmt_meta}\n    \n  }},\n'
        f'  "formats": [\n  \n    {", ".join(json.dumps(f) for f, _ in book.formats)}\n  \n  ],\n'
        '  "series": null,\n'
        f'  "cover": "/opds/cover/{book.id}",\n'
        '  "languages": [\n  \n    "eng"\n  \n  ],\n'
        f'  "comments": {json.dumps(book.description)},\n'
        f'  "tags": [{", ".join(json.dumps(t) for t in book.tags + ["Hidden Tag"])}],\n'
        f'  "application_id": {book.id},\n'
        '  "series_index": 2.0,\n'
        '  "last_modified": "2026-07-21 05:32:45.891390+00:00",\n'
        '  "author_sort": "Writer, Ada",\n'
        f'  "uuid": "{book.uuid}",\n'
        '  "timestamp": "2026-07-21 05:23:52.400037+00:00",\n'
        '  "rating": "8.0",\n'
        f'  "authors": [{", ".join(json.dumps(a) for _, a in book.authors)}],\n'
        '  "publishers": [\n  \n    "Example Press"\n  \n  ],\n'
        '  "other_formats": {\n   },\n'
        f'  "title_sort": {json.dumps(book.title)}\n'
        "}"
    )


def task(
    user: str, book_id: int | None, title: str, stat: int, *, kind: str = "E-mail", error: str | None = None
) -> dict[str, Any]:
    """An entry of /ajax/emailstat (tasks_status.render_task_status)."""
    link = f'<a href="/book/{book_id}">{e(title)}</a>' if book_id else e(title)
    message = f"{kind}: {link} send to eReader" if kind == "E-mail" else f"{kind}: MOBI -> EPUB: {link}"
    status = {0: "Waiting", 1: "Failed", 2: "Started", 3: "Finished", 4: "Ended", 5: "Cancelled"}[stat]
    out: dict[str, Any] = {
        "taskMessage": message,
        "progress": f"{100 if stat == 3 else 0} %",
        "user": e(user),
        "task_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
        "stat": stat,
        "is_cancellable": True,
        "error": error,
        "status": status,
    }
    if stat != 0:
        out["starttime"] = "2026-11-04 21:10"
        out["runtime"] = " 3s"
    return out
