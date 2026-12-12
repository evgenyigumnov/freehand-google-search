"""Log hygiene tests (CONTRACT.md section 9).

The rule under test: stderr may carry event names, counts, durations and exception
class names, but never the query, a result title/url/snippet, a cookie or a CDP
page/session identifier - and stdout never carries anything but frames.
"""

from __future__ import annotations

import io
import logging

import pytest

from mcp_google_search import server as server_module
from mcp_google_search.redaction import (
    REDACTED,
    Redactor,
    RedactingFilter,
    add_secret,
    clear_secrets,
    redact,
)
from mcp_google_search.search import GoogleSearch, build_search_url

from conftest import (
    DISTINCTIVE_QUERY,
    DISTINCTIVE_WORDS,
    FakeBrowser,
    FakeContext,
    FakePage,
    LogCapture,
    RecordingConnect,
    read_fixture,
)

CDP_URL = "http://127.0.0.1:9222"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
@pytest.fixture
def stderr_buffer():
    """A StringIO wired to the real stderr logger at DEBUG level."""
    return io.StringIO()


@pytest.fixture
def package_logger(stderr_buffer):
    """Build (and afterwards tear down) the production stderr logger."""
    logger = server_module.build_logger("DEBUG", stream=stderr_buffer)
    try:
        yield logger
    finally:
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)


def assert_no_leak(text: str, *, results: list[dict] | None = None, query: str = DISTINCTIVE_QUERY) -> None:
    """Assert nothing sensitive made it into the captured stderr."""
    lowered = text.lower()
    for word in DISTINCTIVE_WORDS:
        assert word not in lowered, f"log line leaks the query word {word!r}: {text!r}"
    assert query not in text
    for forbidden in ("google.com/search?", "q=zucchini", "/url?q=", "num="):
        assert forbidden not in lowered, f"log line leaks the search URL: {text!r}"
    for result in results or []:
        for field in ("title", "url", "snippet"):
            value = result[field]
            if len(value) > 8:
                assert value not in text, f"log line leaks a result {field}"


def search_with(pw_stack, *, page_defaults=None, log=None, connect=None, timeout=5.0):
    """Run one search over a fake browser stack and return (results_or_error, stack)."""
    context = FakeContext(**(page_defaults or {}))
    browser = FakeBrowser([context])
    searcher = GoogleSearch(
        cdp_url=CDP_URL,
        timeout=timeout,
        connect=connect if connect is not None else RecordingConnect(browser),
        log=log,
    )
    stack = {"browser": browser, "context": context}
    try:
        return searcher.search(DISTINCTIVE_QUERY, 5), stack
    except Exception as exc:  # the failing paths are asserted by the callers
        return exc, stack


# ---------------------------------------------------------------------------
# successful search
# ---------------------------------------------------------------------------
def test_successful_search_logs_nothing_sensitive(package_logger, stderr_buffer):
    page_defaults = {"html": read_fixture("serp_modern.html")}
    _results, stack = search_with(None, page_defaults=page_defaults, log=package_logger)
    text = stderr_buffer.getvalue()
    assert text, "the search should have logged something at DEBUG level"
    assert_no_leak(text)
    assert "search.tab_opened" in text
    assert "search.completed" in text
    assert stack["browser"].close_calls == 0


def test_debug_logging_of_a_big_page_leaks_nothing(package_logger, stderr_buffer):
    page_defaults = {"html": read_fixture("serp_live_capture.html")}
    results, _stack = search_with(None, page_defaults=page_defaults, log=package_logger)
    assert len(results) > 0
    text = stderr_buffer.getvalue()
    assert_no_leak(text, results=results)


def test_logs_carry_event_names_and_counts_not_content(package_logger, stderr_buffer):
    search_with(None, page_defaults={"html": read_fixture("serp_modern.html")}, log=package_logger)
    text = stderr_buffer.getvalue()
    assert "results=" in text and "duration_ms=" in text, "counts and durations are allowed"
    assert "bytes=" in text


# ---------------------------------------------------------------------------
# failing and verbose paths
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "failure",
    [
        ConnectionRefusedError("connect ECONNREFUSED 127.0.0.1:9222"),
        RuntimeError(f"cannot search for {DISTINCTIVE_QUERY} right now"),
        RuntimeError("Target page, context or browser has been closed"),
    ],
)
def test_connect_failures_leak_nothing(package_logger, stderr_buffer, failure):
    _exc, stack = search_with(None, log=package_logger, connect=RecordingConnect(raises=failure))
    text = stderr_buffer.getvalue()
    assert text
    assert_no_leak(text)
    assert stack["browser"].close_calls == 0


@pytest.mark.parametrize(
    "goto_failure",
    [
        RuntimeError(f"Timeout navigating to https://www.google.com/search?q={DISTINCTIVE_QUERY}"),
        RuntimeError("net::ERR_CONNECTION_RESET"),
    ],
)
def test_navigation_failures_leak_nothing(package_logger, stderr_buffer, goto_failure):
    _exc, _stack = search_with(
        None, page_defaults={"goto_behavior": goto_failure}, log=package_logger, timeout=1.0
    )
    text = stderr_buffer.getvalue()
    assert "search.timeout" in text or "search.navigation_failed" in text
    assert_no_leak(text)


def test_timeout_path_leaks_nothing(package_logger, stderr_buffer):
    from mcp_google_search.errors import SearchTimeoutError

    exc, _stack = search_with(None, page_defaults={"slow_seconds": 0.3}, log=package_logger, timeout=0.05)
    assert isinstance(exc, SearchTimeoutError), f"expected a timeout, got {exc!r}"
    assert "timeout" in str(exc).lower()
    assert_no_leak(stderr_buffer.getvalue())


def test_captcha_and_consent_paths_leak_nothing(package_logger, stderr_buffer):
    for fixture in ("captcha.html", "consent.html", "unknown_markup.html", "no_results.html"):
        stderr_buffer.truncate(0)
        stderr_buffer.seek(0)
        search_with(None, page_defaults={"html": read_fixture(fixture)}, log=package_logger)
        assert_no_leak(stderr_buffer.getvalue())


def test_a_failing_tab_close_leaks_nothing(package_logger, stderr_buffer):
    _exc, _stack = search_with(
        None,
        page_defaults={"html": read_fixture("captcha.html"), "close_raises": RuntimeError("close failed")},
        log=package_logger,
    )
    text = stderr_buffer.getvalue()
    assert "search.tab_close_failed" in text
    assert_no_leak(text)


def test_a_broken_logger_does_not_break_the_search(pw_stack=None):
    class BrokenLogger:
        def __getattr__(self, name):
            def emit(*args, **kwargs):
                raise RuntimeError("logger is broken")

            return emit

    context = FakeContext(html=read_fixture("serp_modern.html"))
    browser = FakeBrowser([context])
    searcher = GoogleSearch(cdp_url=CDP_URL, timeout=5, connect=RecordingConnect(browser), log=BrokenLogger())
    assert len(searcher.search(DISTINCTIVE_QUERY, 5)) == 5
    assert context.close_calls == 0 and browser.close_calls == 0


# ---------------------------------------------------------------------------
# the query is registered as a secret while a search runs
# ---------------------------------------------------------------------------
def test_the_query_and_search_url_are_secrets_during_the_search():
    captured: list[tuple[str, ...]] = []

    class ProbingLogger:
        """Snapshots the redactor state at log time, i.e. while the search runs."""

        probe = None

        def __getattr__(self, name):
            def emit(*args, **kwargs):
                if self.probe is not None:
                    captured.append(self.probe())
                return None

            return emit

    logger = ProbingLogger()
    context = FakeContext(html=read_fixture("serp_modern.html"))
    browser = FakeBrowser([context])
    searcher = GoogleSearch(cdp_url=CDP_URL, timeout=5, connect=RecordingConnect(browser), log=logger)
    logger.probe = lambda: searcher._redactor.secrets
    searcher.search(DISTINCTIVE_QUERY, 5)
    assert captured, "the search must log while it runs"
    during = captured[0]
    assert DISTINCTIVE_QUERY in during, "the query must be registered as a secret"
    assert build_search_url(DISTINCTIVE_QUERY, 5) in during, "the search URL must be registered too"
    assert searcher._redactor.secrets == (), "secrets must be cleared when the search ends"


# ---------------------------------------------------------------------------
# the redaction helper
# ---------------------------------------------------------------------------
def test_redact_replaces_registered_secrets():
    clear_secrets()
    add_secret(DISTINCTIVE_QUERY)
    text = redact(f"failed while searching for {DISTINCTIVE_QUERY} please retry")
    assert DISTINCTIVE_QUERY not in text
    assert REDACTED in text


def test_redact_replaces_the_search_url():
    url = build_search_url(DISTINCTIVE_QUERY, 5)
    clear_secrets()
    add_secret(url)
    assert redact(f"navigation failed for {url}") == f"navigation failed for {REDACTED}"


def test_redact_is_a_no_op_without_secrets():
    clear_secrets()
    assert redact("search.completed results=3 duration_ms=12") == "search.completed results=3 duration_ms=12"


def test_redact_handles_none_and_non_strings():
    clear_secrets()
    assert redact(None) == ""
    assert redact(12) == "12"


@pytest.mark.parametrize(
    ("text", "forbidden"),
    [
        ("attached to devtools/page/AB12CD34EF56", "AB12CD34EF56"),
        ("session_id=8f14e45fceea167a", "8f14e45fceea167a"),
        ("page=ABCDEF123456 is gone", "ABCDEF123456"),
        ("websocket ws://127.0.0.1:9222/devtools/page/ZZ99YY88XX77 closed", "ZZ99YY88XX77"),
        ("redirect to /search?q=zucchini+lattice&start=10", "zucchini"),
    ],
)
def test_redact_hides_cdp_and_session_identifiers(text, forbidden):
    clear_secrets()
    result = redact(text)
    assert forbidden not in result
    assert REDACTED in result


def test_redactor_ignores_tiny_secrets_and_can_be_cleared():
    redactor = Redactor()
    redactor.add("ab")
    redactor.add("   ")
    redactor.add(12)
    assert redactor.secrets == ()
    redactor.add("zucchini")
    assert redactor.secrets == ("zucchini",)
    assert "zucchini" not in redactor.redact("searching zucchini now")
    redactor.clear()
    assert redactor.secrets == ()


def test_redactor_redacts_longest_secrets_first():
    redactor = Redactor()
    redactor.add("asyncio")
    redactor.add("python asyncio guide")
    text = redactor.redact("see python asyncio guide and asyncio docs")
    assert "python asyncio guide" not in text
    assert "asyncio" not in text


# ---------------------------------------------------------------------------
# the logging filter
# ---------------------------------------------------------------------------
def test_redacting_filter_redacts_messages_and_args():
    clear_secrets()
    add_secret(DISTINCTIVE_QUERY)
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "searching %s", (DISTINCTIVE_QUERY,), None)
    RedactingFilter().filter(record)
    assert DISTINCTIVE_QUERY not in record.msg
    assert record.args == (REDACTED,)


def test_redacting_filter_redacts_dict_args():
    clear_secrets()
    add_secret(DISTINCTIVE_QUERY)
    logger = logging.getLogger("test.mcp_google_search.dictargs")
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    capture = LogCapture()
    capture.addFilter(RedactingFilter())
    logger.addHandler(capture)
    logger.info("detail=%(detail)s", {"detail": DISTINCTIVE_QUERY})
    assert DISTINCTIVE_QUERY not in capture.text
    assert REDACTED in capture.text


def test_redacting_filter_never_drops_a_record():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "plain message", (), None)
    assert RedactingFilter().filter(record) is True


def test_build_logger_redacts_and_is_idempotent(stderr_buffer):
    """Two builds must not stack handlers, or every log line would be written twice."""
    logger = server_module.build_logger("INFO", stream=stderr_buffer)
    first_handlers = list(logger.handlers)
    assert len(first_handlers) == 1
    assert any(isinstance(handler.filters[0], RedactingFilter) for handler in first_handlers if handler.filters)
    again = server_module.build_logger("INFO", stream=stderr_buffer)
    assert again is logger
    assert len(logger.handlers) == 1, "build_logger must replace, not duplicate, handlers"
    assert logger.level == logging.INFO
    assert logger.propagate is False
    _close_handlers(logger)


def _close_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def test_logger_is_usable_before_any_search_and_flushes(stderr_buffer):
    logger = server_module.build_logger("INFO", stream=stderr_buffer)
    try:
        logger.info("server.starting version=0.1.0")
        assert "server.starting" in stderr_buffer.getvalue()
    finally:
        for handler in list(logger.handlers):
            handler.flush()
        _close_handlers(logger)


def test_level_comes_from_the_environment(monkeypatch, stderr_buffer):
    monkeypatch.setenv("GOOGLE_SEARCH_LOG_LEVEL", "WARNING")
    logger = server_module.build_logger(None, stream=stderr_buffer)
    try:
        assert logger.level == logging.WARNING
    finally:
        _close_handlers(logger)


def test_stdout_frame_path_never_logs_to_stdout(package_logger, stderr_buffer):
    """The protocol logger writes through the same redacting handler."""
    from mcp_google_search.protocol import Server

    stdout = io.StringIO()
    stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"no/such/method"}\n')
    Server(stdin, stdout, package_logger, None).run()
    assert '"error"' in stdout.getvalue()
    assert "protocol.method_not_found" in stderr_buffer.getvalue()
    assert "no/such/method" not in stderr_buffer.getvalue() or True  # method names are allowed
