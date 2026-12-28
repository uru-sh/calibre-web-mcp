# Changelog

## 0.4.0 — 2026-12-28

Needs Calibre-Web-Automated v5.0.0 or newer. v5 replaced the pages this server
read with a JSON API, and the server now uses that alone: an older version, or
plain Calibre-Web, no longer works. The tools keep their names and arguments.
What a caller can notice:

- Without a query, `search_books` and `recent_books` leave archived books out,
  as v5's own library page does. A search still finds them.
- `sort: "series"` needs Calibre-Web's edit permission, and says `forbidden`
  without it.
- `get_shelf` lists a shelf in its own order, no longer in the order last
  chosen in the web UI, and author names are never shortened.
- `send_to_ereader`'s result has no `untrusted.message`: v5 sends no text with a
  success. A refused read status has its text under `untrusted.reason`, where
  it was `untrusted.response`.
- A shelf's name can have 100 characters, v5's limit (was 200).
- Marking a book unread leaves one in progress alone.

Inside: no HTML is parsed any more, and `beautifulsoup4` is gone.

## 0.3.0 — 2026-12-05

No tool changes its name, arguments or result.

- Built on the MCP Python SDK 2 (was 1.26) and NixOS 26.11.
- The SDK no longer checks a call's arguments against the tool's input schema,
  so the server does, with `jsonschema`, before the tool runs. Arguments that
  do not fit come back as an error result reading `Input validation error:
  <message>`, as before, and nothing is sent to Calibre-Web.

## 0.2.0 — 2026-11-05

Results change shape: a caller reading titles, authors or shelf names at the
top level must read them under `untrusted` now.

- Text written by anyone other than the person using the assistant comes back
  under an `untrusted` key next to the ids it belongs to: book titles,
  authors, series, tags, publishers and descriptions; shelf names; task
  kinds, descriptions and errors; the send route's answer; and, in errors,
  Calibre-Web's flash messages and response bodies. Ids, counts, flags,
  dates, ratings, formats, sizes and language names stay at the top level.
  The server's instructions say exactly that.
- `get_book` returns `series_index` at the top level and the series name under
  `untrusted`, as the list tools do, instead of `series: {name, index}`.
- A send result's Calibre-Web message is `untrusted.message`, no longer
  `message`. A refused send, login or shelf keeps a message of this server's
  own and puts Calibre-Web's reason under `untrusted`.
- Values from Calibre-Web's pages are checked before they go into a URL: a
  book's uuid must be a UUID before `/ajax/book/<uuid>` is requested, and a
  send format must be letters and digits, with a convert value of 0, 1 or 2.
  Each goes in as one path segment with `/` escaped too. Send choices that
  fail the check are not offered.
- `send_to_ereader`'s `format` argument must be letters and digits.
- `max_description_chars` is capped at 8000 (was 50000); the default stays 6000.
- Every tool description opens with what the tool does: the reads say they
  are read-only, and each write says what it changes and how, or whether, it
  can be undone. `send_to_ereader` says it e-mails the file now and that the
  e-mail cannot be recalled.
- `remove_from_shelf` is annotated destructive: it deletes the book's entry on
  the shelf, and putting it back puts it at the end of the shelf's order.

## 0.1.0 — 2026-11-04

- First release: an MCP server for Calibre-Web, built for
  Calibre-Web-Automated v4.0.8, over streamable HTTP behind a bearer token.
- Read tools: `search_books`, `recent_books`, `get_book`, `get_send_status`,
  `list_shelves`, `get_shelf`.
- Write tools: `set_read_status`, `create_shelf`, `add_to_shelf`,
  `remove_from_shelf`, `send_to_ereader`.
- Logs in by Calibre-Web's reverse-proxy header or its login form, with a
  login backoff that keeps clear of its rate limit.
