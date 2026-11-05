"""Every tool against a mocked Calibre-Web: the routes it calls, and how it reads the answers."""

from __future__ import annotations

import base64
import json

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

ROWS = [list_row(i, f"Book {i}") for i in range(30, 0, -1)]


def params(route: respx.Route) -> dict[str, str]:
    return dict(route.calls.last.request.url.params)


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
        "title": "A Field Guide to Lighthouses",
        "authors": ["Ada Writer"],
        "series": {"name": "Coastal Works", "index": 2},
        "tags": ["Travel", "Maritime History"],
        "languages": ["English"],
        "publishers": ["Example Press"],
        "published": "2026-06-09",
        "added": "2026-07-21T05:23:52+00:00",
        "rating": 4,
        "formats": [
            {"format": "EPUB", "size": "10.2 MiB", "bytes": 10702067},
            {"format": "MOBI", "size": "3 MiB", "bytes": 1000},
        ],
        "read": True,
        "archived": False,
        "shelves": [{"id": 3, "name": "To read"}],
        "ereader": {"address_configured": True, "sendable_formats": [{"format": "EPUB"}]},
        "description": "Every light on the coast, mapped.",
    }


def test_get_book_keeps_tag_restrictions_of_the_page(router: respx.Router, make) -> None:
    # /ajax/book/<uuid> ignores the user's denied tags; the page applies them.
    mock_book(router, Book(tags=["Travel"]))
    _, lib = make()
    out = run(lib.get_book({"book_id": 164}))
    assert out["tags"] == ["Travel"]


def test_get_book_survives_unparseable_metadata(router: respx.Router, make) -> None:
    book = Book()
    router.get("/book/164").mock(return_value=html(detail(book)))
    router.get(f"/ajax/book/{book.uuid}").mock(return_value=httpx.Response(200, text=book_json(book, raw_size="None")))
    _, lib = make()
    out = run(lib.get_book({"book_id": 164, "max_description_chars": 10}))
    assert out["formats"] == [{"format": "EPUB", "size": "10.2 MiB"}]
    assert "added" not in out and out["series"] == {"name": "Coastal Works", "index": None}
    assert out["description"] == "Every ligh…" and out["description_truncated"] is True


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
    with pytest.raises(UpstreamError, match="did not change"):
        run(lib.set_read_status({"book_id": 164, "read": True}))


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
    assert "converted_from" not in out
    req = send.calls.last.request
    assert req.headers["X-CSRFToken"] and b"csrf_token=" in req.content
    assert not selected.called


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
    with pytest.raises(SendFailed, match="SMTP"):
        run(lib.send_to_ereader({"book_id": 164}))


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
    assert [t["description"] for t in out["tasks"]] == ["New send to eReader", "Else send to eReader", "Old send to eReader"]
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
            {"id": 3, "name": "To read", "public": False, "books": 2},
            {"id": 5, "name": "Family", "public": True, "books": 9},
        ],
        "magic_shelves": [{"id": 1, "name": "Yet to Read", "public": False, "books": 140}],
    }


def test_get_shelf(router: respx.Router, make) -> None:
    page = shelf_page(SHELVES[0], [ShelfBook(10, "One", read=True), ShelfBook(11, "Two")], page=2, has_next=True, shelves=SHELVES)
    route = router.get("/shelf/3/stored/2").mock(return_value=html(page))
    _, lib = make()
    out = run(lib.get_shelf({"shelf_id": 3, "page": 2}))
    assert route.called
    assert out["shelf"] == {"id": 3, "name": "To read", "public": False, "books": 2}
    assert [b["id"] for b in out["books"]] == [10, 11] and out["books"][0]["read"] is True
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
    assert out == {"created": True, "shelf": {"id": 12, "name": "Summer reading", "public": False, "books": 0}}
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
    assert out == {"created": False, "shelf": {"id": 5, "name": "Family", "public": True, "books": 9}}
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
    with pytest.raises(Forbidden, match="not allowed to create a public shelf"):
        run(lib.create_shelf({"name": "Club", "public": True}))


def test_create_shelf_refused_on_the_form(router: respx.Router, make) -> None:
    router.get("/tasks").mock(return_value=html(layout("", shelves=[])))
    router.post("/shelf/create").mock(
        return_value=html(layout("<form></form>", flashes=[("error", "A private shelf with the name 'X' already exists.")]))
    )
    _, lib = make()
    with pytest.raises(InvalidArgument, match="already exists"):
        run(lib.create_shelf({"name": "X"}))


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
