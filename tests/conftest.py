"""Shared test doubles and fixtures for the ``google-search`` MCP test suite.

Everything here is **offline**: no network, no CDP, no Chromium.  The Playwright
objects are hand written doubles that record every interaction so the tests can
assert the hard tab-lifecycle rules of CONTRACT.md section 8:

* ``browser.close()`` is never called,
* ``context.close()`` is never called,
* pages that were not created by the call are never closed,
* exactly one ``context.new_page()`` happens and *that* page is closed exactly once.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

#: The distinctive query used by the log-hygiene tests: it must never appear on stderr.
DISTINCTIVE_QUERY = "zucchini quantum cryptography lattice"
DISTINCTIVE_WORDS = ("zucchini", "quantum", "cryptography", "lattice")


# ---------------------------------------------------------------------------
# fixtures on disk
# ---------------------------------------------------------------------------
def read_fixture(name: str) -> str:
    """Return the text of ``tests/fixtures/<name>``."""
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def fixture_text() -> Callable[[str], str]:
    """Factory returning the text of a fixture HTML file."""
    return read_fixture


# ---------------------------------------------------------------------------
# live marker
# ---------------------------------------------------------------------------
def live_enabled() -> bool:
    """True when the optional real-browser test is opted into."""
    return os.environ.get("GOOGLE_SEARCH_LIVE") == "1"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "live: talks to a real browser over CDP; deselected unless GOOGLE_SEARCH_LIVE=1"
    )


_LOOPBACK_PREFIXES = ("127.", "::1")


def _is_loopback(address) -> bool:
    if not isinstance(address, tuple) or not address:
        return True
    host = str(address[0])
    return host in ("localhost", "") or host.startswith(_LOOPBACK_PREFIXES)


def install_network_guard() -> None:
    """Make an outbound connection to anything but loopback fail loudly.

    The suite has to pass with no network and no browser, so a hidden dependency
    on the internet should fail the run instead of silently working.
    """
    import socket

    real_connect = socket.socket.connect
    real_create_connection = socket.create_connection

    def connect(self, address):  # noqa: ANN001 - mirrors the socket API
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
            raise AssertionError(f"tests must not use the network (attempted {address!r})")
        return real_connect(self, address)

    def create_connection(address, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        if not _is_loopback(address):
            raise AssertionError(f"tests must not use the network (attempted {address!r})")
        return real_create_connection(address, *args, **kwargs)

    socket.socket.connect = connect
    socket.create_connection = create_connection


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip every ``live`` test unless ``GOOGLE_SEARCH_LIVE=1`` is set."""
    if live_enabled():
        return
    install_network_guard()
    skip = pytest.mark.skip(reason="set GOOGLE_SEARCH_LIVE=1 to run the real-browser test")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


# ---------------------------------------------------------------------------
# Playwright doubles
# ---------------------------------------------------------------------------
class ForbiddenPlaywrightCall(AssertionError):
    """Raised by doubles when the implementation does something the contract forbids."""


class FakePage:
    """Stand-in for ``playwright.sync_api.Page``.

    Records ``goto``/``content``/``close`` calls.  ``goto`` behaviour is chosen by
    ``goto_behavior``: ``"ok"`` (default), ``"slow"`` (sleep past the deadline and
    then raise a timeout style error) or an exception instance to raise verbatim.
    """

    def __init__(
        self,
        index: int = 0,
        html: str = "",
        url: str = "https://www.google.com/search?q=test&num=10",
        goto_behavior: Any = "ok",
        content_raises: BaseException | None = None,
        close_raises: BaseException | None = None,
        slow_seconds: float = 0.0,
    ) -> None:
        self.index = index
        self._html = html
        self._url = url
        self.goto_behavior = goto_behavior
        self.content_raises = content_raises
        self.close_raises = close_raises
        self.slow_seconds = slow_seconds
        self.goto_calls: list[tuple[str, dict[str, Any]]] = []
        self.content_calls = 0
        self.close_calls = 0
        self.closed = False

    # -- API used by search.py ---------------------------------------------
    def goto(self, url: str, timeout: int | None = None, wait_until: str | None = None, **kwargs: Any) -> Any:
        self.goto_calls.append((url, {"timeout": timeout, "wait_until": wait_until, **kwargs}))
        if isinstance(self.goto_behavior, BaseException):
            raise self.goto_behavior
        if self.slow_seconds:
            time.sleep(self.slow_seconds)
        if self.goto_behavior == "slow":
            raise _FakeTimeoutError(f"Timeout {self.slow_seconds}s exceeded while navigating to {url}")
        return _FakeResponse(url)

    def content(self) -> str:
        self.content_calls += 1
        if self.content_raises is not None:
            raise self.content_raises
        return self._html

    @property
    def url(self) -> str:
        return self._url

    def close(self, **kwargs: Any) -> None:
        self.close_calls += 1
        self.closed = True
        if self.close_raises is not None:
            raise self.close_raises

    # -- test helpers -------------------------------------------------------
    @property
    def navigated_url(self) -> str:
        return self.goto_calls[0][0] if self.goto_calls else ""


class _FakeResponse:
    """Minimal stand-in for Playwright's ``Response``."""

    def __init__(self, url: str, status: int = 200) -> None:
        self.url = url
        self.status = status


class _FakeTimeoutError(Exception):
    """Named like Playwright's ``TimeoutError`` so search.py maps it to a timeout."""


class FakeContext:
    """Stand-in for ``BrowserContext``; records ``new_page`` and forbidden ``close``."""

    def __init__(self, pages: list[FakePage] | None = None, **page_defaults: Any) -> None:
        self.pages: list[FakePage] = list(pages or [])
        self.created_pages: list[FakePage] = []
        self.close_calls = 0
        self.new_page_calls = 0
        self._page_defaults = page_defaults

    @property
    def pre_existing_pages(self) -> list[FakePage]:
        return self.pages[: max(0, len(self.pages) - len(self.created_pages))]

    def new_page(self, **kwargs: Any) -> FakePage:
        self.new_page_calls += 1
        page = FakePage(index=self.new_page_calls, **self._page_defaults)
        self.created_pages.append(page)
        self.pages.append(page)
        return page

    def close(self, **kwargs: Any) -> None:
        self.close_calls += 1
        raise ForbiddenPlaywrightCall("context.close() must never be called (CONTRACT.md section 8)")


class FakeBrowser:
    """Stand-in for ``Browser``; reuses ``contexts[0]`` and records forbidden closes."""

    def __init__(self, contexts: list[FakeContext] | None = None) -> None:
        self.contexts: list[FakeContext] = list(contexts or [])
        self.close_calls = 0

    def close(self, **kwargs: Any) -> None:
        self.close_calls += 1
        raise ForbiddenPlaywrightCall("browser.close() must never be called (CONTRACT.md section 8)")

    def is_connected(self) -> bool:  # pragma: no cover - parity with Playwright
        return True


class RecordingConnect:
    """Injectable ``connect(cdp_url, ...)`` callable used by :class:`GoogleSearch`."""

    def __init__(self, browser: Any = None, raises: BaseException | None = None, *, accepts_timeout: bool = True) -> None:
        self.browser = browser if browser is not None else FakeBrowser([FakeContext()])
        self.raises = raises
        self.accepts_timeout = accepts_timeout
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, cdp_url: str, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((cdp_url, dict(kwargs)))
        if self.raises is not None:
            raise self.raises
        return self.browser


class FakeSearcher:
    """Stand-in for :class:`~mcp_google_search.search.GoogleSearch` in protocol tests."""

    def __init__(self, results: list[dict[str, str]] | None = None, error: BaseException | None = None) -> None:
        self.results = results if results is not None else []
        self.error = error
        self.calls: list[tuple[str, int]] = []
        self.close_calls = 0

    def search(self, query: str, limit: int = 10, **kwargs: Any) -> list[dict[str, str]]:
        self.calls.append((query, limit))
        if self.error is not None:
            raise self.error
        return list(self.results)

    def close(self) -> None:
        self.close_calls += 1


#: A realistic successful result payload used across the protocol tests.
SAMPLE_RESULTS: list[dict[str, str]] = [
    {
        "title": "asyncio — Asynchronous I/O",
        "url": "https://docs.python.org/3/library/asyncio.html",
        "snippet": "asyncio is a part of the Python standard library.",
    },
    {"title": "Real Python", "url": "https://realpython.com/python-async-io-guide/", "snippet": ""},
]


# ---------------------------------------------------------------------------
# logging helpers
# ---------------------------------------------------------------------------
class LogCapture(logging.Handler):
    """Logger handler that keeps every formatted record in memory."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record) if self.formatter else record.getMessage())

    @property
    def text(self) -> str:
        return "\n".join(self.records)

    def clear(self) -> None:
        self.records.clear()


@pytest.fixture
def log_capture() -> LogCapture:
    """A handler attached to a fresh logger; usable as ``GoogleSearch(log=...)``."""
    logger = logging.getLogger("test.mcp_google_search.capture")
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    capture = LogCapture()
    capture.formatter = logging.Formatter("%(levelname)s %(name)s: %(message)s")
    capture.setFormatter(capture.formatter)
    logger.addHandler(capture)
    yield capture
    logger.handlers.clear()


@pytest.fixture
def quiet_logger() -> logging.Logger:
    """A logger that swallows everything, for tests that only care about results."""
    logger = logging.getLogger("test.mcp_google_search.quiet")
    logger.handlers = [logging.NullHandler()]
    logger.setLevel(logging.CRITICAL)
    logger.propagate = False
    return logger


@pytest.fixture(autouse=True)
def _redaction_cleanup():
    """Never let a test leak registered secrets into the next one."""
    from mcp_google_search.redaction import clear_secrets

    clear_secrets()
    yield
    clear_secrets()


class PlaywrightRegistry:
    """Tracks every double a test created so the purity rules can be checked once.

    ``browser.close()`` and ``context.close()`` are forbidden for the whole life of
    the server (CONTRACT.md section 8), so they are verified after every test rather
    than only in the ones that happen to think about it.
    """

    def __init__(self) -> None:
        self.browsers: list[FakeBrowser] = []
        self.contexts: list[FakeContext] = []
        self.pages: list[FakePage] = []

    def stack(self, pages: list[FakePage] | None = None, **page_defaults: Any) -> dict[str, Any]:
        """Create a browser with one context and register all of its doubles."""
        context = FakeContext(pages=pages, **page_defaults)
        browser = FakeBrowser([context])
        self._register(browser, context)
        return {"browser": browser, "context": context, "pages": list(context.pages)}

    def _register(self, browser: FakeBrowser, context: FakeContext) -> None:
        self.browsers.append(browser)
        self.contexts.append(context)
        self.pages.extend(context.pages)
        # Tabs opened later are picked up by _register_opened_pages().

    def _register_opened_pages(self) -> None:
        for context in self.contexts:
            for page in context.created_pages:
                if page not in self.pages:
                    self.pages.append(page)

    @property
    def pre_existing_pages(self) -> list[FakePage]:
        """Tabs that were already open: the implementation must not close them."""
        return [page for context in self.contexts for page in context.pages if page not in context.created_pages]

    @property
    def created_pages(self) -> list[FakePage]:
        """Tabs opened by the implementation."""
        self._register_opened_pages()
        return [page for context in self.contexts for page in context.created_pages]

    @property
    def new_page_calls(self) -> int:
        return sum(context.new_page_calls for context in self.contexts)

    def verify(self) -> None:
        """Assert nothing forbidden happened to the browser or the context."""
        problems: list[str] = []
        for browser in self.browsers:
            if browser.close_calls:
                problems.append("browser.close() was called")
        for context in self.contexts:
            if context.close_calls:
                problems.append("context.close() was called")
        assert not problems, "; ".join(problems)


@pytest.fixture
def pw_registry() -> PlaywrightRegistry:
    return PlaywrightRegistry()


@pytest.fixture
def pw_stack(pw_registry: PlaywrightRegistry):
    """Factory building a registered browser/context stack for a test."""

    def build(pages: list[FakePage] | None = None, **page_defaults: Any) -> dict[str, Any]:
        return pw_registry.stack(pages=pages, **page_defaults)

    return build


@pytest.fixture(autouse=True)
def _playwright_purity(pw_registry: PlaywrightRegistry):
    """Fail any test in which the implementation closed the browser or a context."""
    yield
    pw_registry.verify()
