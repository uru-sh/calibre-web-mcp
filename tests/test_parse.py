"""The parsers on pages and JSON shaped like Calibre-Web-Automated v4.0.8's."""

from __future__ import annotations

import json

import pytest
from pages import Book, Magic, Shelf, ShelfBook, book_json, detail, layout, list_row, listbooks, shelf_page, task

from calibre_web_mcp import parse
from calibre_web_mcp.client import csrf_from_html, danger_flashes
from calibre_web_mcp.errors import UpstreamError
from calibre_web_mcp.service import listbooks_window


def test_list_row() -> None:
    row = list_row(
        7,
        "Tide Tables",
        authors="Ada Writer & Bo Second|Jr.",
        tags="Travel,Maritime History",
        series="Coastal Works",
        series_index=2.0,
        languages="English,Spanish",
        publishers="Example Press",
        read_status=True,
        is_archived=True,
    )
    assert parse.book_row(row) == {
        "id": 7,
        "title": "Tide Tables",
        "authors": ["Ada Writer", "Bo Second,Jr."],
        "series": "Coastal Works",
        "series_index": 2,
        "tags": ["Travel", "Maritime History"],
        "languages": ["English", "Spanish"],
        "publisher": "Example Press",
        "read": True,
        "archived": True,
        "added": "2026-07-21T05:23:52+00:00",
    }


def test_list_row_minimal_and_no_description() -> None:
    out = parse.book_row(list_row(3, "Plain"))
    assert out == {
        "id": 3,
        "title": "Plain",
        "authors": ["Ada Writer"],
        "languages": ["English"],
        "read": False,
        "added": "2026-07-21T05:23:52+00:00",
    }
    assert "comments" not in out and "series_index" not in out


def test_listbooks_shape() -> None:
    total, rows = parse.listbooks(listbooks([list_row(1, "A"), list_row(2, "B")], total=40))
    assert total == 40 and [r["id"] for r in rows] == [1, 2]
    with pytest.raises(UpstreamError):
        parse.listbooks({"rows": "nope"})
    with pytest.raises(UpstreamError):
        parse.listbooks([])


def test_detail_page() -> None:
    book = Book(read=True, shelves=[(3, "To read"), (5, "Gifts & Loans")], send_options=[("Epub", 0), ("Pdf", 0)])
    page = parse.detail_page(detail(book), 164)
    assert page["title"] == "A Field Guide to Lighthouses"
    assert page["authors"] == ["Ada Writer"]
    assert page["series"] == "Coastal Works"
    assert page["uuid"] == book.uuid
    assert page["read"] is True and page["archived"] is False
    assert page["shelves"] == [{"id": 3, "name": "To read"}, {"id": 5, "name": "Gifts & Loans"}]
    assert page["formats"] == [{"format": "EPUB", "size": "10.2 MiB"}]
    assert page["tags"] == ["Travel", "Maritime History"]
    assert page["languages"] == ["English"] and page["publishers"] == ["Example Press"]
    assert page["can_download"] is True
    assert page["ereader_configured"] is True
    assert page["sendable"] == [{"format": "Epub", "convert": 0}, {"format": "Pdf", "convert": 0}]
    assert "mapped" in page["description_html"] and "Description:" not in page["description_html"]


def test_detail_page_variants() -> None:
    unread = parse.detail_page(detail(Book(read=False, editor=False)), 164)
    assert unread["read"] is False and unread["tags"] == ["Travel", "Maritime History"]
    direct = parse.detail_page(detail(Book(additional_emails=False, send_options=[("Epub", 1)])), 164)
    assert direct["sendable"] == [{"format": "Epub", "convert": 1}]
    no_mail = parse.detail_page(detail(Book(), email=None), 164)
    assert no_mail["ereader_configured"] is False and no_mail["sendable"] == [] and not no_mail["send_button"]
    no_dl = parse.detail_page(detail(Book(can_download=False)), 164)
    assert no_dl["can_download"] is False and no_dl["sendable"] == []
    no_series = parse.detail_page(detail(Book(series=None, description=None)), 164)
    assert no_series["series"] is None and no_series["description_html"] is None


def test_detail_page_keeps_only_send_choices_that_fit_a_url() -> None:
    odd = [("Epub/../../admin", 0), ("Ep%2Fub", 0), ("Ep ub", 0), ("Épub", 0), ("Pdf", 9), ("Azw3", 2), ("Pdf", 0)]
    page = parse.detail_page(detail(Book(send_options=odd)), 164)
    assert page["sendable"] == [{"format": "Azw3", "convert": 2}, {"format": "Pdf", "convert": 0}]
    direct = parse.detail_page(detail(Book(additional_emails=False, send_options=[("../epub", 0)])), 164)
    assert direct["sendable"] == [] and direct["send_button"]


def test_detail_page_format_pills_are_format_names() -> None:
    page = parse.detail_page(detail(Book(formats=[("EPUB", "1 MiB"), ("ORIGINAL_EPUB", "2 MiB"), ("A B", "3 MiB")])), 164)
    assert page["formats"] == [{"format": "EPUB", "size": "1 MiB"}, {"format": "ORIGINAL_EPUB", "size": "2 MiB"}]


def test_detail_page_unexpected() -> None:
    with pytest.raises(UpstreamError):
        parse.detail_page(layout("<p>no book here</p>"), 1)


def test_book_json_as_rendered() -> None:
    meta = parse.book_json(json.loads(book_json(Book())))
    assert meta["id"] == 164
    assert meta["sizes"] == {"EPUB": 10702067}
    assert meta["added"] == "2026-07-21T05:23:52+00:00"
    assert meta["published"] == "2026-06-09"
    assert meta["rating"] == 4
    assert meta["series_index"] == 2


def test_book_json_with_a_missing_size_is_not_json() -> None:
    # json.txt prints uncompressed_size raw: a NULL size renders as None.
    with pytest.raises(ValueError):
        json.loads(book_json(Book(), raw_size="None"))


def test_no_pubdate() -> None:
    assert parse.iso_date("0101-01-01 00:00:00+00:00") is None
    assert parse.iso_time("") is None and parse.iso_time("garbage") is None


def test_html_to_text() -> None:
    text, cut = parse.html_to_text("<div><p>One <b>two</b></p><script>alert(1)</script><p>three<br>four</p></div>", 100)
    assert text == "One two\nthree\nfour"
    assert not cut
    assert parse.html_to_text("Plain &amp; simple", 100) == ("Plain & simple", False)
    long, cut = parse.html_to_text("<p>" + "word " * 100 + "</p>", 20)
    assert cut and long is not None and len(long) <= 21
    assert parse.html_to_text(None, 10) == (None, False)


def test_sidebar_shelves() -> None:
    long_name = "Books to read when the evenings get long and the wind is up over the harbour"
    page = layout(
        "",
        shelves=[Shelf(1, "To read", 3), Shelf(2, "Family shelf", 12, public=True), Shelf(3, long_name, 1), Shelf(4, "A & B", 0)],
        magic=[Magic(9, "Currently Reading", 0), Magic(3, "Yet to Read", 145, public=True)],
    )
    shelves, magic = parse.sidebar_shelves(page)
    assert shelves == [
        {"id": 1, "name": "To read", "public": False, "books": 3},
        {"id": 2, "name": "Family shelf", "public": True, "books": 12},
        {"id": 3, "name": long_name, "public": False, "books": 1},
        {"id": 4, "name": "A & B", "public": False, "books": 0},
    ]
    assert magic == [
        {"id": 9, "name": "Currently Reading", "public": False, "books": 0},
        {"id": 3, "name": "Yet to Read", "public": True, "books": 145},
    ]


def test_sidebar_ignores_shelf_pills_on_the_book_page() -> None:
    page = detail(Book(shelves=[(3, "To read")]), shelves=[Shelf(3, "To read", 1)])
    shelves, _ = parse.sidebar_shelves(page)
    assert shelves == [{"id": 3, "name": "To read", "public": False, "books": 1}]


def test_shorten_title_matches_jinja() -> None:
    assert parse.shorten_title("short name", 40) == "short name"
    assert parse.shorten_title("x" * 45, 40) == "x" * 37 + "[..]"


def test_shelf_page() -> None:
    books = [
        ShelfBook(
            10,
            "A Very Long Title That The Grid Shortens",
            authors=["Ada Writer", "Bo Second"],
            series=("Coastal Works", "1.5"),
            read=True,
        ),
        ShelfBook(11, "Short"),
    ]
    got, has_next = parse.shelf_page(shelf_page(Shelf(3, "To read", 2), books, has_next=True))
    assert has_next
    assert got == [
        {
            "id": 10,
            "title": "A Very Long Title That The Grid Shortens",
            "authors": ["Ada Writer", "Bo Second"],
            "series": "Coastal Works",
            "series_index": 1.5,
            "read": True,
        },
        {"id": 11, "title": "Short", "authors": ["Ada Writer"], "read": False},
    ]
    _, more = parse.shelf_page(shelf_page(Shelf(3, "To read", 2), books, page=2))
    assert not more


def test_tasks_keep_only_this_user() -> None:
    doc = [
        task("reader", 164, "Tide & Tables", 2),
        task("someone else", 165, "Not mine", 0),
        task("Reader", 7, "Converted", 1, kind="Convert", error="Calibre failed with error: x"),
        task("reader", None, "Thumbnails", 3, kind="Thumbnails"),
    ]
    got = parse.tasks(doc, "reader")
    assert [t["book_id"] for t in got] == [164, 7, None]
    assert got[0]["status"] == "started" and got[0]["kind"] == "E-mail"
    assert got[0]["description"] == "Tide & Tables send to eReader"
    assert got[1]["status"] == "failed" and got[1]["error"].startswith("Calibre failed")
    assert got[2]["progress_percent"] == 100
    with pytest.raises(UpstreamError):
        parse.tasks({"not": "a list"}, "reader")


def test_csrf_and_flashes() -> None:
    page = layout(
        "",
        csrf="tok-abc",
        flashes=[("success", "Shelf x created"), ("error", "A private shelf with the name 'x' already exists.")],
    )
    assert csrf_from_html(page) == "tok-abc"
    assert csrf_from_html("<p>none</p>") is None
    assert danger_flashes(page) == ["A private shelf with the name 'x' already exists."]


@pytest.mark.parametrize(("offset", "limit"), [(0, 25), (1, 3), (25, 25), (7, 3), (13, 10), (99, 7), (1, 100), (250, 100)])
def test_listbooks_window_lands_on_the_offset(offset: int, limit: int) -> None:
    req_offset, size, skip = listbooks_window(offset, limit)
    assert size >= limit
    # What web.py's list_books and db.fill_indexpage_with_archived_books compute:
    page = req_offset / size + 1
    assert int(int(size) * (page - 1)) + skip == offset


def test_listbooks_window_needs_it() -> None:
    # The upstream rounding is real: offset 1 with page size 3 comes back as 0.
    assert int(3 * ((1 / 3 + 1) - 1)) == 0
