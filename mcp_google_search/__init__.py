"""``google-search`` - an MCP server that searches Google via an existing Chrome.

The package speaks MCP itself over stdio (newline-delimited JSON-RPC 2.0) with
no MCP SDK, and drives a real, already logged-in Chrome through the Chrome
DevTools Protocol using Playwright.  See ``CONTRACT.md`` for the authoritative
contract and ``README.md`` for usage.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .errors import (
    CdpUnreachableError,
    CaptchaError,
    ConsentError,
    PageUnavailableError,
    SearchError,
    SearchTimeoutError,
    UnknownMarkupError,
    ValidationError,
)
from .parsing import classify_page, parse_results
from .protocol import SERVER_NAME, PROTOCOL_VERSION, Server, build_tool_schema
from .redaction import Redactor, redact
from .search import GoogleSearch
from .validation import validate_search_arguments

__all__ = [
    "__version__",
    "SERVER_NAME",
    "PROTOCOL_VERSION",
    "Server",
    "build_tool_schema",
    "GoogleSearch",
    "parse_results",
    "classify_page",
    "validate_search_arguments",
    "redact",
    "Redactor",
    "SearchError",
    "ValidationError",
    "CdpUnreachableError",
    "CaptchaError",
    "ConsentError",
    "UnknownMarkupError",
    "SearchTimeoutError",
    "PageUnavailableError",
]
