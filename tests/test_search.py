"""Driver tests: error taxonomy and the hard tab-lifecycle rules.

CONTRACT.md section 8 is the interesting part here.  For *every* path - success and
every failure - the tests assert that

* exactly one ``context.new_page()`` happened,
* the page that call created was closed exactly once,
* ``browser.close()`` was never called,
* ``context.close()`` was never called,
* tabs that were already open were not closed.

The Playwright objects are the doubles from ``conftest``; nothing touches a browser.
"""

from __future__ import annotations

import logging
import time

import pytest

import mcp_google_search.search as search_module
from mcp_google_search.errors import (
    CaptchaError,
    CdpUnreachableError,
    ConsentError,
    PageUnavailableError,
    SearchError,
    SearchTimeoutError,
    UnknownMarkupError,
)
from mcp_google_search.search import (
    DEFAULT_CDP_URL,
    DEFAULT_TIMEOUT_SECONDS,
    GoogleSearch,
    build_search_url,
    resolve_cdp_url,
    resolve_timeout,
)

from conftest import (
    DISTINCTIVE_QUERY,
    FakeBrowser,
    FakeContext,
    FakePage,
    RecordingConnect,
    read_fixture,
)

CDP_URL = "http://127.0.0.1:9222"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def build(pw_registry, *, pages=None, page_defaults=None, connect=None, log=None, timeout=5.0, cdp_url=CDP_URL):
    """Build a GoogleSearch over a registered fake browser stack."""
    stack = pw_registry.stack(pages=pages, **(page_defaults or {}))
    if connect is None:
        connect = RecordingConnect(stack["browser"])
    searcher = GoogleSearch(cdp_url=cdp_url, timeout=timeout, connect=connect, log=log)
    return searcher, stack, connect


def assert_lifecycle(stack, *, tabs_closed=True, new_pages=1):
    """Assert the CONTRACT.md section 8 lifecycle rules for one call."""
    browser, context = stack["browser"], stack["context"]
    assert browser.close_calls == 0, "browser.close() must never be called"
    assert context.close_calls == 0, "context.close() must never be called"
    assert context.new_page_calls == new_pages, f"expected {new_pages} new_page() call(s)"
    created = context.created_pages
    pre_existing = [page for page in context.pages if page not in created]
    for page in created:
        if tabs_closed:
            assert page.close_calls == 1, "the tab opened by the call must be closed exactly once"
            assert page.closed
        else:
            assert page.close_calls == 0
    for page in pre_existing:
        assert page.close_calls == 0, "a tab that was not created by this call must not be closed"
        assert not page.closed
    return created


def searcher_over(pw_registry, fixture: str, **kwargs):
    """A searcher whose page serves ``fixture``."""
    return build(pw_registry, page_defaults={"html": read_fixture(fixture)}, **kwargs)


# ---------------------------------------------------------------------------
# connect failures
# ---------------------------------------------------------------------------
def test_connect_failure_raises_cdp_unreachable_mentioning_the_endpoint(pw_registry, quiet_logger):
    connect = RecordingConnect(raises=ConnectionRefusedError("Connection refused"))
    searcher, stack, connect = build(pw_registry, connect=connect, cdp_url=CDP_URL)
    with pytest.raises(CdpUnreachableError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 5)
    message = str(excinfo.value)
    assert "CDP" in message
    assert CDP_URL in message, "the message must name the endpoint it could not reach"
    assert "9222" in message
    assert "--remote-debugging-port" in message, "the message should say how to fix it"


def test_connect_failure_leaves_the_browser_alone(pw_registry):
    connect = RecordingConnect(raises=OSError("no route to host"))
    searcher, stack, connect = build(pw_registry, connect=connect)
    with pytest.raises(SearchError):
        searcher.search(DISTINCTIVE_QUERY, 5)
    assert len(connect.calls) == 1
    assert connect.calls[0][0] == CDP_URL
    assert stack["browser"].close_calls == 0
    assert stack["context"].close_calls == 0
    assert stack["context"].new_page_calls == 0, "no tab may be opened when the connection failed"


def test_connect_receives_the_configured_cdp_url(pw_registry):
    connect = RecordingConnect()
    searcher, stack, connect = build(pw_registry, connect=connect, cdp_url="http://127.0.0.1:9444")
    with pytest.raises(SearchError):
        searcher.search(DISTINCTIVE_QUERY, 5)
    assert connect.calls[0][0] == "http://127.0.0.1:9444"


def test_browser_without_contexts_raises_a_clear_error(pw_registry, quiet_logger):
    browser = FakeBrowser([])
    pw_registry.browsers.append(browser)
    searcher = GoogleSearch(cdp_url=CDP_URL, timeout=5, connect=RecordingConnect(browser), log=quiet_logger)
    with pytest.raises(SearchError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 5)
    message = str(excinfo.value).lower()
    assert "context" in message or "browser" in message or "window" in message
    assert browser.close_calls == 0


# ---------------------------------------------------------------------------
# success
# ---------------------------------------------------------------------------
def test_successful_search_returns_organic_results(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", log=quiet_logger, timeout=5)
    results = searcher.search(DISTINCTIVE_QUERY, 5)
    assert isinstance(results, list) and len(results) == 5
    assert all(set(r) == {"title", "url", "snippet"} for r in results)
    assert_lifecycle(stack)


def test_success_navigates_to_a_google_search_url(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", log=quiet_logger)
    searcher.search("python asyncio", 7)
    page = stack["context"].created_pages[0]
    url = page.navigated_url
    assert url.startswith("https://www.google.com/search?")
    assert "q=python+asyncio" in url
    assert "num=7" in url


def test_success_closes_only_the_new_tab_and_keeps_existing_ones(pw_registry, quiet_logger):
    existing = FakePage(index=0, html="<html><body>untouched</body></html>")
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", pages=[existing], log=quiet_logger)
    searcher.search(DISTINCTIVE_QUERY, 5)
    created = assert_lifecycle(stack)
    assert existing in stack["context"].pages, "the pre-existing tab must still be listed"
    assert len(created) == 1
    assert created[0] is not existing


def test_consecutive_searches_open_and_close_one_tab_each(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", log=quiet_logger)
    for _ in range(3):
        assert len(searcher.search(DISTINCTIVE_QUERY, 5)) == 5
    assert_lifecycle(stack, new_pages=3)
    assert all(page.close_calls == 1 for page in stack["context"].created_pages)
    assert stack["browser"].close_calls == 0


def test_close_does_not_touch_the_browser_or_tabs(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", log=quiet_logger)
    searcher.search(DISTINCTIVE_QUERY, 5)
    searcher.close()
    assert stack["browser"].close_calls == 0
    assert stack["context"].close_calls == 0
    assert all(page.close_calls == 1 for page in stack["context"].created_pages)


# ---------------------------------------------------------------------------
# interstitials and markup: errors, never []
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("fixture", "error", "keywords"),
    [
        ("captcha.html", CaptchaError, ("captcha", "hand")),
        ("consent.html", ConsentError, ("consent", "manually")),
        ("unknown_markup.html", UnknownMarkupError, ("markup",)),
    ],
)
def test_interstitials_raise_and_never_return_an_empty_list(pw_registry, quiet_logger, fixture, error, keywords):
    searcher, stack, _connect = searcher_over(pw_registry, fixture, log=quiet_logger)
    with pytest.raises(error) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 10)
    message = str(excinfo.value).lower()
    for keyword in keywords:
        assert keyword in message, f"the message must mention {keyword!r}: {message}"
    assert_lifecycle(stack)


def test_captcha_message_says_it_is_not_bypassed(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "captcha.html", log=quiet_logger)
    with pytest.raises(CaptchaError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 10)
    message = str(excinfo.value).lower()
    assert "not bypass" in message or "does not bypass" in message
    assert "re-authenticat" in message or "solve" in message


def test_captcha_is_detected_from_a_sorry_url(pw_registry, quiet_logger):
    stack = pw_registry.stack(url="https://www.google.com/sorry/index?continue=x", html="<html><body>hi</body></html>")
    searcher = GoogleSearch(cdp_url=CDP_URL, timeout=5, connect=RecordingConnect(stack["browser"]), log=quiet_logger)
    with pytest.raises(CaptchaError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


def test_consent_is_detected_from_a_consent_url(pw_registry, quiet_logger):
    stack = pw_registry.stack(url="https://consent.google.com/save?gl=gb", html="<html><body>choose</body></html>")
    searcher = GoogleSearch(cdp_url=CDP_URL, timeout=5, connect=RecordingConnect(stack["browser"]), log=quiet_logger)
    with pytest.raises(ConsentError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


def test_no_results_is_the_only_empty_list_case(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "no_results.html", log=quiet_logger)
    results = searcher.search(DISTINCTIVE_QUERY, 10)
    assert results == []
    assert_lifecycle(stack)


def test_ads_only_page_raises_a_markup_error_instead_of_an_empty_list(pw_registry, quiet_logger):
    searcher, stack, _connect = searcher_over(pw_registry, "ad_only.html", log=quiet_logger)
    with pytest.raises(UnknownMarkupError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


# ---------------------------------------------------------------------------
# navigation failures
# ---------------------------------------------------------------------------
def test_hanging_goto_raises_a_timeout_mentioning_the_deadline(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"goto_behavior": "slow", "slow_seconds": 0.0, "html": "<html></html>"},
        log=quiet_logger,
        timeout=2.5,
    )
    started = time.monotonic()
    with pytest.raises(SearchTimeoutError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert time.monotonic() - started < 5
    message = str(excinfo.value)
    assert "timeout" in message.lower()
    assert "2.5" in message, "the message must state the timeout in seconds"
    assert_lifecycle(stack)


def test_slow_goto_that_returns_after_the_deadline_still_times_out(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"slow_seconds": 0.3, "html": "<html><body>late</body></html>"},
        log=quiet_logger,
        timeout=0.05,
    )
    with pytest.raises(SearchTimeoutError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert "timeout" in str(excinfo.value).lower()
    assert_lifecycle(stack)


def test_closed_page_raises_page_unavailable(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"goto_behavior": RuntimeError("Target page, context or browser has been closed")},
        log=quiet_logger,
    )
    with pytest.raises(PageUnavailableError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 10)
    message = str(excinfo.value).lower()
    assert "unavailable" in message
    assert_lifecycle(stack)


def test_generic_navigation_failure_raises_page_unavailable(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"goto_behavior": RuntimeError("net::ERR_NAME_NOT_RESOLVED")},
        log=quiet_logger,
    )
    with pytest.raises(PageUnavailableError) as excinfo:
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert "unavailable" in str(excinfo.value).lower() or "could not be loaded" in str(excinfo.value)
    assert_lifecycle(stack)


def test_content_failure_raises_a_search_error(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry, page_defaults={"content_raises": RuntimeError("detached Frame")}, log=quiet_logger
    )
    with pytest.raises(SearchError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


# ---------------------------------------------------------------------------
# closing the tab must be tolerant
# ---------------------------------------------------------------------------
def test_page_close_failure_does_not_propagate_on_success(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"html": read_fixture("serp_modern.html"), "close_raises": RuntimeError("tab is gone")},
        log=quiet_logger,
    )
    results = searcher.search(DISTINCTIVE_QUERY, 5)
    assert len(results) == 5
    assert stack["context"].created_pages[0].close_calls == 1
    assert stack["browser"].close_calls == 0
    assert stack["context"].close_calls == 0


def test_page_close_failure_does_not_propagate_on_error(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"html": read_fixture("captcha.html"), "close_raises": RuntimeError("nope")},
        log=quiet_logger,
    )
    with pytest.raises(CaptchaError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert stack["context"].created_pages[0].close_calls == 1
    assert stack["browser"].close_calls == 0


def test_server_survives_a_failing_close_and_answers_again(pw_registry, quiet_logger):
    """One bad tab close must not stop the server from serving the next call."""
    stack = pw_registry.stack(html=read_fixture("captcha.html"), close_raises=RuntimeError("boom"))
    context = stack["context"]
    searcher = GoogleSearch(cdp_url=CDP_URL, timeout=5, connect=RecordingConnect(stack["browser"]), log=quiet_logger)
    with pytest.raises(CaptchaError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert context.created_pages[0].close_calls == 1, "the tab must still be closed"
    # The next call gets a good page: the server is still alive and serving.
    context._page_defaults = {"html": read_fixture("serp_modern.html")}
    assert len(searcher.search(DISTINCTIVE_QUERY, 5)) == 5
    assert context.new_page_calls == 2
    assert stack["browser"].close_calls == 0
    assert stack["context"].close_calls == 0


# ---------------------------------------------------------------------------
# unexpected errors inside the parser still close the tab
# ---------------------------------------------------------------------------
def test_tab_is_closed_when_parsing_raises_unexpectedly(pw_registry, quiet_logger, monkeypatch):
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", log=quiet_logger)

    def boom(*args, **kwargs):
        raise RuntimeError("parser exploded")

    monkeypatch.setattr(search_module, "parse_results", boom)
    with pytest.raises(RuntimeError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


def test_tab_is_closed_when_classification_raises_unexpectedly(pw_registry, quiet_logger, monkeypatch):
    searcher, stack, _connect = searcher_over(pw_registry, "serp_modern.html", log=quiet_logger)

    def boom(*args, **kwargs):
        raise ValueError("classifier exploded")

    monkeypatch.setattr(search_module, "classify_page", boom)
    with pytest.raises(ValueError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


def test_tab_is_closed_when_navigation_times_out(pw_registry, quiet_logger):
    searcher, stack, _connect = build(
        pw_registry,
        page_defaults={"goto_behavior": "slow", "html": "<html></html>"},
        log=quiet_logger,
        timeout=1.0,
    )
    with pytest.raises(SearchTimeoutError):
        searcher.search(DISTINCTIVE_QUERY, 10)
    assert_lifecycle(stack)


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
def test_default_cdp_url_and_timeout():
    assert DEFAULT_CDP_URL == "http://127.0.0.1:9222"
    assert DEFAULT_TIMEOUT_SECONDS == 30.0


def test_resolve_timeout_prefers_the_explicit_value():
    assert resolve_timeout(5) == 5.0


def test_resolve_timeout_reads_the_environment(monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_TIMEOUT", "12.5")
    assert resolve_timeout(None) == 12.5


@pytest.mark.parametrize("value", ["", "abc", "0", "-3", None])
def test_resolve_timeout_falls_back_for_bad_values(monkeypatch, value):
    monkeypatch.delenv("GOOGLE_SEARCH_TIMEOUT", raising=False)
    assert resolve_timeout(value) == DEFAULT_TIMEOUT_SECONDS


def test_resolve_cdp_url_priority(monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_CDP_URL", "http://127.0.0.1:9555")
    assert resolve_cdp_url("http://127.0.0.1:9999") == "http://127.0.0.1:9999"
    assert resolve_cdp_url(None) == "http://127.0.0.1:9555"
    monkeypatch.delenv("GOOGLE_SEARCH_CDP_URL")
    assert resolve_cdp_url(None) == DEFAULT_CDP_URL


def test_build_search_url_encodes_the_query():
    url = build_search_url("python asyncio & more", 5)
    assert "q=python+asyncio+%26+more" in url
    assert "num=5" in url


def test_the_driver_never_launches_a_browser():
    """CONTRACT.md section 8: connect_over_cdp only, never launch()."""
    import inspect

    source = inspect.getsource(search_module)
    assert "connect_over_cdp" in source
    assert ".launch(" not in source
    assert "launch_persistent_context" not in source


# ---------------------------------------------------------------------------
# optional real-browser test
# ---------------------------------------------------------------------------
@pytest.mark.live
def test_live_search_against_a_real_chrome():
    """Opt-in: ``GOOGLE_SEARCH_LIVE=1 pytest -m live`` with Chrome on :9222."""
    from conftest import live_enabled

    if not live_enabled():  # pragma: no cover - guarded by the collection hook
        pytest.skip("GOOGLE_SEARCH_LIVE is not set")
    searcher = GoogleSearch(timeout=30, log=logging.getLogger("mcp_google_search"))
    try:
        results = searcher.search("python asyncio", 3)
    finally:
        searcher.close()
    assert isinstance(results, list)
    assert all(set(r) == {"title", "url", "snippet"} for r in results)


def test_connect_timeout_is_reported_as_a_timeout_not_a_dead_endpoint():
    """A connect that outruns the budget must say 'timeout', not 'CDP unreachable'.

    Regression: with a very small overall timeout the connect raised a Playwright
    TimeoutError, which was mapped onto CdpUnreachableError, telling the user to
    restart a Chrome instance that was in fact healthy.
    """
    from playwright._impl._errors import TimeoutError as PlaywrightTimeoutError

    def connect(cdp_url: str, timeout: float = 0.0):
        raise PlaywrightTimeoutError("Timeout 0.0ms exceeded.")

    searcher = GoogleSearch(cdp_url="http://127.0.0.1:9222", timeout=0.001, connect=connect)
    with pytest.raises(SearchTimeoutError) as excinfo:
        searcher.search("python asyncio", 3)
    message = str(excinfo.value)
    assert "timeout" in message.lower()
    assert "0.001" in message
    assert "Could not connect" not in message
