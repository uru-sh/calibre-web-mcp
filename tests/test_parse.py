"""The shaping of v5's answers."""

from __future__ import annotations

import pytest
from api import book, fmt, listing, named, plain_book, row, task

from calibre_web_mcp import parse
from calibre_web_mcp.errors import UpstreamError


def test_list_row() -> None:
    doc = book(
        7,
        title="Tide Tables",
        authors=named("Ada Writer", "Second, Jr., Bo"),
        languages=named("English", "Spanish"),
        publishers=named("Example Press", "Another"),
        read=True,
        archived=True,
        series_index=2.5,
    )
    assert parse.list_row(doc) == {
        "id": 7,
        "title": "Tide Tables",
        "authors": ["Ada Writer", "Second, Jr., Bo"],
        "series": "Coastal Works",
        "series_index": 2.5,
        "tags": ["Travel", "Maritime History"],
        "languages": ["English", "Spanish"],
        "publisher": "Example Press, Another",
        "read": True,
        "archived": True,
        "added": "2026-07-21T05:23:52+00:00",
    }


def test_list_row_minimal() -> None:
    assert parse.list_row(plain_book(5, "x") | {"languages": [], "date_added": None}) == {
        "id": 5,
        "title": "x",
        "authors": ["Ada Writer"],
        "read": False,
    }


def test_a_book_in_progress_is_not_read() -> None:
    assert parse.book(book(read_status="in_progress"))["read"] is False


def test_book_ids_and_unexpected_lists() -> None:
    assert parse.book_ids(listing([3, 2], total=9)) == (9, [3, 2])
    for doc in ({}, {"items": None}, {"items": ["x"]}, {"items": [{"title": "no id"}]}):
        with pytest.raises(UpstreamError):
            parse.book_ids(doc)


def test_shelf_book() -> None:
    assert parse.shelf_book(row(3, "One", series="Coastal Works", series_index=3.0, read=True)) == {
        "id": 3,
        "title": "One",
        "authors": ["Ada Writer"],
        "series": "Coastal Works",
        "series_index": 3,
        "read": True,
    }


@pytest.mark.parametrize(
    ("size", "text"),
    [(0, "0 Bytes"), (1000, "1000 Bytes"), (1024, "1.0 KiB"), (10702067, "10.2 MiB"), (3 * 1024**3, "3.0 GiB")],
)
def test_file_size(size: int, text: str) -> None:
    assert parse.formats({"formats": [fmt("PDF", size)]}) == [{"format": "PDF", "size": text, "bytes": size}]


def test_description() -> None:
    text = "<div><p>One &amp; two<br>three</p><style>p{}</style><script>alert('x')</script><ul><li>a <b>b</b><li>c</ul></div>"
    assert parse.description(text, 100) == ("One & two\nthree\na b\nc", False)
    assert parse.description("<p>one two three</p>", 7) == ("one two…", True)
    assert parse.description("just text, 1 < 2", 100) == ("just text, 1 < 2", False)
    for nothing in (None, "", "<p> </p>"):
        assert parse.description(nothing, 100) == ("", False)


def test_tasks_keep_only_this_user() -> None:
    rows = [
        task("reader", 164, "A &amp; B", 2) | {"progress": "45 %"},
        task("someone else", 5, "Theirs", 3),
        task("Reader", 7, "Mine", 0) | {"taskMessage": "Cleaning up", "stat": 9},
    ]
    first, second = parse.tasks(rows, "reader")
    assert first == {
        "task_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
        "kind": "E-mail",
        "book_id": 164,
        "description": "A & B send to eReader",
        "status": "started",
        "progress_percent": 45,
        "started": "2026-11-04 21:10",
        "runtime": "3s",
    }
    assert (second["kind"], second["description"], second["book_id"], second["status"]) == (
        "task",
        "Cleaning up",
        None,
        "unknown",
    )
    assert "example.com" not in str([first, second])
