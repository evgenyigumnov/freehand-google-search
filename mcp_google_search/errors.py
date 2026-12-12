"""Error taxonomy for the ``google-search`` MCP server.

Two families of errors live here:

* **Protocol errors** (:class:`ValidationError` and friends) are translated into
  JSON-RPC ``error`` responses.  They are raised *before* any browser work and
  describe a bad request from the MCP client.
* **Operational errors** (:class:`CdpUnreachableError`, :class:`CaptchaError`, ...)
  describe a failure of the search itself.  They are reported to the client as a
  normal ``tools/call`` result with ``"isError": true`` so that the conversation
  can continue and a human can act on the message.

Every error carries a JSON-RPC ``code`` attribute; operational errors keep the
generic internal-error code because they never surface as protocol errors.
"""

from __future__ import annotations

__all__ = [
    "PARSE_ERROR",
    "INVALID_REQUEST",
    "METHOD_NOT_FOUND",
    "INVALID_PARAMS",
    "INTERNAL_ERROR",
    "SearchError",
    "ValidationError",
    "UnknownToolError",
    "CdpUnreachableError",
    "CaptchaError",
    "ConsentError",
    "UnknownMarkupError",
    "SearchTimeoutError",
    "PageUnavailableError",
]

#: JSON-RPC 2.0 error codes used by this server (see CONTRACT.md sections 3 and 5).
PARSE_ERROR = -32603
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class SearchError(Exception):
    """Base class for every error raised by this package.

    Attributes:
        code: JSON-RPC error code associated with the failure.
        message: Human readable description, safe to show to a client.
        cause: Optional underlying exception (never logged verbatim without
            redaction).
    """

    code: int = INTERNAL_ERROR

    def __init__(self, message: str = "", *, code: int | None = None, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.cause = cause

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message or type(self).__name__


class ValidationError(SearchError):
    """A tool argument failed validation.

    Raised before any browser work; mapped to a JSON-RPC ``-32602`` error.
    """

    code = INVALID_PARAMS


class UnknownToolError(ValidationError):
    """The client asked for a tool this server does not expose."""

    def __init__(self, name: str, message: str | None = None) -> None:
        super().__init__(message or f"Unknown tool: {name!r}. The only available tool is 'search'.")
        self.tool_name = name


class CdpUnreachableError(SearchError):
    """Could not connect to the Chrome DevTools Protocol endpoint."""


class CaptchaError(SearchError):
    """Google served a CAPTCHA / "unusual traffic" interstitial.

    Never bypassed: the operator has to solve it by hand in the real browser.
    """


class ConsentError(SearchError):
    """Google served a consent / cookie interstitial that needs manual action."""


class UnknownMarkupError(SearchError):
    """The search page rendered but the parser did not recognise its markup."""


class SearchTimeoutError(SearchError):
    """The overall search operation exceeded its deadline."""


class PageUnavailableError(SearchError):
    """The page or browser went away while the search was running."""
