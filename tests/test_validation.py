"""Argument validation tests (CONTRACT.md section 5).

Two levels are covered: :func:`validate_search_arguments` in isolation, and the
same rules as seen through ``tools/call`` - including the hard requirement that
validation happens *before* any browser work.
"""

from __future__ import annotations

import io
import json

import pytest

from mcp_google_search.errors import SearchError, ValidationError
from mcp_google_search.protocol import Server
from mcp_google_search.search import GoogleSearch
from mcp_google_search.validation import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MAX_QUERY_LENGTH,
    MIN_LIMIT,
    validate_search_arguments,
    validate_tool_name,
)

from conftest import RecordingConnect


def code_of(excinfo: pytest.ExceptionInfo) -> int:
    return excinfo.value.code


# ---------------------------------------------------------------------------
# the happy path
# ---------------------------------------------------------------------------
def test_missing_limit_defaults_to_ten():
    assert validate_search_arguments({"query": "python asyncio"}) == ("python asyncio", 10)
    assert DEFAULT_LIMIT == 10


def test_query_is_stripped():
    assert validate_search_arguments({"query": "  python asyncio  "}) == ("python asyncio", 10)


@pytest.mark.parametrize("limit", [MIN_LIMIT, 1, 2, 10, 19, MAX_LIMIT, 20])
def test_limits_inside_the_range_are_accepted(limit):
    assert validate_search_arguments({"query": "q", "limit": limit}) == ("q", limit)


def test_explicit_null_limit_falls_back_to_the_default():
    # CONTRACT.md does not specify null; the server treats it as "not supplied".
    assert validate_search_arguments({"query": "q", "limit": None}) == ("q", 10)


def test_integral_float_limit_is_accepted():
    # CONTRACT.md only rejects a float "with a non-integral value".
    assert validate_search_arguments({"query": "q", "limit": 5.0}) == ("q", 5)


# ---------------------------------------------------------------------------
# query rules
# ---------------------------------------------------------------------------
def test_missing_query_is_invalid_params():
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({})
    assert code_of(excinfo) == -32602
    assert "query" in str(excinfo.value)


@pytest.mark.parametrize("query", ["", " ", "\t", "\n", "   \n\t  "])
def test_empty_or_whitespace_query_is_invalid_params(query):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": query})
    assert code_of(excinfo) == -32602
    assert "query" in str(excinfo.value)


@pytest.mark.parametrize("query", [None, 42, 3.5, True, ["python"], {"q": "python"}, object()])
def test_non_string_query_is_invalid_params(query):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": query})
    assert code_of(excinfo) == -32602
    assert "query" in str(excinfo.value)


def test_over_long_query_is_rejected():
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": "a" * (MAX_QUERY_LENGTH + 1)})
    assert code_of(excinfo) == -32602
    assert "query" in str(excinfo.value)


def test_query_at_the_maximum_length_is_accepted():
    assert validate_search_arguments({"query": "a" * MAX_QUERY_LENGTH})[0] == "a" * MAX_QUERY_LENGTH


def test_arguments_must_be_an_object():
    for bad in (None, "query=python", 7, ["query"]):
        with pytest.raises(ValidationError) as excinfo:
            validate_search_arguments(bad)
        assert code_of(excinfo) == -32602


# ---------------------------------------------------------------------------
# limit rules
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("limit", [0, -1, 21, 100, -1000])
def test_limit_outside_the_range_is_invalid_params(limit):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": "q", "limit": limit})
    assert code_of(excinfo) == -32602
    message = str(excinfo.value)
    assert "limit" in message
    assert "1" in message and "20" in message, "the message must state the allowed range"


@pytest.mark.parametrize("limit", [True, False])
def test_boolean_limit_is_invalid_params(limit):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": "q", "limit": limit})
    assert code_of(excinfo) == -32602
    assert "limit" in str(excinfo.value)


@pytest.mark.parametrize("limit", [2.5, 0.5, -1.5, 10.25, float("nan"), float("inf")])
def test_non_integral_float_limit_is_invalid_params(limit):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": "q", "limit": limit})
    assert code_of(excinfo) == -32602
    assert "limit" in str(excinfo.value)


@pytest.mark.parametrize("limit", ["10", "", "ten", [], {}, (10,)])
def test_non_numeric_limit_is_invalid_params(limit):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({"query": "q", "limit": limit})
    assert code_of(excinfo) == -32602
    assert "limit" in str(excinfo.value)


def test_validation_error_is_a_search_error_with_invalid_params_code():
    assert issubclass(ValidationError, SearchError)
    assert ValidationError.code == -32602


# ---------------------------------------------------------------------------
# unknown arguments and tools
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "extra",
    [{"num_results": 5}, {"foo": 1}, {"Query": "q", "query": "q"}, {"limit": 5, "maxResults": 3}],
)
def test_unknown_argument_keys_are_rejected(extra):
    with pytest.raises(ValidationError) as excinfo:
        validate_search_arguments({**extra, "query": "q"})
    assert code_of(excinfo) == -32602
    message = str(excinfo.value)
    assert "query" in message or any(key in message for key in extra), "the message should name the offending key"


def test_unknown_tool_name_is_invalid_params_mentioning_the_name():
    with pytest.raises(ValidationError) as excinfo:
        validate_tool_name("search_web")
    assert code_of(excinfo) == -32602
    assert "search_web" in str(excinfo.value)


@pytest.mark.parametrize("name", [None, "", 7, ["search"]])
def test_non_string_tool_name_is_invalid_params(name):
    with pytest.raises(ValidationError) as excinfo:
        validate_tool_name(name)
    assert code_of(excinfo) == -32602


def test_known_tool_name_passes():
    assert validate_tool_name("search") == "search"


# ---------------------------------------------------------------------------
# validation happens before any browser work
# ---------------------------------------------------------------------------
class CallTool:
    """Runs a ``tools/call`` through a GoogleSearch whose connect is recorded."""

    def __init__(self, quiet_logger) -> None:
        self.connect = RecordingConnect(raises=AssertionError("no browser work was expected"))
        self.logger = quiet_logger

    def __call__(self, arguments: object = ..., name: str = "search") -> dict:
        searcher = GoogleSearch(cdp_url="http://127.0.0.1:9222", timeout=1, connect=self.connect, log=self.logger)
        srv = Server(io.StringIO(), io.StringIO(), self.logger, searcher)
        params: dict[str, object] = {"name": name}
        if arguments is not ...:
            params["arguments"] = arguments
        frame = srv.handle_line(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}))
        assert frame is not None
        return json.loads(frame)


@pytest.fixture
def call_tool(quiet_logger) -> CallTool:
    return CallTool(quiet_logger)


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": 5},
        {"query": "q", "limit": 0},
        {"query": "q", "limit": 21},
        {"query": "q", "limit": True},
        {"query": "q", "limit": 1.5},
        {"query": "q", "unknown": 1},
        {"query": "a" * 1001},
    ],
)
def test_invalid_arguments_never_touch_the_browser(call_tool, arguments):
    payload = call_tool(arguments)
    assert "result" not in payload, f"invalid arguments must be a protocol error, got {payload}"
    assert payload["error"]["code"] == -32602
    assert payload["error"]["message"]
    assert call_tool.connect.calls == [], "the connect callable must never be called for invalid input"


def test_unknown_tool_never_touches_the_browser(call_tool):
    payload = call_tool({"query": "python asyncio"}, name="nope")
    assert payload["error"]["code"] == -32602
    assert "nope" in payload["error"]["message"]
    assert call_tool.connect.calls == []


def test_missing_arguments_member_never_touches_the_browser(call_tool):
    payload = call_tool(...)
    assert payload["error"]["code"] == -32602
    assert call_tool.connect.calls == []


def test_valid_arguments_do_connect_once(call_tool):
    """Sanity check that the harness above really can reach the browser."""
    from conftest import FakeSearcher  # noqa: F401 - imported for symmetry

    payload = call_tool({"query": "python asyncio"})
    assert payload["result"]["isError"] is True
    assert len(call_tool.connect.calls) == 1, "a valid call must connect exactly once"
