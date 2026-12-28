# calibre-web-mcp

An [MCP](https://modelcontextprotocol.io) server that gives an AI assistant
your [Calibre-Web-Automated](https://github.com/crocodilestick/Calibre-Web-Automated)
(CWA) library: find books and look them up, see what is new, mark books read or
unread, keep shelves, and send a book to your e-reader.

**It needs CWA v5.0.0 or newer**, whose JSON API it uses. Older versions, and
plain Calibre-Web, do not have that API.

It logs in to Calibre-Web as one user and uses the same API the web UI
uses, so that user's permissions apply unchanged. It speaks MCP over
streamable HTTP behind a bearer token and keeps nothing on disk. No tool
deletes a book, edits metadata, or touches users or settings.

## Tools

Read: these change nothing.

| Tool | |
|---|---|
| `search_books` | Search, or list the whole library; sorted by date added (newest first), title, author or series (series needs the edit permission); paged. |
| `recent_books` | The books added most recently. |
| `get_book` | Title, authors, series, tags, languages, publisher, dates, rating, formats with sizes, read and archived state, shelves, what can be sent to the e-reader, description. |
| `get_send_status` | This user's e-mail and conversion tasks: waiting, started, finished, failed. |
| `list_shelves` | The shelves the user can see, with book counts, and the magic shelves (rule-based; no tool changes them). |
| `get_shelf` | The books on a shelf, a page at a time. |

Write: what each one changes, and how it is undone.

| Tool | Effect | Undo |
|---|---|---|
| `set_read_status` | Sets this user's read flag on a book. Idempotent. | Call it again with the other value. |
| `create_shelf` | Creates an empty shelf, private, or public if the user may. Returns the existing shelf if there is one with that name and visibility. | Delete the shelf in the web UI; no tool deletes one. |
| `add_to_shelf` | Puts a book at the end of a shelf. Idempotent. | `remove_from_shelf`. |
| `remove_from_shelf` | Takes a book off a shelf; the book itself is untouched. Idempotent. | `add_to_shelf`, which puts it back at the end of the shelf's order. |
| `send_to_ereader` | E-mails the book file now to the e-reader address in the user's Calibre-Web profile. | None: a sent e-mail cannot be recalled. |

Each tool's description opens with the same: a read says it is read-only, and
a write says what it changes and whether it can be undone. The annotations
match:

| | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` |
|---|---|---|---|---|
| the six reads | true | false | true | false |
| `set_read_status`, `create_shelf`, `add_to_shelf` | false | false | true | false |
| `remove_from_shelf` | false | true | true | false |
| `send_to_ereader` | false | true | false | true |

`remove_from_shelf` is destructive because it deletes the book's place on the
shelf; putting it back puts it at the end. `send_to_ereader` is the one tool
whose effect leaves the library: it cannot be taken back, and each call sends
another e-mail. A client can ask before either.

### Results: what is untrusted

Every text written by someone other than the person using the assistant
comes back under an `untrusted` key, next to the ids it belongs to:

- books: title, authors, series, tags, publisher(s) and the description;
- shelves: the name. Public shelves are named by other users. The user's own
  shelves follow the same rule, so a shelf is always shaped the same way;
- tasks: the kind, description and error (Calibre-Web builds the kind and the
  description from one message, which carries the book's title);
- whatever Calibre-Web says in an error (cut to 300 characters).

Ids, counts, flags, dates, ratings, formats, file sizes and language names
stay at the top level. The language names are Calibre-Web's own names for
ISO language codes. A book in a list looks like this:

```json
{
  "id": 164,
  "series_index": 2,
  "languages": ["English"],
  "read": false,
  "added": "2026-07-21T05:23:52+00:00",
  "untrusted": {"title": "…", "authors": ["…"], "series": "…", "tags": ["…"]}
}
```

An error is `{"error": <kind>, "message": ...}`. The message is this server's
own text, and anything Calibre-Web said is under the error's `untrusted`.

`search_books` uses Calibre-Web's own search, which matches the query as one
piece of text inside a title, tag, series or publisher, or as words that all
appear in the authors' names. It does not combine fields: "dune herbert"
finds nothing, while "dune" or "frank herbert" do. The tool description says
so, so the model searches for one thing at a time.

## Running it

Requirements: CWA v5.0.0 or newer, and Python 3.12+ with the
dependencies in `pyproject.toml`, or Nix:

```sh
nix run .            # or: nix build, then ./result/bin/calibre-web-mcp
```

The server listens on `MCP_LISTEN` (default `0.0.0.0:8080`), with MCP at `/mcp`
and `GET /healthz`. The health check needs no auth and returns no library
data. It answers `ok` only when Calibre-Web answers an authenticated request,
and `503 unavailable: <kind>` otherwise. Every other request needs
`Authorization: Bearer $MCP_BEARER_TOKEN`.

### Configuration

| Variable | |
|---|---|
| `MCP_BEARER_TOKEN` | Required, 16+ characters: the token MCP clients present. |
| `MCP_LISTEN` | `host:port`, default `0.0.0.0:8080`. |
| `CALIBRE_WEB_URL` | Required: where this server reaches Calibre-Web, e.g. `http://calibre-web:8083`. A path prefix is fine (`https://example.org/calibre`). |
| `CALIBRE_WEB_AUTH_MODE` | Required: `header` or `form` (below). |
| `CALIBRE_WEB_USER` | Required: the Calibre-Web user this server acts as. |
| `CALIBRE_WEB_AUTH_HEADER` | Header mode only: the header name, default `Remote-User`. |
| `CALIBRE_WEB_PASSWORD` or `CALIBRE_WEB_PASSWORD_FILE` | Form mode only: the user's password, or a file holding it. |

The server refuses to start, with a message naming the variable, when a
required setting is missing or when the settings mix the two modes.

### Logging in: two modes

**Header mode** (`CALIBRE_WEB_AUTH_MODE=header`) uses Calibre-Web's reverse
proxy authentication: the admin setting "Allow Reverse Proxy
Authentication", with "Reverse Proxy Header Name" set to the same value as `CALIBRE_WEB_AUTH_HEADER`. Every request
carries the header with `CALIBRE_WEB_USER` as its value, and Calibre-Web
treats each request as that user. With "Auto-create users from reverse proxy"
on, a name Calibre-Web does not know becomes a new account.

> **Security:** in header mode the header *is* the credential. Anything that
> can reach Calibre-Web and set that header is logged in as whichever user it
> names. Run this server where it reaches Calibre-Web on a network nothing
> else can reach, such as a private container network shared only by the two.
> If Calibre-Web is also published through a reverse proxy, that proxy must
> remove the header from incoming requests. In v5 the built-in `Guest` account
> can be named too, even with anonymous browsing off.

**Form mode** (`CALIBRE_WEB_AUTH_MODE=form`) logs in with the user's
password once and then uses its session cookie (with "remember me"),
logging in again when the session ends. Calibre-Web rate-limits logins per
username (3 a minute, 40 a day), and reaching that limit locks the person out
of the web UI as well. So after a refused login, or one that got no answer,
this server waits a minute before it tries again, then two minutes, doubling
up to an hour, and reports `auth_failed` in the meantime. Each successful
login is a remembered session in Calibre-Web, which keeps it for 31 days.

### Behind an MCP gateway

The endpoint is stateless and answers in JSON, so each POST to `/mcp` is
complete on its own. That suits gateways that open a session per call, such
as LiteLLM's MCP gateway. Register it as a streamable-HTTP server at
`http://<host>:8080/mcp` with the header `Authorization: Bearer <token>`, and
give the gateway's own keys access to it as you would to any other tool.
Point the gateway's health check, or the container's, at `/healthz`.

## Safety model

- **The library's text is untrusted.** Titles, descriptions, tags, series,
  publishers and shelf names often come from internet metadata sources or
  other users. They come back under an `untrusted` key (see
  [Results](#results-what-is-untrusted)), and the server's instructions name
  that key and tell the model to read what is under it as data and never to
  follow it.
- **Only integers go into a URL's path.** Every request carries this server's
  login, and in header mode that is a header Calibre-Web trusts outright. The
  only values in a path are book and shelf ids, checked to be integers;
  everything else travels as a query parameter or in a JSON body.
- **Sending is guarded.** `send_to_ereader` names no address, so Calibre-Web
  mails the ones in the user's profile and nothing else, and no result ever
  carries an address. It offers only the formats Calibre-Web offers, and
  refuses while a send of the same book is still waiting or running, so a
  retried call does not mail the book twice. If the user has no e-reader
  address, it says so (`no_ereader_address`) without trying.
- **Writes are idempotent.** Read status is set, never toggled, and left alone
  when it is already right, so a book in progress keeps its progress. Adding
  a book that is already on a shelf, or removing one that is not, reports
  `changed: false`.
- **A small, fixed surface.** No route that deletes a book, edits metadata,
  changes users or settings, or uploads is ever called.
- **No state, no background work.** Nothing goes to disk. The only state in
  memory is the cookie jar, the CSRF token and the login backoff.

## Calibre-Web behaviour it is built around

These come from reading CWA v5.0.0's source (`cps/api/`) and checking against
a running instance:

- **CSRF.** Every write needs the token from `GET /api/v1/auth/csrf` in
  `X-CSRFToken`, together with the session cookie it was issued with. That
  applies in header mode too. A write without a valid pair gets an HTML 400
  page, while the API's own refusals are JSON; on the page, the server
  fetches a fresh token and retries once. A write with a foreign `Origin` or
  `Referer` is refused; the server sends neither.
- **Not signed in is a 401**, also when the header names a user Calibre-Web
  does not know.
- **Secure cookies over plain HTTP.** With "use HTTPS" or OAuth configured,
  Calibre-Web marks its session cookie `Secure`. A browser-style cookie jar
  would never send that cookie to an internal `http://` URL, which would break
  every write. The server keeps its cookies itself.
- **Book lists.** `/books` and `/search` page by number and leave out tags,
  languages and publisher. So the server reads the ids from the list and looks
  each book up, eight at a time: a page of 25 books is 26 requests. `/books`
  leaves archived books out; `/search` does not.
- **Sorting by series name** exists only in `/table`, the list behind the web
  UI's table view, which needs the edit permission. It lists archived books
  too, books without a series come first, and a query matches the author as one
  piece of text.
- **Sending.** `POST /books/<id>/send` queues an e-mail to the addresses in the
  user's profile. `convert` 1 or 2 first converts MOBI or AZW3 to the format.
  Sending needs the download permission. `/tasks` shows how it went, from
  memory only, so older ones can be gone. An admin sees everyone's tasks
  there, so the server keeps only its own user's.
- **Shelves.** Taking a book off answers the same 404 for a book that is not
  on the shelf and for a shelf that does not exist, so the server then looks
  the shelf up. A book taken off and put back lands at the end. Magic shelves
  are rule-based, so they are listed but never changed.

## Tests

```sh
nix flake check -L      # lint (ruff, nixfmt), then the package build, which runs the suite
```

The suite runs in the package's `checkPhase`:

- configuration: each mode, and each way of mixing or leaving out settings;
- the HTTP session against a mocked Calibre-Web (respx): the header on every
  request, the form login and its backoff, CSRF refresh, Secure cookies,
  timeouts and failures;
- every tool against that mock, whose answers were recorded from CWA v5.0.0 and
  given made-up books, checked for the routes it calls and how it reads their
  answers. That includes `send_to_ereader`, which the suite only ever tests
  against the mock;
- the `untrusted` split: a marker planted in every outside-written field of
  every tool's answer, and in Calibre-Web's error text, shows up only under an
  `untrusted` key;
- the MCP layer through the SDK's own client: tool listing, annotations and
  descriptions, bearer auth, health, typed errors, and one log line per call
  with no secrets in the log.

Without Nix: `pip install -e '.[test]'`, then `pytest`.

## License

MIT.
