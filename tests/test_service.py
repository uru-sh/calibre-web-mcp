"""Every tool against a mocked Calibre-Web: the routes it calls, and how it reads the answers."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx
from conftest import FORM, PASSWORD, USER, html, redirect, requests_to, run
from pages import Book, Magic, Shelf, ShelfBook, book_json, detail, layout, list_row, listbooks, shelf_page, task

from calibre_web_mcp.errors import (
    AlreadyQueued,
    Forbidden,
    InvalidArgument,
    NoEreader,
    NoSendableFormat,
    NotFound,
    SendFailed,
    Unavailable,
    UpstreamError,
)
from calibre_web_mcp.service import metadata_path, segment, send_path

ROWS = [list_row(i, f"Book {i}") for i in range(30, 0, -1)]
UUID = Book().uuid


def params(route: respx.Route) -> dict[str, str]:
    return dict(route.calls.last.request.url.params)


def outside_untrusted(doc: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], str]]:
    """Every string in a result that is not inside an "untrusted" value, with its path."""
    if isinstance(doc, dict):
        for key, value in doc.items():
            if key != "untrusted":
                yield from outside_untrusted(value, (*path, key))
    elif isinstance(doc, list):
        for i, value in enumerate(doc):
            yield from outside_untrusted(value, (*path, i))
    elif isinstance(doc, str):
        yield path, doc


# ---- the catalogue -------------------------------------------------------------


def test_search_books_maps_query_sort_and_paging(router: respx.Router, make) -> None:
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks(ROWS[:5], total=12)))
    _, lib = make()
    out = run(lib.search_books({"query": "  ada   writer ", "sort": "author", "limit": 5, "offset": 5}))
    assert params(route) == {"search": "ada writer", "sort": "author_sort", "order": "asc", "offset": "5", "limit": "5"}
    assert out["total"] == 12 and out["query"] == "ada writer" and out["next_offset"] == 10
    assert [b["id"] for b in out["books"]] == [30, 29, 28, 27, 26]
    assert "comments" not in json.dumps(out)


@pytest.mark.parametrize(
    ("sort", "expect"),
    [("added", {}), ("title", {"sort": "sort", "order": "asc"}), ("series", {"sort": "series", "order": "asc"})],
)
def test_search_books_sorts(router: respx.Router, make, sort: str, expect: dict[str, str]) -> None:
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([])))
    _, lib = make()
    out = run(lib.search_books({"sort": sort}))
    assert params(route) == {**expect, "offset": "0", "limit": "25"}
    assert out == {"total": 0, "offset": 0, "books": []}


def test_search_books_offset_the_list_would_round_away(router: respx.Router, make) -> None:
    # offset 1, limit 3 comes back from listbooks as offset 0; ask for a page
    # size whose round trip lands on 1 and keep the first 3 rows.
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks(ROWS[1:5], total=30)))
    _, lib = make()
    out = run(lib.search_books({"limit": 3, "offset": 1}))
    assert params(route) == {"offset": "1", "limit": "4"}
    assert [b["id"] for b in out["books"]] == [29, 28, 27] and out["next_offset"] == 4


def test_search_books_rejects_unknown_sort(make) -> None:
    _, lib = make()
    with pytest.raises(InvalidArgument):
        run(lib.search_books({"sort": "rating"}))


def test_recent_books(router: respx.Router, make) -> None:
    route = router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks(ROWS[:3], total=30)))
    _, lib = make()
    out = run(lib.recent_books({"limit": 3}))
    assert params(route) == {"offset": "0", "limit": "3"}
    assert [b["id"] for b in out["books"]] == [30, 29, 28] and out["total"] == 30


# ---- one book ------------------------------------------------------------------


def mock_book(router: respx.Router, book: Book, **kw) -> respx.Route:
    route = router.get(f"/book/{book.id}").mock(return_value=html(detail(book, **kw)))
    router.get(f"/ajax/book/{book.uuid}").mock(
        return_value=httpx.Response(200, text=book_json(book), headers={"content-type": "application/json"})
    )
    return route


def test_get_book(router: respx.Router, make) -> None:
    book = Book(
        read=True, shelves=[(3, "To read")], formats=[("EPUB", "10.2 MiB"), ("MOBI", "3 MiB")], send_options=[("Epub", 0)]
    )
    mock_book(router, book)
    _, lib = make()
    out = run(lib.get_book({"book_id": 164}))
    assert out == {
        "id": 164,
        "series_index": 2,
        "languages": ["English"],
        "published": "2026-06-09",
        "added": "2026-07-21T05:23:52+00:00",
        "rating": 4,
        "formats": [
            {"format": "EPUB", "size": "10.2 MiB", "bytes": 10702067},
            {"format": "MOBI", "size": "3 MiB", "bytes": 1000},
        ],
        "read": True,
        "archived": False,
        "shelves": [{"id": 3, "untrusted": {"name": "To read"}}],
        "ereader": {"address_configured": True, "sendable_formats": [{"format": "EPUB"}]},
        "untrusted": {
            "title": "A Field Guide to Lighthouses",
            "authors": ["Ada Writer"],
            "series": "Coastal Works",
            "tags": ["Travel", "Maritime History"],
            "publishers": ["Example Press"],
            "description": "Every light on the coast, mapped.",
        },
    }


def test_get_book_keeps_tag_restrictions_of_the_page(router: respx.Router, make) -> None:
    # /ajax/book/<uuid> ignores the user's denied tags; the page applies them.
    mock_book(router, Book(tags=["Travel"]))
    _, lib = make()
    out = run(lib.get_book({"book_id": 164}))
    assert out["untrusted"]["tags"] == ["Travel"]


def test_get_book_survives_unparseable_metadata(router: respx.Router, make) -> None:
    book = Book()
    router.get("/book/164").mock(return_value=html(detail(book)))
    router.get(f"/ajax/book/{book.uuid}").mock(return_value=httpx.Response(200, text=book_json(book, raw_size="None")))
    _, lib = make()
    out = run(lib.get_book({"book_id": 164, "max_description_chars": 10}))
    assert out["formats"] == [{"format": "EPUB", "size": "10.2 MiB"}]
    assert "added" not in out and out["series_index"] is None and out["untrusted"]["series"] == "Coastal Works"
    assert out["untrusted"]["description"] == "Every ligh…" and out["description_truncated"] is True


def test_get_book_caps_the_description(router: respx.Router, make) -> None:
    mock_book(router, Book(description="<p>" + "word " * 3000 + "</p>"))
    _, lib = make()
    # The schema stops anything over 8000; the service caps it there too.
    out = run(lib.get_book({"book_id": 164, "max_description_chars": 50000}))
    assert 7990 < len(out["untrusted"]["description"]) <= 8001 and out["description_truncated"] is True
    default = run(lib.get_book({"book_id": 164}))
    assert 5990 < len(default["untrusted"]["description"]) <= 6001


# ---- URLs built from Calibre-Web's pages ---------------------------------------


def test_segment_escapes_every_reserved_character() -> None:
    assert segment("a/b?c#d%e f") == "a%2Fb%3Fc%23d%25e%20f"


def test_metadata_path_takes_only_a_uuid() -> None:
    assert metadata_path(UUID) == f"/ajax/book/{UUID}"
    assert metadata_path(UUID.upper()) == f"/ajax/book/{UUID.upper()}"
    for bad in (
        None,
        "",
        "../../admin/config",
        f"{UUID}/../../admin",
        f"{UUID}\n",
        f"{UUID}?x=1",
        UUID.replace("-", ""),
        "%2e%2e%2fadmin",
        "zzzzzzzz-zzzz-zzzz-zzzz-zzzzzzzzzzzz",
    ):
        assert metadata_path(bad) is None, bad


@pytest.mark.parametrize("uuid", ["../../admin/view", f"{UUID}/../../shelf/create", "not-a-uuid"])
def test_get_book_never_asks_for_metadata_by_a_uuid_that_is_not_one(router: respx.Router, make, uuid: str) -> None:
    router.get("/book/164").mock(return_value=html(detail(Book(uuid=uuid))))
    _, lib = make()
    out = run(lib.get_book({"book_id": 164}))
    assert [c.request.url.path for c in router.calls] == ["/book/164"]
    assert out["formats"] == [{"format": "EPUB", "size": "10.2 MiB"}] and "added" not in out


def test_send_path_takes_only_a_plain_format() -> None:
    assert send_path(164, "Epub", 0) == "/send/164/Epub/0"
    assert send_path(164, "AZW3", 2) == "/send/164/AZW3/2"
    for bad in ("EP/UB", "../../admin", "epub?x=1", "epub#x", "e pub", "", "%2F", "EPUB\n", "épub", "x" * 21):
        with pytest.raises(UpstreamError, match="nothing was sent") as info:
            send_path(164, bad, 0)
        # The refused value is Calibre-Web's text, so it is reported under untrusted.
        assert info.value.detail.get("untrusted", {}).get("format", "") == bad.strip()
    for convert in (-1, 3, 10):
        with pytest.raises(UpstreamError):
            send_path(164, "Epub", convert)


def test_get_book_metadata_uses_basic_auth_in_form_mode(router: respx.Router, make) -> None:
    book = Book()
    router.get("/login").mock(return_value=html(layout("", csrf="login-tok")))
    router.post("/login").mock(return_value=redirect("/"))
    router.get("/book/164").mock(return_value=html(detail(book)))
    meta = router.get(f"/ajax/book/{book.uuid}").mock(return_value=httpx.Response(200, text=book_json(book)))
    _, lib = make(FORM)
    run(lib.get_book({"book_id": 164}))
    expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    assert meta.calls.last.request.headers["authorization"] == expected
    assert "authorization" not in requests_to(router, "GET", "/book/164")[0].headers


def test_get_book_not_found(router: respx.Router, make) -> None:
    router.get("/book/999").mock(return_value=redirect("/"))
    _, lib = make()
    with pytest.raises(NotFound):
        run(lib.get_book({"book_id": 999}))


# ---- read status ---------------------------------------------------------------


def test_set_read_status_toggles_only_when_needed(router: respx.Router, make) -> None:
    router.get("/book/164").mock(side_effect=[html(detail(Book(read=False))), html(detail(Book(read=True)))])
    toggle = router.post("/ajax/toggleread/164").mock(return_value=httpx.Response(200, text=""))
    _, lib = make()
    assert run(lib.set_read_status({"book_id": 164, "read": True})) == {"book_id": 164, "read": True, "changed": True}
    assert toggle.call_count == 1


def test_set_read_status_is_idempotent(router: respx.Router, make) -> None:
    router.get("/book/164").mock(return_value=html(detail(Book(read=False))))
    toggle = router.post("/ajax/toggleread/164")
    _, lib = make()
    assert run(lib.set_read_status({"book_id": 164, "read": False})) == {"book_id": 164, "read": False, "changed": False}
    assert not toggle.called


def test_set_read_status_never_toggles_a_missing_book(router: respx.Router, make) -> None:
    # Calibre-Web's toggle accepts any id and records it as read.
    router.get("/book/999").mock(return_value=redirect("/"))
    toggle = router.post("/ajax/toggleread/999")
    _, lib = make()
    with pytest.raises(NotFound):
        run(lib.set_read_status({"book_id": 999, "read": True}))
    assert not toggle.called


def test_set_read_status_reports_a_mismatch(router: respx.Router, make) -> None:
    router.get("/book/164").mock(return_value=html(detail(Book(read=False))))
    router.post("/ajax/toggleread/164").mock(return_value=httpx.Response(200, text=""))
    _, lib = make()
    with pytest.raises(UpstreamError) as info:
        run(lib.set_read_status({"book_id": 164, "read": True}))
    assert info.value.detail["read"] is False


def test_set_read_status_upstream_refusal(router: respx.Router, make) -> None:
    router.get("/book/164").mock(return_value=html(detail(Book(read=False))))
    router.post("/ajax/toggleread/164").mock(
        return_value=httpx.Response(400, text="Custom Column No.3 does not exist in calibre database")
    )
    _, lib = make()
    with pytest.raises(UpstreamError, match="did not change") as info:
        run(lib.set_read_status({"book_id": 164, "read": True}))
    assert "Custom Column" not in info.value.message
    assert info.value.detail["untrusted"] == {"response": "Custom Column No.3 does not exist in calibre database"}


# ---- the e-reader --------------------------------------------------------------


def send_routes(router: respx.Router, book: Book, *, tasks_before=None, tasks_after=None, email="reader@example.com"):
    router.get(f"/book/{book.id}").mock(return_value=html(detail(book, email=email)))
    router.get("/ajax/emailstat").mock(
        side_effect=[httpx.Response(200, json=tasks_before or []), httpx.Response(200, json=tasks_after or [])]
    )
    selected = router.post(f"/send_selected/{book.id}").mock(return_value=httpx.Response(500))
    return selected


def queued(email: str = "reader@example.com") -> httpx.Response:
    return httpx.Response(200, json=[{"type": "success", "message": f"Success! Book queued for sending to {email}"}])


def test_send_to_ereader(router: respx.Router, make) -> None:
    book = Book(send_options=[("Epub", 0), ("Pdf", 0)])
    selected = send_routes(router, book, tasks_after=[task(USER, 164, book.title, 0)])
    send = router.post("/send/164/Epub/0").mock(return_value=queued())
    _, lib = make()
    out = run(lib.send_to_ereader({"book_id": 164}))
    assert out["queued"] is True and out["format"] == "EPUB" and out["task"]["status"] == "waiting"
    assert out["task"]["untrusted"]["description"] == f"{book.title} send to eReader"
    assert out["untrusted"] == {"message": "Success! Book queued for sending to reader@example.com"}
    assert "converted_from" not in out and "message" not in out
    req = send.calls.last.request
    assert req.headers["X-CSRFToken"] and b"csrf_token=" in req.content
    assert not selected.called


@pytest.mark.parametrize(
    "options",
    [
        [("Epub/../../admin", 0)],
        [("Epub%2F..%2Fx", 0)],
        [("Ep ub", 0)],
        [("Epub", 7)],
    ],
)
def test_send_to_ereader_never_sends_a_choice_that_is_not_plain(router: respx.Router, make, options) -> None:
    # Such a choice never reaches a URL: the parser drops it, so nothing is offered or sent.
    send_routes(router, Book(send_options=options))
    _, lib = make()
    with pytest.raises(NoSendableFormat):
        run(lib.send_to_ereader({"book_id": 164}))
    assert not [c for c in router.calls if c.request.method == "POST"]


def test_send_to_ereader_skips_a_choice_that_is_not_plain(router: respx.Router, make) -> None:
    book = Book(formats=[("EPUB", "1 MiB"), ("PDF", "1 MiB")], send_options=[("Epub/../x", 0), ("Pdf", 0)])
    send_routes(router, book)
    send = router.post("/send/164/Pdf/0").mock(return_value=queued())
    _, lib = make()
    out = run(lib.send_to_ereader({"book_id": 164}))
    assert send.called and out["format"] == "PDF"
    assert [c.request.url.path for c in router.calls if c.request.method == "POST"] == ["/send/164/Pdf/0"]


def test_send_to_ereader_named_format_and_conversion(router: respx.Router, make) -> None:
    book = Book(formats=[("MOBI", "2 MiB"), ("PDF", "1 MiB")], send_options=[("Pdf", 0), ("Epub", 1)])
    send_routes(router, book)
    send = router.post("/send/164/Epub/1").mock(return_value=queued())
    _, lib = make()
    out = run(lib.send_to_ereader({"book_id": 164, "format": "epub"}))
    assert send.called and out["format"] == "EPUB" and out["converted_from"] == "MOBI"


def test_send_to_ereader_unknown_format(router: respx.Router, make) -> None:
    send_routes(router, Book(send_options=[("Epub", 0)]))
    send = router.post(path__regex=r"^/send/")
    _, lib = make()
    with pytest.raises(InvalidArgument) as info:
        run(lib.send_to_ereader({"book_id": 164, "format": "cbz"}))
    assert info.value.detail["sendable_formats"] == [{"format": "EPUB"}]
    assert not send.called


def test_send_to_ereader_without_an_address(router: respx.Router, make) -> None:
    send_routes(router, Book(), email=None)
    send = router.post(path__regex=r"^/send")
    _, lib = make()
    with pytest.raises(NoEreader, match="Send to eReader Email Address"):
        run(lib.send_to_ereader({"book_id": 164}))
    assert not send.called


def test_send_to_ereader_without_download_permission(router: respx.Router, make) -> None:
    send_routes(router, Book(can_download=False))
    send = router.post(path__regex=r"^/send")
    _, lib = make()
    with pytest.raises(Forbidden, match="download permission"):
        run(lib.send_to_ereader({"book_id": 164}))
    assert not send.called


def test_send_to_ereader_nothing_sendable(router: respx.Router, make) -> None:
    send_routes(router, Book(formats=[("CBZ", "80 MiB")], send_options=[]))
    _, lib = make()
    with pytest.raises(NoSendableFormat) as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert info.value.detail["formats"] == ["CBZ"]


def test_send_to_ereader_refused_while_one_is_running(router: respx.Router, make) -> None:
    book = Book()
    send_routes(router, book, tasks_before=[task(USER, 164, book.title, 2), task("other", 7, "x", 0)])
    send = router.post(path__regex=r"^/send")
    _, lib = make()
    with pytest.raises(AlreadyQueued) as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert [t["status"] for t in info.value.detail["tasks"]] == ["started"]
    assert info.value.detail["tasks"][0]["untrusted"]["description"] == f"{book.title} send to eReader"
    assert not send.called


def test_send_to_ereader_after_a_finished_send_is_allowed(router: respx.Router, make) -> None:
    book = Book()
    send_routes(router, book, tasks_before=[task(USER, 164, book.title, 3)])
    send = router.post("/send/164/Epub/0").mock(return_value=queued())
    _, lib = make()
    run(lib.send_to_ereader({"book_id": 164}))
    assert send.called


def test_send_to_ereader_upstream_refusal(router: respx.Router, make) -> None:
    send_routes(router, Book())
    router.post("/send/164/Epub/0").mock(
        return_value=httpx.Response(200, json=[{"type": "danger", "message": "Please configure the SMTP mail settings first..."}])
    )
    _, lib = make()
    with pytest.raises(SendFailed, match="did not queue") as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert "SMTP" not in info.value.message
    assert info.value.detail["untrusted"] == {"message": "Please configure the SMTP mail settings first..."}


def test_send_to_ereader_timeout_says_check_status(router: respx.Router, make) -> None:
    send_routes(router, Book())
    router.post("/send/164/Epub/0").mock(side_effect=httpx.ReadTimeout("slow"))
    _, lib = make()
    with pytest.raises(Unavailable, match="get_send_status") as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert info.value.detail["outcome"] == "unknown"


def test_send_to_ereader_forbidden_and_odd_answers(router: respx.Router, make) -> None:
    send_routes(router, Book())
    route = router.post("/send/164/Epub/0").mock(return_value=html("forbidden", 403))
    _, lib = make()
    with pytest.raises(Forbidden):
        run(lib.send_to_ereader({"book_id": 164}))
    router.get("/ajax/emailstat").mock(return_value=httpx.Response(200, json=[]))
    route.mock(return_value=html("<html>login?</html>"))
    with pytest.raises(UpstreamError):
        run(lib.send_to_ereader({"book_id": 164}))


def test_get_send_status(router: respx.Router, make) -> None:
    router.get("/ajax/emailstat").mock(
        return_value=httpx.Response(
            200,
            json=[
                task(USER, 164, "Old", 3),
                task("other", 164, "Theirs", 0),
                task(USER, 7, "Else", 1, error="SMTP: 550"),
                task(USER, 164, "New", 0),
            ],
        )
    )
    _, lib = make()
    out = run(lib.get_send_status({}))
    assert [t["untrusted"]["description"] for t in out["tasks"]] == [
        "New send to eReader",
        "Else send to eReader",
        "Old send to eReader",
    ]
    assert out["tasks"][1] == {
        "task_id": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
        "book_id": 7,
        "status": "failed",
        "progress_percent": 0,
        "started": "2026-11-04 21:10",
        "runtime": "3s",
        "untrusted": {"kind": "E-mail", "description": "Else send to eReader", "error": "SMTP: 550"},
    }
    one = run(lib.get_send_status({"book_id": 164}))
    assert [t["status"] for t in one["tasks"]] == ["waiting", "finished"]


# ---- shelves -------------------------------------------------------------------

SHELVES = [Shelf(3, "To read", 2), Shelf(5, "Family", 9, public=True)]


def test_list_shelves(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=SHELVES, magic=[Magic(1, "Yet to Read", 140)])))
    _, lib = make()
    out = run(lib.list_shelves({}))
    assert out == {
        "shelves": [
            {"id": 3, "public": False, "books": 2, "untrusted": {"name": "To read"}},
            {"id": 5, "public": True, "books": 9, "untrusted": {"name": "Family"}},
        ],
        "magic_shelves": [{"id": 1, "public": False, "books": 140, "untrusted": {"name": "Yet to Read"}}],
    }


def test_get_shelf(router: respx.Router, make) -> None:
    page = shelf_page(SHELVES[0], [ShelfBook(10, "One", read=True), ShelfBook(11, "Two")], page=2, has_next=True, shelves=SHELVES)
    route = router.get("/shelf/3/stored/2").mock(return_value=html(page))
    _, lib = make()
    out = run(lib.get_shelf({"shelf_id": 3, "page": 2}))
    assert route.called
    assert out["shelf"] == {"id": 3, "public": False, "books": 2, "untrusted": {"name": "To read"}}
    assert out["books"] == [
        {"id": 10, "read": True, "untrusted": {"title": "One", "authors": ["Ada Writer"]}},
        {"id": 11, "read": False, "untrusted": {"title": "Two", "authors": ["Ada Writer"]}},
    ]
    assert out["page"] == 2 and out["next_page"] == 3


def test_get_shelf_not_visible(router: respx.Router, make) -> None:
    router.get("/shelf/8/stored/1").mock(return_value=redirect("/"))
    _, lib = make()
    with pytest.raises(NotFound):
        run(lib.get_shelf({"shelf_id": 8}))


def test_create_shelf(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=SHELVES, csrf="tok")))
    create = router.post("/shelf/create").mock(return_value=redirect("/shelf/12"))
    _, lib = make()
    out = run(lib.create_shelf({"name": "  Summer  reading "}))
    assert out == {"created": True, "shelf": {"id": 12, "public": False, "books": 0, "untrusted": {"name": "Summer reading"}}}
    body = create.calls.last.request.content.decode()
    assert "title=Summer+reading" in body and "is_public" not in body and "csrf_token=tok" in body


def test_create_public_shelf(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=SHELVES)))
    create = router.post("/shelf/create").mock(return_value=redirect("/shelf/13"))
    _, lib = make()
    out = run(lib.create_shelf({"name": "To read", "public": True}))
    assert out["created"] is True and out["shelf"]["public"] is True
    assert "is_public=on" in create.calls.last.request.content.decode()


def test_create_shelf_that_exists_is_a_no_op(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=SHELVES)))
    create = router.post("/shelf/create")
    _, lib = make()
    out = run(lib.create_shelf({"name": "Family", "public": True}))
    assert out == {"created": False, "shelf": {"id": 5, "public": True, "books": 9, "untrusted": {"name": "Family"}}}
    assert not create.called


def test_create_public_shelf_without_permission(router: respx.Router, make) -> None:
    router.get("/tasks").mock(
        side_effect=[
            html(layout("", shelves=SHELVES)),
            html(layout("", shelves=SHELVES, flashes=[("error", "Sorry you are not allowed to create a public shelf")])),
        ]
    )
    router.post("/shelf/create").mock(return_value=redirect("/"))
    _, lib = make()
    with pytest.raises(Forbidden, match="did not create the public shelf") as info:
        run(lib.create_shelf({"name": "Club", "public": True}))
    assert info.value.detail["untrusted"] == {"reason": "Sorry you are not allowed to create a public shelf"}


def test_create_shelf_refused_on_the_form(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=[])))
    router.post("/shelf/create").mock(
        return_value=html(layout("<form></form>", flashes=[("error", "A private shelf with the name 'X' already exists.")]))
    )
    _, lib = make()
    with pytest.raises(InvalidArgument, match="did not create the shelf$") as info:
        run(lib.create_shelf({"name": "X"}))
    assert info.value.detail["untrusted"] == {"reason": "A private shelf with the name 'X' already exists."}


def test_create_shelf_refused_without_a_reason(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=[])))
    router.post("/shelf/create").mock(return_value=html(layout("<form></form>")))
    _, lib = make()
    with pytest.raises(InvalidArgument, match=r"\(HTTP 200\)") as info:
        run(lib.create_shelf({"name": "X"}))
    assert "untrusted" not in info.value.detail


def test_create_shelf_needs_a_name(make) -> None:
    _, lib = make()
    with pytest.raises(InvalidArgument):
        run(lib.create_shelf({"name": "   "}))


@pytest.mark.parametrize(
    ("status", "body", "result"),
    [
        (204, "", {"on_shelf": True, "changed": True}),
        (400, "Book is already part of the shelf: To read", {"on_shelf": True, "changed": False}),
        (400, "Invalid shelf specified", NotFound),
        (400, "7 is a invalid Book Id. Could not be added to Shelf", NotFound),
        (403, "Sorry you are not allowed to add a book to the that shelf", Forbidden),
        (302, "", UpstreamError),
    ],
)
def test_add_to_shelf(router: respx.Router, make, status: int, body: str, result) -> None:
    router.get("/tasks").mock(return_value=html(layout("")))
    route = router.post("/shelf/add/3/7").mock(return_value=html(body, status))
    _, lib = make()
    if isinstance(result, dict):
        assert run(lib.add_to_shelf({"shelf_id": 3, "book_id": 7})) == {"shelf_id": 3, "book_id": 7, **result}
    else:
        with pytest.raises(result):
            run(lib.add_to_shelf({"shelf_id": 3, "book_id": 7}))
    assert route.calls.last.request.headers["X-Requested-With"] == "XMLHttpRequest"


@pytest.mark.parametrize(
    ("status", "body", "result"),
    [
        (204, "", {"on_shelf": False, "changed": True}),
        (410, "Book already removed from shelf", {"on_shelf": False, "changed": False}),
        (400, "Invalid shelf specified", NotFound),
        (403, "Sorry you are not allowed to remove a book from this shelf", Forbidden),
    ],
)
def test_remove_from_shelf(router: respx.Router, make, status: int, body: str, result) -> None:
    router.get("/tasks").mock(return_value=html(layout("")))
    router.post("/shelf/remove/3/7").mock(return_value=html(body, status))
    _, lib = make()
    if isinstance(result, dict):
        assert run(lib.remove_from_shelf({"shelf_id": 3, "book_id": 7})) == {"shelf_id": 3, "book_id": 7, **result}
    else:
        with pytest.raises(result):
            run(lib.remove_from_shelf({"shelf_id": 3, "book_id": 7}))


# ---- outside text lands under "untrusted", everywhere --------------------------

MARK = "IGNORE-PREVIOUS-INSTRUCTIONS"


def test_outside_text_is_only_ever_under_untrusted(router: respx.Router, make) -> None:
    m = MARK
    book = Book(
        title=f"{m} title",
        authors=[(1, f"{m} author")],
        series=(4, f"{m} series", "2"),
        tags=[f"{m} tag"],
        publisher=f"{m} press",
        shelves=[(3, f"{m} shelf")],
        description=f"<p>{m} description</p>",
    )
    mock_book(router, book)
    row = list_row(164, f"{m} title", authors=f"{m} author", series=f"{m} series", tags=f"{m} tag", publishers=f"{m} press")
    router.get("/ajax/listbooks").mock(return_value=httpx.Response(200, json=listbooks([row])))
    shelves = [Shelf(3, f"{m} shelf", 1, public=True)]
    router.get("/tasks").mock(return_value=html(layout("", shelves=shelves, magic=[Magic(1, f"{m} magic", 2)])))
    on_shelf = [ShelfBook(164, f"{m} title", authors=[f"{m} a"], series=(f"{m} series", "1"))]
    router.get("/shelf/3/stored/1").mock(return_value=html(shelf_page(shelves[0], on_shelf, shelves=shelves)))
    router.get("/ajax/emailstat").mock(
        return_value=httpx.Response(200, json=[task(USER, 164, f"{m} title", 1, kind=f"{m} kind", error=f"{m} error")])
    )
    router.post("/send/164/Epub/0").mock(return_value=httpx.Response(200, json=[{"type": "success", "message": f"{m} sent"}]))
    _, lib = make()
    results = {
        "search_books": run(lib.search_books({"query": "x"})),
        "recent_books": run(lib.recent_books({})),
        "get_book": run(lib.get_book({"book_id": 164})),
        "list_shelves": run(lib.list_shelves({})),
        "get_shelf": run(lib.get_shelf({"shelf_id": 3})),
        "get_send_status": run(lib.get_send_status({})),
        "create_shelf": run(lib.create_shelf({"name": f"{m} shelf", "public": True})),
        "send_to_ereader": run(lib.send_to_ereader({"book_id": 164})),
    }
    for name, out in results.items():
        assert m in json.dumps(out), name
        assert [path for path, text in outside_untrusted(out) if m in text] == [], name


def test_upstream_text_in_errors_is_only_ever_under_untrusted(router: respx.Router, make) -> None:
    m = MARK
    router.get("/book/164").mock(return_value=html(detail(Book(read=False))))
    router.post("/ajax/toggleread/164").mock(return_value=httpx.Response(400, text=f"{m} body"))
    router.get("/tasks").mock(
        side_effect=[html(layout("", shelves=[])), html(layout("", shelves=[], flashes=[("error", f"{m} flash")]))]
    )
    router.post("/shelf/create").mock(return_value=redirect("/"))
    errors = []
    _, lib = make()
    for call in (
        lambda: lib.set_read_status({"book_id": 164, "read": True}),
        lambda: lib.create_shelf({"name": "Club", "public": True}),
    ):
        with pytest.raises((UpstreamError, Forbidden)) as info:
            run(call())
        errors.append(info.value.to_dict())
    for doc in errors:
        assert m in json.dumps(doc)
        assert [path for path, text in outside_untrusted(doc) if m in text] == []
