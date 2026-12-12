# Contract: `google-search` MCP server (stdio)

This document is the single source of truth for both the implementation and the tests.
Do not change it; if the implementation and this file disagree, this file wins.

## 1. Runtime & dependencies

- Python >= 3.11 (dev box runs 3.14).
- Third-party runtime deps: **playwright only** (already installed, 1.66.0).
- **No MCP SDK.** The server implements MCP itself over stdio: newline-delimited
  JSON-RPC 2.0, one JSON object per line, no embedded newlines.
- Tests use `pytest` (installed) and must be **offline by default** (no network,
  no CDP). `pytest` must pass with no Chromium available.
- Optional network test: marked `@pytest.mark.live`, skipped unless
  `GOOGLE_SEARCH_LIVE=1` is set in the environment.

## 2. File layout

```
mcp_google_search/
  __init__.py        # package exports, __version__
  errors.py          # error taxonomy
  validation.py      # argument validation / limits
  parsing.py         # pure HTML -> results parser (no playwright import)
  search.py          # playwright/CDP driver
  protocol.py        # JSON-RPC framing + MCP method handling
  server.py          # stdio main loop, logging setup, wiring
  __main__.py        # `python -m mcp_google_search`
tests/
  conftest.py
  fixtures/*.html
  test_protocol.py test_validation.py test_parsing.py test_search.py test_server.py test_hygiene.py
README.md
pyproject.toml
CONTRACT.md
```

## 3. MCP protocol surface

Protocol version string reported in `initialize` result: `"2024-11-05"`.
If the client sends a supported `protocolVersion`, echo it back; otherwise return the
server default. `serverInfo`: `{"name": "google-search", "version": <__version__>}`.
`capabilities`: `{"tools": {}}` only.

Supported requests:

| method | behaviour |
| --- | --- |
| `initialize` | returns `{protocolVersion, capabilities, serverInfo}` |
| `tools/list` | returns exactly one tool, `search`, with the schema in §4 |
| `tools/call` | dispatches to `search` |
| `ping` | returns `{}` |
| unknown request method | JSON-RPC error `-32601` Method not found |

Supported notifications (no response): `notifications/initialized`, `initialized`,
`notifications/cancelled`, and anything else of the form `notifications/*`.
A notification is a request message with **no `id`** member; the server must never
write anything to stdout for it.

JSON-RPC error codes: parse error `-32603` is allowed for a non-JSON line,
invalid request `-32600`, unknown method `-32601`, invalid params `-32602`,
internal `-32603`.

Malformed input rules:
- A line that is not valid JSON → error response `-32603` with id `null` (unless the
  line is blank → ignore).
- A request whose `id` is present but params has the wrong type → `-32602`.

## 4. Tool schema (`tools/list`)

```json
{
  "name": "search",
  "title": "Google Search",
  "description": "Search Google with the logged-in browser session and return organic results.",
  "inputSchema": {
    "type": "object",
    "properties": {
      "query": {"type": "string", "description": "Search query. Must be non-empty."},
      "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10,
                "description": "Maximum number of organic results (1-20)."}
    },
    "required": ["query"],
    "additionalProperties": false
  },
  "annotations": {"readOnlyHint": true, "openWorldHint": true}
}
```

An `outputSchema` describing `{"results": [...]}` plus `structuredContent` in the
`tools/call` result is allowed and encouraged; tests must not require it.

## 5. Input validation (`tools/call` for `search`)

Validation happens **before** any browser work. Rules:

- `arguments` missing or not an object → `-32602`.
- `query` missing, not a string → `-32602`.
- `query` empty or whitespace-only → `-32602`, message must mention "query".
- `query` longer than 1000 characters after stripping → `-32602`.
- `limit` missing → default `10`.
- `limit` not an `int` (bool is **not** a valid int here), or `isinstance(limit, float)`
  with a non-integral value → `-32602`.
- `limit` < 1 or > 20 → `-32602`, message must mention "limit" and "1" and "20".
- Unknown extra argument keys → `-32602` (matches `additionalProperties: false`).
- Unknown tool name → JSON-RPC error `-32602` whose message mentions the tool name.

Validation errors are **JSON-RPC protocol errors** (`error` member), not `isError`
results. The message must be human-readable and must not echo sensitive data beyond
the offending field name/value it is describing (values like the limit are fine).

## 6. Successful result shape

`tools/call` result on success:

```json
{"content": [{"type": "text", "text": "<JSON array>"}], "isError": false}
```

`<JSON array>` is a JSON array of objects, each with exactly:

```json
{"title": "string", "url": "string", "snippet": "string"}
```

- `title`, `url`, `snippet` are always strings (never null).
- `snippet` is `""` when Google renders no snippet for that result.
- Titles/snippets are HTML-unescaped and tag-stripped, whitespace-collapsed.
- The array length is `<= limit`, preserving Google's order.
- Ads, "People also ask", videos, images and news-carousels must not be reported as
  organic results.
- `[]` is returned **only** when Google explicitly reports no results.

## 7. Operational errors

Operational failures are returned as a normal `tools/call` result with `"isError": true`
and one text content item containing a clear, actionable message. They are NOT
JSON-RPC protocol errors. Each case must produce a message that a human can act on:

| condition | required message content |
| --- | --- |
| CDP endpoint unreachable / connect failed | mention "CDP" and the endpoint URL; say to check `http://127.0.0.1:9222` |
| Google CAPTCHA / "unusual traffic" / `/sorry/` | mention "CAPTCHA" and that it is not bypassed; mention re-authenticating manually |
| Consent / cookie page (consent.google.com, "Before you continue", "Accept all") | mention "consent" and that it must be resolved manually in the browser |
| Page markup unrecognized (search page rendered but no parseable results and no "no results" marker) | mention "markup" and that the parser did not recognise the page |
| Overall operation timeout | mention "timeout" and the timeout in seconds |
| Browser/page closed unexpectedly | mention the page/browser being unavailable |

Never return `[]` for any of the above. Never attempt to bypass a CAPTCHA (no clicks,
no solving, no retry loops).

## 8. Timeout & tab lifecycle (hard requirements)

- Connect with `playwright.chromium.connect_over_cdp(url)`; **never** `launch()`/`launch_persistent_context()`.
- Reuse the existing context: `browser.contexts[0]`. Never create a context.
- Never call `browser.close()`, never call `context.close()`, never close pages that
  were not created by this call, never touch cookies, never install extensions.
- Each `tools/call` opens exactly one new tab via `context.new_page()` and closes
  **that** tab in a `finally` block, so the tab is closed on success, on parse error,
  on CAPTCHA/consent detection and on timeout.
- The whole search operation is wrapped in an overall timeout (default **30 s**,
  overridable by `GOOGLE_SEARCH_TIMEOUT` env var, seconds, float). On timeout the tab
  must still be closed and an error with "timeout" returned.
- Closing the tab must be tolerant: if `page.close()` raises, log to stderr and
  continue; the server must not crash and must keep answering requests.
- After any single failed call the server stays alive and serves the next request.

## 9. Logging hygiene (stderr only)

- **stdout** carries only MCP JSON-RPC frames. Nothing else. Not even a stray print.
- **stderr** carries all logs. Default level: `INFO`; overridden by `GOOGLE_SEARCH_LOG_LEVEL`.
- Logs must contain **no user query text, no result titles/snippets/URLs, no cookies,
  no CDP page/session identifiers**. A log line must not contain the query string that
  was searched, even as a substring.
- Allowed log content: event names, exception class names, durations, counts,
  error codes, fixed endpoint URL from configuration.
- Implement a redaction helper (`redact(text)`) that replaces occurrences of any
  sensitive string (the query, the search URL) with `[redacted]`; it is applied to any
  exception message or page-derived text written to stderr.
- The logger must be usable before the search runs, and must be flushed.

## 10. Testability hooks

The tests must be able to run fully offline, so the implementation must expose:

- `mcp_google_search.search.GoogleSearch` with constructor
  `GoogleSearch(cdp_url=..., timeout=..., connect=None, log=None)` where `connect` is a
  callable `connect(cdp_url) -> browser` (defaults to a thin wrapper around
  `playwright.chromium.connect_over_cdp`). Tests inject a fake browser.
- `GoogleSearch.search(query, limit) -> list[dict]` raising `SearchError` subclasses.
- `mcp_google_search.parsing.parse_results(html, limit) -> list[dict]` and
  `classify_page(html, url) -> str` (`"results" | "no-results" | "captcha" | "consent"`),
  both pure functions importable without a live browser.
- `mcp_google_search.protocol.Server` operating on file-like `stdin`/`stdout` objects
  plus a `logger`, with a method `handle_line(line: str) -> str | None` (returns the
  line to write to stdout, or None) and `run()` for the blocking loop. Tests drive
  `handle_line` directly, and also test `run()` via `io.StringIO`.
- `mcp_google_search.errors`: base `SearchError` with `.code`, plus subclasses
  `CdpUnreachableError`, `CaptchaError`, `ConsentError`, `UnknownMarkupError`,
  `TimeoutError_`-like `SearchTimeoutError`, `PageUnavailableError`.
- `mcp_google_search.validation.validate_search_arguments(arguments) -> tuple[str, int]`
  raising `ValidationError` (subclass of `SearchError` with `.code == -32602`).
- `mcp_google_search.server.main(argv=None)` used by `__main__.py`; also
  `build_server(...)`.

Fake Playwright objects in tests must record `new_page`, `close`, and must assert that
`browser.close` / `context.close` are never called.
