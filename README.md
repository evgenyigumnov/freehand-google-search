# google-search MCP server

An [MCP](https://modelcontextprotocol.io) server that performs Google searches **inside your
already-running Chrome** over the Chrome DevTools Protocol, and returns the organic results to
any MCP client.

Why attach instead of fetching: Google serves real pages to a logged-in, warmed-up browser and
interstitials to cold HTTP clients. Driving your real Chrome means no CAPTCHA wall, no
cookie juggling and no fake user-agent — the server never touches cookies, never launches a
browser, and never closes anything it did not open.

The MCP protocol is implemented directly: newline-delimited JSON-RPC 2.0 over stdio, one object
per line, no MCP SDK. `CONTRACT.md` is the authoritative specification for behaviour; this file
is the operator guide.

## Tool

Exactly one tool is exposed.

| Tool | `search` |
| --- | --- |
| Description | Search Google with the logged-in browser session and return organic results. |
| Annotations | `readOnlyHint: true`, `openWorldHint: true` |

`inputSchema`:

```json
{
  "type": "object",
  "properties": {
    "query": { "type": "string", "description": "Search query. Must be non-empty." },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 20,
      "default": 10,
      "description": "Maximum number of organic results (1-20)."
    }
  },
  "required": ["query"],
  "additionalProperties": false
}
```

On success the result is `content[0].text` containing a JSON array of results, each object
having exactly these keys:

```json
[
  {"title": "asyncio — Asynchronous I/O", "url": "https://docs.python.org/3/library/asyncio.html", "snippet": "…"}
]
```

`snippet` is `""` when Google rendered none. Ads, "People also ask" boxes, carousels, video
blocks and other non-organic cards are filtered out. An **empty array means Google explicitly
reported no results** — it is never returned for a CAPTCHA, a consent wall, a timeout or a
markup change; those are errors.

## Install

Python 3.11 or newer. Playwright is the only runtime dependency; the browser driver it uses is
supplied by your already-installed Chrome.

```bash
python -m pip install -e .            # installs the google-search-mcp command
python -m pip install -e '.[dev]'     # plus pytest for the test suite
```

On Debian/Ubuntu-style systems with an externally managed Python, either activate a
virtualenv first or pass `--break-system-packages` (or `--user --break-system-packages`).

Run it directly without installing:

```bash
python -m mcp_google_search
```

The process speaks MCP on stdin/stdout and nothing else. **stdout carries only JSON-RPC frames**;
all diagnostics go to stderr.

## Start Chrome with remote debugging

The server connects only — it never launches a browser. Chrome must be started with a debugging
endpoint. Use a dedicated profile so your everyday session is untouched:

```bash
mkdir -p /tmp/chrome-cdp
google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp
```

Equivalent flags for `chromium`, `chromium-browser`, `google-chrome-stable`, `brave-browser`,
or `Microsoft Edge` (`msedge`). Then sign in to Google in that window once, so the session is
real. Leave the window open; the server attaches to it per search and detaches after.

Check the endpoint is up:

```bash
curl -s http://127.0.0.1:9222/json/version
```

## Connect from Freehand

Freehand reaches MCP servers over stdio. Add either entry to your MCP server configuration.

**Console script** (after `pip install -e .`):

```json
{
  "mcpServers": {
    "google-search": {
      "command": "google-search-mcp",
      "args": [],
      "env": {
        "GOOGLE_SEARCH_CDP_URL": "http://127.0.0.1:9222",
        "GOOGLE_SEARCH_TIMEOUT": "30",
        "GOOGLE_SEARCH_LOG_LEVEL": "INFO"
      }
    }
  }
}
```

**Raw module** (no install required — point `command` at your interpreter and `args` at the
package):

```json
{
  "mcpServers": {
    "google-search": {
      "command": "python3",
      "args": ["-m", "mcp_google_search"],
      "cwd": "/absolute/path/to/freehand-google-search",
      "env": {
        "GOOGLE_SEARCH_CDP_URL": "http://127.0.0.1:9222",
        "GOOGLE_SEARCH_TIMEOUT": "30",
        "GOOGLE_SEARCH_LOG_LEVEL": "INFO"
      }
    }
  }
}
```

Replace `/absolute/path/to/freehand-google-search` with the directory containing the
`mcp_google_search` package, or drop `cwd` and install the package so it is importable. Both
entries start the same server; the client sends `initialize`, then `tools/list`, then
`tools/call`.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `GOOGLE_SEARCH_CDP_URL` | `http://127.0.0.1:9222` | DevTools endpoint of the running Chrome. |
| `GOOGLE_SEARCH_TIMEOUT` | `30` | Overall per-search deadline in seconds, shared by navigation and parsing. |
| `GOOGLE_SEARCH_LOG_LEVEL` | `INFO` | stderr log level (`DEBUG`, `INFO`, `WARNING`, …). |

Flags `--cdp-url`, `--timeout`, `--log-level` override the environment for a single run.

## Try a search by hand

Talk to the server exactly as an MCP client does — two requests in, two frames out:

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"hand","version":"0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"query":"python asyncio","limit":5}}}' \
  | python3 -m mcp_google_search
```

To bypass the protocol and drive the parser directly against the live page:

```bash
python3 -c "import mcp_google_search as m; \
print('\n'.join(f\"{r['title']}\n  {r['url']}\n  {r['snippet'][:80]}\" for r in m.GoogleSearch(timeout=30).search('python asyncio', 5)))"
```

## Error semantics

Argument problems are **protocol errors** (JSON-RPC `error`, code `-32602`) because the request
never became a valid tool call. Browser-side problems are **tool results** with `"isError": true`
because the call was valid and the world got in the way.

| Situation | Where it surfaces | Code | Message mentions |
| --- | --- | --- | --- |
| Missing/blank/oversized `query`, wrong `limit` type or range, unknown argument, unknown tool | `error` | `-32602` | the offending field |
| Unknown method | `error` | `-32601` | the method name |
| Malformed JSON line | `error` | `-32603` | parse error |
| Non-object request, missing `method` | `error` | `-32600` | invalid request |
| Chrome not listening on the CDP endpoint | `isError: true` | — | CDP, the endpoint URL |
| Google showed a CAPTCHA / "unusual traffic" | `isError: true` | — | CAPTCHA, solve it by hand |
| Consent or cookie wall | `isError: true` | — | consent, resolved manually |
| Results container not recognised | `isError: true` | — | markup |
| Deadline exceeded | `isError: true` | — | timeout, the number of seconds |
| Page or browser went away mid-call | `isError: true` | — | unavailable |

CAPTCHAs and consent walls are **never** bypassed. The message tells you to solve them by hand in
the real Chrome window and retry; the server does not click, fill or dismiss anything.

## Logging hygiene

* Everything on stderr is redacted before it is written: query text is never logged at all, and
  result URLs, titles, snippets, cookies and CDP page/session identifiers are replaced with
  `[redacted]` if any code path formats them into a message.
* Log records carry event names (`search.completed`, `protocol.initialize`) and counts or
  durations, never search content.
* stdout is reserved for JSON-RPC frames only. A stray `print()` would break the client, so the
  package never prints.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `CDP ... http://127.0.0.1:9222` unreachable | Chrome is not running with `--remote-debugging-port=9222`, or `--user-data-dir` points elsewhere. Start it as shown above. |
| Client disconnects immediately on start | Something wrote to stdout. Run manually and check every non-frame line lands on stderr. |
| CAPTCHA error right after a burst of searches | Solve it once in the Chrome window, then retry; space out requests. |
| Consent error | Accept cookies in the Chrome window once, then retry. |
| Markup error after a Google redesign | The container markers in `mcp_google_search/parsing.py` need a new generation added; save the page HTML and extend `_RESULT_BLOCK_ATTRS` / `_NON_ORGANIC_*`. |
| Timeout on a slow link | Raise `GOOGLE_SEARCH_TIMEOUT`; the tab is still closed and the error still returned. |

## Tests

`pytest` runs offline by default — no Chromium required, since parsing and protocol handling are
tested against recorded HTML and in-memory streams. One optional test hits the real browser and
is deselected unless you opt in:

```bash
pytest                     # offline
GOOGLE_SEARCH_LIVE=1 pytest -m live   # against Chrome on :9222
```
