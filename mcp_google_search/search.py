"""Playwright / Chrome DevTools Protocol driver for Google searches.

Hard rules implemented here (CONTRACT.md section 8):

* connect **only** with ``playwright.chromium.connect_over_cdp``; a browser is
  never launched;
* the existing browser context (``browser.contexts[0]``) is reused, never
  created, and never closed;
* the browser itself is never closed;
* every search opens exactly one new tab and closes **that** tab in a
  ``finally`` block, so the tab disappears on success, on parse error, on
  CAPTCHA/consent detection and on timeout;
* the whole operation is bounded by an overall timeout (30 s by default,
  ``GOOGLE_SEARCH_TIMEOUT`` overrides it).

The module imports Playwright lazily so that it stays importable - and the rest
of the package testable - on a machine without a browser or without Playwright.
"""

from __future__ import annotations

import inspect
import os
import time
from typing import Any, Callable, Protocol
from urllib.parse import quote_plus

from .errors import (
    CdpUnreachableError,
    CaptchaError,
    ConsentError,
    PageUnavailableError,
    SearchError,
    SearchTimeoutError,
    UnknownMarkupError,
)
from .parsing import PAGE_CAPTCHA, PAGE_CONSENT, PAGE_NO_RESULTS, classify_page, parse_results
from .redaction import Redactor, redact
from .validation import DEFAULT_LIMIT

__all__ = [
    "DEFAULT_CDP_URL",
    "DEFAULT_TIMEOUT_SECONDS",
    "TIMEOUT_ENV_VAR",
    "CDP_URL_ENV_VAR",
    "SEARCH_URL_TEMPLATE",
    "GoogleSearch",
    "resolve_timeout",
    "resolve_cdp_url",
    "build_search_url",
    "redact",
]

#: Default Chrome DevTools Protocol endpoint of a locally started Chrome.
DEFAULT_CDP_URL = "http://127.0.0.1:9222"
#: Default overall timeout for one search operation, in seconds.
DEFAULT_TIMEOUT_SECONDS = 30.0
#: Environment variable overrides.
TIMEOUT_ENV_VAR = "GOOGLE_SEARCH_TIMEOUT"
CDP_URL_ENV_VAR = "GOOGLE_SEARCH_CDP_URL"
#: Google search endpoint; ``{query}`` is URL-encoded, ``{num}`` the result count.
SEARCH_URL_TEMPLATE = "https://www.google.com/search?q={query}&num={num}&hl=en"


class _BrowserLike(Protocol):
    """Structural type of the object :meth:`GoogleSearch.search` needs."""

    contexts: list[Any]


def resolve_timeout(value: float | str | int | None = None) -> float:
    """Return the overall search timeout in seconds.

    Priority: explicit ``value``, then ``GOOGLE_SEARCH_TIMEOUT``, then
    :data:`DEFAULT_TIMEOUT_SECONDS`.  Invalid values fall back to the default.
    """
    candidate: object = value
    if candidate is None:
        candidate = os.environ.get(TIMEOUT_ENV_VAR)
    if candidate is None or candidate == "":
        return DEFAULT_TIMEOUT_SECONDS
    try:
        timeout = float(candidate)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if timeout <= 0:
        return DEFAULT_TIMEOUT_SECONDS
    return timeout


def resolve_cdp_url(value: str | None = None) -> str:
    """Return the CDP endpoint URL (argument, then env var, then default)."""
    candidate = value if value else os.environ.get(CDP_URL_ENV_VAR)
    return (candidate or DEFAULT_CDP_URL).strip() or DEFAULT_CDP_URL


def build_search_url(query: str, num: int = DEFAULT_LIMIT) -> str:
    """Build the Google search URL for ``query`` (never logged verbatim)."""
    return SEARCH_URL_TEMPLATE.format(query=quote_plus(query), num=max(1, int(num)))


def _call_with_supported_kwargs(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call ``func`` with only the keyword arguments its signature accepts.

    Playwright's ``goto``/``content`` accept ``timeout``; a test double may not.
    Passing an unsupported keyword would raise ``TypeError`` and look like a
    search failure, so the signature is inspected first.
    """
    if not kwargs:
        return func(*args)
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):  # builtins and some callables
        return func(*args, **kwargs)
    parameters = signature.parameters.values()
    if any(param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters):
        return func(*args, **kwargs)
    accepted = {name for name in kwargs if name in signature.parameters}
    if accepted != set(kwargs):
        rejected = sorted(set(kwargs) - accepted)
        raise TypeError(f"unsupported keyword argument(s): {', '.join(rejected)}")
    return func(*args, **{name: kwargs[name] for name in accepted})


def _is_timeout_error(exc: BaseException) -> bool:
    """True when ``exc`` looks like a Playwright/CDP timeout."""
    if type(exc).__name__.lower().find("timeout") != -1:
        return True
    return "timeout" in str(exc).lower() or "timed out" in str(exc).lower()


class _CdpSession:
    """Owns the Playwright driver for the lifetime of a :class:`GoogleSearch`.

    The driver is started lazily on the first search and stopped by :meth:`close`.
    Stopping the driver disconnects from Chrome; it never closes the browser or
    any of its tabs.
    """

    def __init__(self, cdp_url: str, timeout: float) -> None:
        self.cdp_url = cdp_url
        self.timeout = timeout
        self._playwright: Any = None

    def connect(self) -> Any:
        if self._playwright is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:  # pragma: no cover - playwright is a hard dep
                raise CdpUnreachableError(
                    f"Playwright is not installed, so no CDP connection to {self.cdp_url} is possible. "
                    "Install the 'playwright' package, then start Chrome with "
                    "--remote-debugging-port=9222."
                ) from exc
            self._playwright = sync_playwright().start()
        try:
            return self._playwright.chromium.connect_over_cdp(
                self.cdp_url, timeout=self.timeout * 1000
            )
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Disconnect the driver.  The browser and its tabs are left untouched."""
        playwright, self._playwright = self._playwright, None
        if playwright is None:
            return
        try:
            playwright.stop()
        except Exception:  # pragma: no cover - best effort cleanup
            pass


class GoogleSearch:
    """Runs Google searches in an already running Chrome via CDP.

    Args:
        cdp_url: CDP endpoint, defaults to ``http://127.0.0.1:9222``.
        timeout: Overall timeout per search, in seconds.
        connect: Injectable ``connect(cdp_url, timeout) -> browser`` callable.
            Tests pass a fake here; the default wraps
            ``playwright.chromium.connect_over_cdp``.
        log: Optional logger; defaults to ``logging.getLogger("mcp_google_search")``.
    """

    def __init__(
        self,
        cdp_url: str | None = None,
        timeout: float | None = None,
        connect: Callable[..., Any] | None = None,
        log: Any = None,
    ) -> None:
        import logging

        self.cdp_url = resolve_cdp_url(cdp_url)
        self.timeout = resolve_timeout(timeout)
        self._connect = connect
        self.log = log if log is not None else logging.getLogger("mcp_google_search")
        self._redactor = Redactor()
        self._session: _CdpSession | None = None

    # -- public API ----------------------------------------------------------
    def search(self, query: str, limit: int = DEFAULT_LIMIT) -> list[dict[str, str]]:
        """Search Google and return organic results.

        Args:
            query: Non-empty search string (already validated by the caller).
            limit: Maximum number of results to return.

        Returns:
            A list of ``{"title", "url", "snippet"}`` dicts.  An empty list is
            returned **only** when Google explicitly reports no results; every
            other failure raises a :class:`~mcp_google_search.errors.SearchError`
            subclass.
        """
        started = time.monotonic()
        url = build_search_url(query, limit)
        self._redactor.add(query)
        self._redactor.add(url)
        page = None
        try:
            browser = self._open_browser()
            context = self._reuse_context(browser)
            page = context.new_page()
            self._log("info", "search.tab_opened count=1")
            html, final_url = self._fetch(page, url)
            results = self._interpret(html, final_url, limit)
            self._log(
                "info",
                "search.completed results=%d duration_ms=%d" % (len(results), self._elapsed_ms(started)),
            )
            return results
        finally:
            if page is not None:
                self._close_tab(page)
                self._redactor.clear()

    # -- internals -----------------------------------------------------------
    def _open_browser(self) -> Any:
        """Connect over CDP, mapping failures onto :class:`CdpUnreachableError`."""
        try:
            if self._connect is not None:
                return self._connect_once()
            if self._session is None:
                self._session = _CdpSession(self.cdp_url, self.timeout)
            return self._session.connect()
        except SearchError:
            raise
        except Exception as exc:
            if _is_timeout_error(exc):
                # The connect itself outran the overall budget: that is a
                # timeout, not a broken endpoint, and saying otherwise would
                # send the user off to restart a perfectly healthy Chrome.
                self._log("error", "search.connect_timeout")
                raise SearchTimeoutError(self._timeout_message()) from exc
            raise self._cdp_error(exc) from exc

    def _connect_once(self) -> Any:
        """Call the injected ``connect`` callable, tolerating either signature."""
        assert self._connect is not None
        try:
            return _call_with_supported_kwargs(self._connect, self.cdp_url, timeout=self.timeout)
        except TypeError:
            # A double that only accepts (cdp_url).
            return self._connect(self.cdp_url)

    def close(self) -> None:
        """Release the Playwright driver.  Never closes the browser or tabs."""
        if self._session is not None:
            self._session.stop()
            self._session = None

    def _cdp_error(self, exc: BaseException) -> CdpUnreachableError:
        self._log("error", "search.connect_failed exception=%s" % type(exc).__name__)
        return CdpUnreachableError(
            f"Could not connect to the browser over CDP at {self.cdp_url} "
            f"({type(exc).__name__}). Check that Chrome is running with "
            f"--remote-debugging-port=9222 and that http://127.0.0.1:9222 responds, then retry."
        )

    @staticmethod
    def _reuse_context(browser: Any) -> Any:
        """Reuse ``browser.contexts[0]``; never create a context."""
        contexts = list(getattr(browser, "contexts", []) or [])
        if not contexts:
            raise PageUnavailableError(
                "The connected browser has no open context, so no tab could be opened. "
                "Open a Chrome window in the browser that exposes the CDP endpoint and retry."
            )
        return contexts[0]

    def _fetch(self, page: Any, url: str) -> tuple[str, str]:
        """Navigate a fresh tab to ``url`` and return ``(html, final_url)``.

        The deadline is shared by every step, so the whole operation - not each
        individual call - is bounded by ``self.timeout``.
        """
        deadline = time.monotonic() + self.timeout
        try:
            _call_with_supported_kwargs(
                page.goto, url, timeout=self._remaining_ms(deadline), wait_until="domcontentloaded"
            )
        except SearchTimeoutError:
            raise
        except Exception as exc:
            raise self._navigation_error(exc, deadline) from exc
        try:
            html = page.content()
        except Exception as exc:
            raise self._navigation_error(exc, deadline) from exc
        self._remaining_ms(deadline)  # fail fast if the deadline already passed
        final_url = str(getattr(page, "url", "") or url)
        self._log("debug", "search.page_loaded bytes=%d" % len(html or ""))
        return html or "", final_url

    def _remaining_ms(self, deadline: float) -> int:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SearchTimeoutError(self._timeout_message())
        return max(1, int(remaining * 1000))

    def _timeout_message(self) -> str:
        return (
            f"Search timeout: the operation exceeded its {self.timeout:g} second timeout. "
            "The browser may be busy or the page slow to render. Retry, or raise "
            "GOOGLE_SEARCH_TIMEOUT if your connection is slow."
        )

    def _navigation_error(self, exc: BaseException, deadline: float) -> SearchError:
        """Map a Playwright navigation failure onto the error taxonomy."""
        name = type(exc).__name__.lower()
        message = redact(str(exc)).lower()
        if time.monotonic() >= deadline or "timeout" in name or "timeout" in message:
            self._log("error", "search.timeout elapsed_ms=%d" % self._elapsed_ms(deadline - self.timeout))
            return SearchTimeoutError(self._timeout_message())
        if "closed" in message or "crashed" in message or "detached" in message:
            self._log("error", "search.page_unavailable exception=%s" % type(exc).__name__)
            return PageUnavailableError(
                "The page or browser became unavailable while the search was running "
                "(the tab was closed or Chrome restarted). Open a new tab in the browser and retry."
            )
        self._log("error", "search.navigation_failed exception=%s" % type(exc).__name__)
        return PageUnavailableError(
            f"The search page could not be loaded ({type(exc).__name__}). "
            "Check the network connection and that the browser is still running, then retry."
        )

    def _interpret(self, html: str, final_url: str, limit: int) -> list[dict[str, str]]:
        """Classify the page and turn it into results or a clear error."""
        kind = classify_page(html, final_url)
        if kind == PAGE_CAPTCHA:
            self._log("warning", "search.blocked_by_captcha")
            raise CaptchaError(
                "Google returned a CAPTCHA / 'unusual traffic' page. This server does not bypass "
                "CAPTCHAs and never will. Solve it by hand: focus the Chrome window on the CDP "
                "endpoint, complete the check, and re-authenticating manually is required before "
                "retrying the search."
            )
        if kind == PAGE_CONSENT:
            self._log("warning", "search.blocked_by_consent")
            raise ConsentError(
                "Google returned a consent / cookie page. This server does not accept cookies on "
                "your behalf. The consent must be resolved manually in the browser: open the Chrome "
                "window on the CDP endpoint, click through the consent prompt once, then retry."
            )
        if kind == PAGE_NO_RESULTS:
            self._log("info", "search.no_results")
            return []
        results = parse_results(html, limit)
        if not results:
            self._log("warning", "search.unrecognised_markup bytes=%d" % len(html or ""))
            raise UnknownMarkupError(
                "The search page rendered but the parser did not recognise its markup, so no "
                "organic results could be extracted. Google may have changed its layout, or the "
                "page may be a redirect or interstitial. Retry; if it persists, update the parser."
            )
        return results

    def _close_tab(self, page: Any) -> None:
        """Close only the tab this call opened; tolerate failures."""
        try:
            page.close()
            self._log("debug", "search.tab_closed")
        except Exception as exc:
            # Never let a failing close break the server: log and carry on.
            self._log("warning", "search.tab_close_failed exception=%s" % type(exc).__name__)

    def _elapsed_ms(self, started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def _log(self, level: str, message: str) -> None:
        """Emit a redacted log line; logging must never break a search."""
        try:
            getattr(self.log, level, self.log.info)(redact(message))
        except Exception:  # pragma: no cover - a broken logger must not crash us
            pass
