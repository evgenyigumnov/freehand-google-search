"""JSON-RPC 2.0 framing and MCP method handling (CONTRACT.md sections 3-6).

The server speaks MCP itself over stdio: newline-delimited JSON, one object per
line, no embedded newlines.  No MCP SDK is involved.

:class:`Server` works on any pair of file-like ``stdin``/``stdout`` objects plus
a logger, so tests can drive :meth:`Server.handle_line` directly with strings
and never touch a real pipe.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, TextIO

from . import __version__
from .errors import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    SearchError,
    ValidationError,
)
from .validation import TOOL_NAME, validate_search_arguments, validate_tool_name

__all__ = [
    "PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "SERVER_NAME",
    "SEARCH_TOOL",
    "build_tool_schema",
    "Server",
]

#: Protocol version reported when the client does not send a supported one.
PROTOCOL_VERSION = "2024-11-05"
#: Protocol versions echoed back verbatim when the client proposes them.
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
)
#: ``serverInfo.name``.
SERVER_NAME = "google-search"


def build_tool_schema() -> dict[str, Any]:
    """Return the single ``search`` tool definition (CONTRACT.md section 4)."""
    return {
        "name": TOOL_NAME,
        "title": "Google Search",
        "description": "Search Google with the logged-in browser session and return organic results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query. Must be non-empty.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 10,
                    "description": "Maximum number of organic results (1-20).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    }


#: The tool list is static; built once at import time.
SEARCH_TOOL = build_tool_schema()


def _dumps(payload: dict[str, Any]) -> str:
    """Serialise one frame: compact, no embedded newlines, one line only."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class Server:
    """Minimal MCP server over a pair of file-like objects.

    Args:
        stdin: Object providing ``readline()``; defaults to :data:`sys.stdin`.
        stdout: Object providing ``write()``/``flush()``; defaults to
            :data:`sys.stdout`.  Only JSON-RPC frames are ever written here.
        logger: Logger for diagnostics (stderr in production).
        search: Search backend exposing ``search(query, limit)``; any callable
            works too.  Built lazily when omitted.
    """

    def __init__(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        logger: logging.Logger | None = None,
        search: Any = None,
        *,
        version: str = __version__,
    ) -> None:
        import sys

        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.log = logger if logger is not None else logging.getLogger("mcp_google_search")
        self._search = search
        self.version = version
        self._tools: list[dict[str, Any]] = [SEARCH_TOOL]

    # -- public API ----------------------------------------------------------
    @property
    def search(self) -> Any:
        """The search backend, created on first use when not injected."""
        if self._search is None:
            from .search import GoogleSearch

            self._search = GoogleSearch(log=self.log)
        return self._search

    @search.setter
    def search(self, backend: Any) -> None:
        """Allow tests (and callers) to swap the backend after construction."""
        self._search = backend

    def handle_line(self, line: str) -> str | None:
        """Process one input line and return the line to write, or ``None``.

        ``None`` means "write nothing": blank lines and notifications produce no
        output, which is what keeps stdout clean.
        """
        text = (line or "").strip()
        if not text:
            return None

        try:
            message = json.loads(text)
        except (ValueError, TypeError):
            self._log("warning", "protocol.parse_error")
            return _dumps(self._error(None, PARSE_ERROR, "Parse error: the line is not valid JSON."))

        if not isinstance(message, dict):
            self._log("warning", "protocol.invalid_request type=%s" % type(message).__name__)
            return _dumps(
                self._error(None, INVALID_REQUEST, "Invalid request: expected a JSON object.")
            )

        method = message.get("method")
        has_id = "id" in message
        request_id = message.get("id")

        if not isinstance(method, str) or not method:
            if has_id:
                return _dumps(self._error(request_id, INVALID_REQUEST, "Invalid request: missing 'method'."))
            return None  # unidentifiable notification: nothing to answer

        if not has_id:
            # A notification: never write anything to stdout.
            return None

        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._log("warning", "protocol.invalid_params method=%s" % method)
            return _dumps(
                self._error(request_id, INVALID_PARAMS, "Invalid params: 'params' must be an object.")
            )

        handler = self._HANDLERS.get(method)
        if handler is None:
            self._log("info", "protocol.method_not_found")
            return _dumps(self._error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}."))

        try:
            result = handler(self, params)
        except ValidationError as exc:
            return _dumps(self._error(request_id, exc.code, exc.message))
        except SearchError as exc:
            return _dumps(self._error(request_id, exc.code, exc.message))
        except Exception as exc:  # never let one bad frame kill the server
            self._log("error", "protocol.internal_error exception=%s" % type(exc).__name__)
            return _dumps(self._error(request_id, PARSE_ERROR, "Internal error while handling the request."))

        return _dumps({"jsonrpc": "2.0", "id": request_id, "result": result})

    def run(self) -> None:
        """Read stdin line by line until EOF, writing frames to stdout."""
        while True:
            try:
                line = self.stdin.readline()
            except KeyboardInterrupt:  # pragma: no cover - interactive only
                raise
            except Exception as exc:
                self._log("error", "protocol.stdin_failed exception=%s" % type(exc).__name__)
                return
            if not line:
                break  # EOF
            try:
                frame = self.handle_line(line)
            except Exception as exc:  # pragma: no cover - handle_line is defensive
                self._log("error", "protocol.frame_failed exception=%s" % type(exc).__name__)
                continue
            if frame:
                self._write(frame)

    # -- helpers -------------------------------------------------------------
    def _write(self, frame: str) -> None:
        try:
            self.stdout.write(frame + "\n")
            self.stdout.flush()
        except Exception as exc:
            self._log("error", "protocol.stdout_failed exception=%s" % type(exc).__name__)

    def _log(self, level: str, message: str) -> None:
        try:
            getattr(self.log, level, self.log.info)(message)
        except Exception:  # pragma: no cover - a broken logger must not crash us
            pass

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    @staticmethod
    def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    # -- MCP methods ---------------------------------------------------------
    def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer ``initialize``, echoing a supported protocol version."""
        requested = params.get("protocolVersion")
        if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
            protocol_version = requested
        else:
            protocol_version = PROTOCOL_VERSION
        self._log("info", "protocol.initialize")
        return {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": self.version},
        }

    def handle_tools_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer ``tools/list`` with exactly one tool."""
        return {"tools": list(self._tools)}

    def handle_ping(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer ``ping`` with an empty object."""
        return {}

    def handle_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        """Dispatch ``tools/call``; validation errors stay protocol errors."""
        raw_name = params.get("name")
        validate_tool_name(raw_name)  # raises ValidationError mentioning the name

        arguments = params.get("arguments")
        if arguments is None:
            raise ValidationError("Missing 'arguments': the 'search' tool requires an object with a 'query'.")

        # Validation happens before any browser work.
        query, limit = validate_search_arguments(arguments)

        backend = self.search
        call: Callable[..., Any] = backend.search if hasattr(backend, "search") else backend
        try:
            results = call(query, limit)
        except SearchError as exc:
            # Operational failures are results, not protocol errors.
            self._log("warning", "tools.call_failed error=%s" % type(exc).__name__)
            return self._tool_error(str(exc))
        except Exception as exc:
            self._log("error", "tools.call_crashed exception=%s" % type(exc).__name__)
            return self._tool_error(
                f"The search could not be completed ({type(exc).__name__}). "
                "Check that Chrome is running with remote debugging enabled, then retry."
            )

        payload = list(results or [])
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "isError": False,
        }

    @staticmethod
    def _tool_error(message: str) -> dict[str, Any]:
        return {
            "content": [{"type": "text", "text": message}],
            "isError": True,
        }

    #: Method table, bound after the class body.
    _HANDLERS: dict[str, Callable[..., dict[str, Any]]] = {}


Server._HANDLERS = {
    "initialize": Server.handle_initialize,
    "tools/list": Server.handle_tools_list,
    "tools/call": Server.handle_tools_call,
    "ping": Server.handle_ping,
}
