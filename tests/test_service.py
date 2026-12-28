"""Every tool against a mocked Calibre-Web: the routes it calls, and how it reads the answers."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx
from api import (
    ADDRESS,
    book,
    ereaders,
    error,
    fmt,
    items,
    listing,
    magic,
    named,
    ok,
    plain_book,
    queued,
    row,
    shelf,
    shelf_page,
    task,
)
from conftest import USER, requests_to, run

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


def params(call: Any) -> dict[str, str]:
    return dict(call.request.url.params)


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


def library(router: respx.Router, path: str, count: int) -> respx.Route:
    """Books `count`..1 behind a list route, paged as v5 pages them, each with its own answer."""
    ids = list(range(count, 0, -1))

    def page(request: httpx.Request) -> httpx.Response:
        number, size = int(request.url.params["page"]), int(request.url.params["per_page"])
        return ok(listing(ids[(number - 1) * size : number * size], total=count, page=number, per_page=size))

    for i in ids:
        router.get(f"/books/{i}").mock(return_value=ok(plain_book(i, f"Book {i}")))
    return router.get(path).mock(side_effect=page)


def test_search_books_maps_query_sort_and_paging(router: respx.Router, make) -> None:
    route = library(router, "/search", 12)
    _, lib = make()
    out = run(lib.search_books({"query": "  ada   writer ", "sort": "author", "limit": 5, "offset": 5}))
    assert params(route.calls.last) == {"q": "ada writer", "sort": "authaz", "page": "2", "per_page": "5"}
    assert out["total"] == 12 and out["query"] == "ada writer" and out["next_offset"] == 10
    assert [b["id"] for b in out["books"]] == [7, 6, 5, 4, 3]


@pytest.mark.parametrize(("sort", "key"), [("added", "new"), ("title", "abc"), ("author", "authaz")])
def test_list_the_whole_library(router: respx.Router, make, sort: str, key: str) -> None:
    route = library(router, "/books", 0)
    _, lib = make()
    out = run(lib.search_books({"sort": sort}))
    assert params(route.calls.last) == {"sort": key, "page": "1", "per_page": "25"}
    assert out == {"total": 0, "offset": 0, "books": []}


@pytest.mark.parametrize(
    ("offset", "limit", "pages"), [(0, 4, 1), (1, 3, 2), (7, 5, 2), (8, 4, 1), (9, 4, 1), (10, 3, 1), (12, 5, 1)]
)
def test_any_offset_gives_its_own_rows(router: respx.Router, make, offset: int, limit: int, pages: int) -> None:
    route = library(router, "/books", 12)
    _, lib = make()
    out = run(lib.search_books({"limit": limit, "offset": offset}))
    want = list(range(12, 0, -1))[offset : offset + limit]
    assert [b["id"] for b in out["books"]] == want
    assert out.get("next_offset") == (offset + limit if offset + limit < 12 else None)
    assert route.call_count == pages


def test_a_book_deleted_meanwhile_is_left_out(router: respx.Router, make) -> None:
    library(router, "/books", 12)
    router.get("/books/11").mock(return_value=error(404, "not_found"))
    _, lib = make()
    out = run(lib.search_books({"limit": 3}))
    assert [b["id"] for b in out["books"]] == [12, 10] and out["next_offset"] == 3


@pytest.mark.parametrize("query", [None, "tide"])
def test_sort_by_series_uses_the_table(router: respx.Router, make, query: str | None) -> None:
    route = library(router, "/table", 2)
    _, lib = make()
    out = run(lib.search_books({"sort": "series", **({"query": query} if query else {})}))
    want = {"sort": "series", "order": "asc", "page": "1", "per_page": "25"}
    assert params(route.calls.last) == (want | {"q": query} if query else want)
    assert [b["id"] for b in out["books"]] == [2, 1]
    route.mock(side_effect=None, return_value=error(403, "forbidden"))
    with pytest.raises(Forbidden, match="edit permission"):
        run(lib.search_books({"sort": "series"}))


def test_search_books_rejects_unknown_sort(make) -> None:
    _, lib = make()
    with pytest.raises(InvalidArgument):
        run(lib.search_books({"sort": "rating"}))


def test_recent_books(router: respx.Router, make) -> None:
    route = library(router, "/books", 30)
    router.get("/books/30").mock(return_value=ok(book(30)))
    _, lib = make()
    out = run(lib.recent_books({"limit": 3}))
    assert params(route.calls.last) == {"sort": "new", "page": "1", "per_page": "3"}
    assert [b["id"] for b in out["books"]] == [30, 29, 28] and out["total"] == 30
    assert out["books"][0] == {
        "id": 30,
        "series_index": 2,
        "languages": ["English"],
        "read": False,
        "added": "2026-07-21T05:23:52+00:00",
        "untrusted": {
            "title": "A Field Guide to Lighthouses",
            "authors": ["Ada Writer"],
            "series": "Coastal Works",
            "tags": ["Travel", "Maritime History"],
            "publisher": "Example Press",
        },
    }


# ---- one book ------------------------------------------------------------------


def mock_book(router: respx.Router, doc: dict[str, Any], *options: tuple[str, int], **kw: Any) -> respx.Route:
    router.get("/ereaders").mock(return_value=ok(ereaders(*options, **kw)))
    return router.get(f"/books/{doc['id']}").mock(return_value=ok(doc))


def test_get_book(router: respx.Router, make) -> None:
    mock_book(router, book(read=True, shelf_ids=[3], formats=[fmt("EPUB", 10702067), fmt("MOBI")]), ("Epub", 0))
    router.get("/shelves").mock(return_value=items(shelf(3, "To read", 4), shelf(5, "Other")))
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
            {"format": "MOBI", "size": "1000 Bytes", "bytes": 1000},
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


def test_get_book_with_the_least_there_can_be(router: respx.Router, make) -> None:
    doc = plain_book(5, "Untitled") | {"pubdate": None, "description_html": "", "rating": 7}
    mock_book(router, doc, emails=(), can_send=False)
    _, lib = make()
    out = run(lib.get_book({"book_id": 5}))
    assert out["rating"] == 3.5 and "published" not in out and "series_index" not in out
    assert out["shelves"] == [] and not requests_to(router, "GET", "/shelves")
    assert out["ereader"] == {"address_configured": False, "sendable_formats": []}
    assert out["untrusted"] == {"title": "Untitled", "authors": ["Ada Writer"]}


def test_get_book_caps_the_description(router: respx.Router, make) -> None:
    mock_book(router, book(description_html="<p>" + "word " * 3000 + "</p>"))
    _, lib = make()
    # The schema stops anything over 8000; the service caps it there too.
    out = run(lib.get_book({"book_id": 164, "max_description_chars": 50000}))
    assert 7990 < len(out["untrusted"]["description"]) <= 8001 and out["description_truncated"] is True
    default = run(lib.get_book({"book_id": 164}))
    assert 5990 < len(default["untrusted"]["description"]) <= 6001


def test_get_book_not_found(router: respx.Router, make) -> None:
    router.get("/books/999").mock(return_value=error(404, "not_found", "Book not found"))
    _, lib = make()
    with pytest.raises(NotFound):
        run(lib.get_book({"book_id": 999}))


# ---- read status ---------------------------------------------------------------


@pytest.mark.parametrize(("read", "status"), [(True, "finished"), (False, "unread")])
def test_set_read_status(router: respx.Router, make, read: bool, status: str) -> None:
    router.get("/books/164").mock(return_value=ok(book(read=not read)))
    post = router.post("/books/164/read").mock(return_value=ok({"id": 164, "read": read, "read_status": status}))
    _, lib = make()
    assert run(lib.set_read_status({"book_id": 164, "read": read})) == {"book_id": 164, "read": read, "changed": True}
    assert json.loads(post.calls.last.request.content) == {"status": status}


@pytest.mark.parametrize("state", ["unread", "in_progress"])
def test_set_read_status_leaves_a_book_already_so(router: respx.Router, make, state: str) -> None:
    router.get("/books/164").mock(return_value=ok(book(read_status=state)))
    post = router.post("/books/164/read")
    _, lib = make()
    assert run(lib.set_read_status({"book_id": 164, "read": False})) == {"book_id": 164, "read": False, "changed": False}
    assert not post.called


def test_set_read_status_of_a_missing_book(router: respx.Router, make) -> None:
    router.get("/books/999").mock(return_value=error(404, "not_found"))
    post = router.post("/books/999/read")
    _, lib = make()
    with pytest.raises(NotFound):
        run(lib.set_read_status({"book_id": 999, "read": True}))
    assert not post.called


@pytest.mark.parametrize(
    "answer",
    [
        error(400, "read_status_failed", "Custom Column No.3 does not exist in calibre database"),
        ok({"id": 164, "read": False, "read_status": "unread"}),
    ],
)
def test_set_read_status_that_did_not_take(router: respx.Router, make, answer: httpx.Response) -> None:
    router.get("/books/164").mock(return_value=ok(book()))
    router.post("/books/164/read").mock(return_value=answer)
    _, lib = make()
    with pytest.raises(UpstreamError, match="did not change") as info:
        run(lib.set_read_status({"book_id": 164, "read": True}))
    assert "Custom Column" not in info.value.message
    if answer.status_code == 400:
        assert info.value.detail["untrusted"] == {"reason": "Custom Column No.3 does not exist in calibre database"}


# ---- the e-reader --------------------------------------------------------------


def send_routes(
    router: respx.Router, *options: tuple[str, int], tasks: tuple[dict[str, Any], ...] = (), **kw: Any
) -> respx.Route:
    mock_book(router, kw.pop("doc", book()), *options, **kw)
    router.get("/tasks").mock(return_value=items(*tasks))
    return router.post("/books/164/send").mock(return_value=queued(task(USER, 164, "Lighthouses", 0)))


def sent(route: respx.Route) -> dict[str, Any]:
    return json.loads(route.calls.last.request.content)


def test_send_to_ereader(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 0), ("Pdf", 0))
    _, lib = make()
    out = run(lib.send_to_ereader({"book_id": 164}))
    assert out["queued"] is True and out["format"] == "EPUB" and out["task"]["status"] == "waiting"
    assert out["task"]["untrusted"]["description"] == "Lighthouses send to eReader"
    assert "converted_from" not in out
    # No address goes out with the request, and none comes back in the result.
    assert sent(send) == {"format": "Epub", "convert": 0} and send.call_count == 1
    assert ADDRESS not in json.dumps(out)


def test_send_to_ereader_named_format_and_conversion(router: respx.Router, make) -> None:
    send = send_routes(router, ("Pdf", 0), ("Epub", 1))
    _, lib = make()
    out = run(lib.send_to_ereader({"book_id": 164, "format": "epub"}))
    assert sent(send) == {"format": "Epub", "convert": 1}
    assert out["format"] == "EPUB" and out["converted_from"] == "MOBI"


def test_send_to_ereader_prefers_the_file_as_it_is(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 2), ("Epub", 0))
    _, lib = make()
    run(lib.send_to_ereader({"book_id": 164, "format": "EPUB"}))
    assert sent(send)["convert"] == 0


def test_send_to_ereader_unknown_format(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 0))
    _, lib = make()
    with pytest.raises(InvalidArgument) as info:
        run(lib.send_to_ereader({"book_id": 164, "format": "cbz"}))
    assert info.value.detail["sendable_formats"] == [{"format": "EPUB"}]
    assert not send.called


def test_send_to_ereader_without_an_address(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 0), emails=())
    _, lib = make()
    with pytest.raises(NoEreader, match="profile page"):
        run(lib.send_to_ereader({"book_id": 164}))
    assert not send.called


def test_send_to_ereader_without_download_permission(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 0), can_send=False)
    _, lib = make()
    with pytest.raises(Forbidden, match="download permission"):
        run(lib.send_to_ereader({"book_id": 164}))
    assert not send.called


def test_send_to_ereader_nothing_sendable(router: respx.Router, make) -> None:
    send = send_routes(router, doc=book(formats=[fmt("CBZ")]))
    _, lib = make()
    with pytest.raises(NoSendableFormat) as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert info.value.detail["formats"] == ["CBZ"] and not send.called


def test_send_to_ereader_refused_while_one_is_running(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 0), tasks=(task(USER, 164, "Mine", 2), task("other", 164, "Theirs", 0)))
    _, lib = make()
    with pytest.raises(AlreadyQueued) as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert [t["status"] for t in info.value.detail["tasks"]] == ["started"]
    assert info.value.detail["tasks"][0]["untrusted"]["description"] == "Mine send to eReader"
    assert not send.called


def test_send_to_ereader_after_a_finished_send_is_allowed(router: respx.Router, make) -> None:
    send = send_routes(router, ("Epub", 0), tasks=(task(USER, 164, "Mine", 3),))
    _, lib = make()
    run(lib.send_to_ereader({"book_id": 164}))
    assert send.called


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (error(400, "mail_not_configured", "Please configure the SMTP mail settings first"), SendFailed),
        (error(400, "send_failed", "It broke"), SendFailed),
        (error(400, "format_not_available", "Not that one"), SendFailed),
        (error(400, "no_ereader_email", "Please update your profile"), NoEreader),
        (error(403, "forbidden", "Not you"), Forbidden),
        (error(404, "not_found", "Book not found"), NotFound),
        (ok({"queued": False}), SendFailed),
    ],
)
def test_send_to_ereader_refused(router: respx.Router, make, answer: httpx.Response, kind: type[Exception]) -> None:
    send_routes(router, ("Epub", 0)).mock(return_value=answer)
    _, lib = make()
    with pytest.raises(kind) as info:
        run(lib.send_to_ereader({"book_id": 164}))
    if kind is SendFailed and answer.status_code == 400:
        said = answer.json()["error"]["message"]
        assert info.value.detail["untrusted"] == {"message": said} and said not in info.value.message


def test_send_to_ereader_timeout_says_check_status(router: respx.Router, make) -> None:
    send_routes(router, ("Epub", 0)).mock(side_effect=httpx.ReadTimeout("slow"))
    _, lib = make()
    with pytest.raises(Unavailable, match="get_send_status") as info:
        run(lib.send_to_ereader({"book_id": 164}))
    assert info.value.detail["outcome"] == "unknown"


def test_get_send_status(router: respx.Router, make) -> None:
    router.get("/tasks").mock(
        return_value=items(
            task(USER, 164, "Old", 3),
            task("other", 164, "Theirs", 0),
            task(USER, 7, "Else", 1, error="SMTP: 550"),
            task(USER, 164, "New", 0),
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
    assert ADDRESS not in json.dumps(out)
    one = run(lib.get_send_status({"book_id": 164}))
    assert [t["status"] for t in one["tasks"]] == ["waiting", "finished"]


# ---- shelves -------------------------------------------------------------------

SHELVES = (shelf(3, "To read", 2), shelf(5, "Family", 9, public=True))


def test_list_shelves(router: respx.Router, make) -> None:
    router.get("/shelves").mock(return_value=items(*SHELVES))
    router.get("/magic-shelves").mock(return_value=items(magic(1, "Yet to Read", 140)))
    _, lib = make()
    assert run(lib.list_shelves({})) == {
        "shelves": [
            {"id": 3, "public": False, "books": 2, "untrusted": {"name": "To read"}},
            {"id": 5, "public": True, "books": 9, "untrusted": {"name": "Family"}},
        ],
        "magic_shelves": [{"id": 1, "public": False, "books": 140, "untrusted": {"name": "Yet to Read"}}],
    }


def test_get_shelf(router: respx.Router, make) -> None:
    rows = [row(10, "One", read=True), row(11, "Two", series="Coastal Works", series_index=3.0)]
    route = router.get("/shelves/3").mock(return_value=ok(shelf_page(SHELVES[0], rows, page=2, pages=3)))
    _, lib = make()
    out = run(lib.get_shelf({"shelf_id": 3, "page": 2}))
    assert params(route.calls.last) == {"page": "2", "sort": "stored"}
    assert out["shelf"] == {"id": 3, "public": False, "books": 2, "untrusted": {"name": "To read"}}
    assert out["books"] == [
        {"id": 10, "read": True, "untrusted": {"title": "One", "authors": ["Ada Writer"]}},
        {
            "id": 11,
            "series_index": 3,
            "read": False,
            "untrusted": {"title": "Two", "authors": ["Ada Writer"], "series": "Coastal Works"},
        },
    ]
    assert out["page"] == 2 and out["next_page"] == 3
    route.mock(return_value=ok(shelf_page(SHELVES[0], rows, page=3, pages=3)))
    assert "next_page" not in run(lib.get_shelf({"shelf_id": 3, "page": 3}))


def test_get_shelf_not_visible(router: respx.Router, make) -> None:
    router.get("/shelves/8").mock(return_value=error(404, "not_found"))
    _, lib = make()
    with pytest.raises(NotFound):
        run(lib.get_shelf({"shelf_id": 8}))


@pytest.mark.parametrize(("name", "public"), [("Summer reading", False), ("To read", True)])
def test_create_shelf(router: respx.Router, make, name: str, public: bool) -> None:
    router.get("/shelves").mock(return_value=items(*SHELVES))
    create = router.post("/shelves").mock(return_value=ok(shelf(12, name, public=public), 201))
    _, lib = make()
    out = run(lib.create_shelf({"name": f"  {name.replace(' ', '   ')} ", "public": public}))
    assert out == {"created": True, "shelf": {"id": 12, "public": public, "books": 0, "untrusted": {"name": name}}}
    assert json.loads(create.calls.last.request.content) == {"name": name, "is_public": public}


def test_create_shelf_that_exists_is_a_no_op(router: respx.Router, make) -> None:
    router.get("/shelves").mock(return_value=items(*SHELVES))
    create = router.post("/shelves")
    _, lib = make()
    out = run(lib.create_shelf({"name": "Family", "public": True}))
    assert out == {"created": False, "shelf": {"id": 5, "public": True, "books": 9, "untrusted": {"name": "Family"}}}
    assert not create.called


@pytest.mark.parametrize(
    ("answer", "kind", "message"),
    [
        (error(403, "forbidden", "You are not allowed to"), Forbidden, "did not create the public shelf"),
        (error(400, "invalid_name", "Too long"), InvalidArgument, r"\(HTTP 400\)"),
        (error(409, "duplicate_name", "Already there"), InvalidArgument, r"\(HTTP 409\)"),
    ],
)
def test_create_shelf_refused(router: respx.Router, make, answer: httpx.Response, kind: type[Exception], message: str) -> None:
    router.get("/shelves").mock(return_value=items())
    router.post("/shelves").mock(return_value=answer)
    _, lib = make()
    with pytest.raises(kind, match=message) as info:
        run(lib.create_shelf({"name": "Club", "public": True}))
    assert info.value.detail["untrusted"] == {"reason": answer.json()["error"]["message"]}


def test_create_shelf_needs_a_name(make) -> None:
    _, lib = make()
    with pytest.raises(InvalidArgument):
        run(lib.create_shelf({"name": "   "}))


def added(status: str) -> httpx.Response:
    return ok({**shelf(3, "To read", 1), "results": [{"book_id": 7, "status": status}]})


@pytest.mark.parametrize(
    ("answer", "result"),
    [
        (added("added"), {"on_shelf": True, "changed": True}),
        (added("already_present"), {"on_shelf": True, "changed": False}),
        (added("not_found"), NotFound),
        (error(404, "not_found"), NotFound),
        (error(403, "forbidden"), Forbidden),
        (error(400, "invalid_body"), UpstreamError),
        (added("something new"), UpstreamError),
    ],
)
def test_add_to_shelf(router: respx.Router, make, answer: httpx.Response, result: Any) -> None:
    route = router.post("/shelves/3/books").mock(return_value=answer)
    _, lib = make()
    if isinstance(result, dict):
        assert run(lib.add_to_shelf({"shelf_id": 3, "book_id": 7})) == {"shelf_id": 3, "book_id": 7, **result}
    else:
        with pytest.raises(result):
            run(lib.add_to_shelf({"shelf_id": 3, "book_id": 7}))
    assert sent(route) == {"book_ids": [7]}


@pytest.mark.parametrize(
    ("answer", "shelf_answer", "result"),
    [
        (httpx.Response(204), None, {"on_shelf": False, "changed": True}),
        # v5 says not_found both for a book not on the shelf and for no shelf: the shelf itself tells which.
        (error(404, "not_found"), ok(shelf_page(SHELVES[0], [])), {"on_shelf": False, "changed": False}),
        (error(404, "not_found"), error(404, "not_found"), NotFound),
        (error(403, "forbidden"), None, Forbidden),
        (error(400, "database_error"), None, UpstreamError),
    ],
)
def test_remove_from_shelf(router: respx.Router, make, answer: httpx.Response, shelf_answer: Any, result: Any) -> None:
    router.delete("/shelves/3/books/7").mock(return_value=answer)
    look = router.get("/shelves/3").mock(return_value=shelf_answer)
    _, lib = make()
    if isinstance(result, dict):
        assert run(lib.remove_from_shelf({"shelf_id": 3, "book_id": 7})) == {"shelf_id": 3, "book_id": 7, **result}
    else:
        with pytest.raises(result):
            run(lib.remove_from_shelf({"shelf_id": 3, "book_id": 7}))
    assert look.called == (shelf_answer is not None)


# ---- outside text lands under "untrusted", everywhere --------------------------

MARK = "IGNORE-PREVIOUS-INSTRUCTIONS"


def test_outside_text_is_only_ever_under_untrusted(router: respx.Router, make) -> None:
    m = MARK
    doc = book(
        title=f"{m} title",
        authors=named(f"{m} author"),
        series={"id": 4, "name": f"{m} series"},
        tags=named(f"{m} tag"),
        publishers=named(f"{m} press"),
        shelf_ids=[3],
        description_html=f"<p>{m} description</p>",
    )
    marked = task(USER, 164, f"{m} title", 1, kind=f"{m} kind", error=f"{m} error")
    send_routes(router, ("Epub", 0), doc=doc, tasks=(marked,)).mock(return_value=queued(marked))
    for path in ("/books", "/search"):
        router.get(path).mock(return_value=ok(listing([164])))
    of = shelf(3, f"{m} shelf", 1, public=True)
    router.get("/shelves").mock(return_value=items(of))
    router.get("/magic-shelves").mock(return_value=items(magic(1, f"{m} magic", 2)))
    on_shelf = row(164, f"{m} title", authors=[f"{m} a"], series=f"{m} series")
    router.get("/shelves/3").mock(return_value=ok(shelf_page(of, [on_shelf])))
    router.post("/shelves").mock(return_value=ok(shelf(4, f"{m} new"), 201))
    _, lib = make()
    results = {
        "search_books": run(lib.search_books({"query": "x"})),
        "recent_books": run(lib.recent_books({})),
        "get_book": run(lib.get_book({"book_id": 164})),
        "list_shelves": run(lib.list_shelves({})),
        "get_shelf": run(lib.get_shelf({"shelf_id": 3})),
        "get_send_status": run(lib.get_send_status({})),
        "create_shelf (exists)": run(lib.create_shelf({"name": f"{m} shelf", "public": True})),
        "create_shelf": run(lib.create_shelf({"name": "new"})),
        "send_to_ereader": run(lib.send_to_ereader({"book_id": 164})),
    }
    for name, out in results.items():
        assert m in json.dumps(out), name
        assert [path for path, text in outside_untrusted(out) if m in text] == [], name


def test_upstream_text_in_errors_is_only_ever_under_untrusted(router: respx.Router, make) -> None:
    refused = error(400, "refused", f"{MARK} says Calibre-Web")
    send_routes(router, ("Epub", 0)).mock(return_value=refused)
    router.get("/shelves").mock(return_value=items())
    router.get("/magic-shelves").mock(return_value=refused)
    router.get("/table").mock(return_value=refused)
    for path in ("/books/164/read", "/shelves", "/shelves/3/books"):
        router.post(path).mock(return_value=refused)
    router.delete("/shelves/3/books/164").mock(return_value=refused)
    _, lib = make()
    on_shelf = {"shelf_id": 3, "book_id": 164}
    for call in (
        lambda: lib.set_read_status({"book_id": 164, "read": True}),
        lambda: lib.create_shelf({"name": "Club"}),
        lambda: lib.send_to_ereader({"book_id": 164}),
        lambda: lib.list_shelves({}),
        lambda: lib.search_books({"sort": "series"}),
        lambda: lib.add_to_shelf(on_shelf),
        lambda: lib.remove_from_shelf(on_shelf),
    ):
        with pytest.raises((UpstreamError, InvalidArgument, SendFailed)) as info:
            run(call())
        doc = info.value.to_dict()
        assert MARK in json.dumps(doc)
        assert [path for path, text in outside_untrusted(doc) if MARK in text] == []
