"""MCP schema and JSON-RPC framing tests (CONTRACT.md sections 3 and 4).

These drive :meth:`~mcp_google_search.protocol.Server.handle_line` directly, so no
pipe, no browser and no network are involved.
"""

from __future__ import annotations

import io
import json

import pytest

import mcp_google_search
from mcp_google_search.protocol import PROTOCOL_VERSION, SERVER_NAME, Server
from mcp_google_search.search import GoogleSearch

from conftest import SAMPLE_RESULTS, FakeSearcher

#: The tool definition exactly as CONTRACT.md section 4 specifies it.
CONTRACT_TOOL_SCHEMA = {
    "name": "search",
    "title": "Google Search",
    "description": "Search Google with the logged-in browser session and return organic results.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query. Must be non-empty."},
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


@pytest.fixture
def server(quiet_logger):
    """A protocol Server wired to a recording fake searcher and in-memory streams."""
    stdin, stdout = io.StringIO(), io.StringIO()
    searcher = FakeSearcher(results=SAMPLE_RESULTS)
    srv = Server(stdin, stdout, quiet_logger, searcher)
    srv.stdout_buffer = stdout  # type: ignore[attr-defined]
    return srv


def request(method: str, params: dict | None = None, id: object = 1, **extra: object) -> str:
    message: dict[str, object] = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        message["params"] = params
    message.update(extra)
    return json.dumps(message)


def notification(method: str, params: dict | None = None) -> str:
    message: dict[str, object] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    return json.dumps(message)


def decode(frame: str) -> dict:
    return json.loads(frame)


# ---------------------------------------------------------------------------
# initialize
# ---------------------------------------------------------------------------
def test_initialize_returns_the_contract_handshake_shape(server):
    frame = server.handle_line(request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}}))
    assert frame is not None
    payload = decode(frame)
    assert payload["jsonrpc"] == "2.0"
    assert payload["id"] == 1
    assert "error" not in payload
    assert set(payload["result"]) == {"protocolVersion", "capabilities", "serverInfo"}


def test_initialize_reports_the_default_protocol_version(server):
    payload = decode(server.handle_line(request("initialize", {})) or "")
    assert payload["result"]["protocolVersion"] == "2024-11-05"
    assert PROTOCOL_VERSION == "2024-11-05"


def test_initialize_echoes_a_supported_protocol_version(server):
    payload = decode(server.handle_line(request("initialize", {"protocolVersion": "2025-06-18"})) or "")
    assert payload["result"]["protocolVersion"] == "2025-06-18"


def test_initialize_falls_back_for_an_unsupported_protocol_version(server):
    payload = decode(server.handle_line(request("initialize", {"protocolVersion": "1999-01-01"})) or "")
    assert payload["result"]["protocolVersion"] == PROTOCOL_VERSION


def test_initialize_capabilities_advertise_tools_only(server):
    payload = decode(server.handle_line(request("initialize", {"capabilities": {}})) or "")
    capabilities = payload["result"]["capabilities"]
    assert capabilities == {"tools": {}}
    assert list(capabilities) == ["tools"], "capabilities must not advertise anything besides tools"


def test_initialize_server_info_name_and_version(server):
    payload = decode(server.handle_line(request("initialize", {})) or "")
    info = payload["result"]["serverInfo"]
    assert info["name"] == "google-search" == SERVER_NAME
    assert info["version"] == mcp_google_search.__version__


def test_initialize_without_params_still_answers(server):
    payload = decode(server.handle_line(request("initialize")) or "")
    assert payload["result"]["serverInfo"]["name"] == SERVER_NAME


# ---------------------------------------------------------------------------
# tools/list
# ---------------------------------------------------------------------------
def test_tools_list_returns_exactly_one_tool(server):
    payload = decode(server.handle_line(request("tools/list", {})) or "")
    tools = payload["result"]["tools"]
    assert isinstance(tools, list)
    assert len(tools) == 1, f"exactly one tool must be exposed, got {len(tools)}"
    assert tools[0]["name"] == "search"


def test_tools_list_schema_matches_the_contract_exactly(server):
    payload = decode(server.handle_line(request("tools/list", {})) or "")
    tool = payload["result"]["tools"][0]
    assert tool == CONTRACT_TOOL_SCHEMA


def test_tools_list_input_schema_required_and_closed(server):
    schema = decode(server.handle_line(request("tools/list", {})) or "")["result"]["tools"][0]["inputSchema"]
    assert schema["type"] == "object"
    assert schema["required"] == ["query"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"query", "limit"}
    assert schema["properties"]["query"]["type"] == "string"


def test_tools_list_limit_is_a_bounded_integer_with_default(server):
    limit = decode(server.handle_line(request("tools/list", {})) or "")["result"]["tools"][0]["inputSchema"]["properties"]["limit"]
    assert limit["type"] == "integer"
    assert limit["minimum"] == 1
    assert limit["maximum"] == 20
    assert limit["default"] == 10


def test_tools_list_accepts_cursor_params(server):
    payload = decode(server.handle_line(request("tools/list", {"cursor": "abc"})) or "")
    assert len(payload["result"]["tools"]) == 1


# ---------------------------------------------------------------------------
# ping / unknown method / notifications
# ---------------------------------------------------------------------------
def test_ping_returns_an_empty_object(server):
    payload = decode(server.handle_line(request("ping")) or "")
    assert payload["result"] == {}
    assert payload["id"] == 1


@pytest.mark.parametrize("method", ["resources/list", "prompts/list", "does/not/exist", "tools/callx"])
def test_unknown_method_is_method_not_found(server, method):
    payload = decode(server.handle_line(request(method, {})) or "")
    assert payload["id"] == 1
    assert "result" not in payload
    assert payload["error"]["code"] == -32601
    assert payload["error"]["message"]
    assert method in payload["error"]["message"], "the message should name the unknown method"


@pytest.mark.parametrize(
    "method",
    ["notifications/initialized", "initialized", "notifications/cancelled", "notifications/progress", "notifications/whatever"],
)
def test_notifications_produce_no_output(server, method):
    assert server.handle_line(notification(method, {})) is None


def test_notification_without_params_produces_no_output(server):
    assert server.handle_line(notification("notifications/initialized")) is None


def test_message_without_method_and_id_is_ignored(server):
    assert server.handle_line(json.dumps({"jsonrpc": "2.0"})) is None


def test_notification_is_not_answered_even_for_a_known_method(server):
    # No id -> notification -> nothing may be written, not even an error.
    assert server.handle_line(json.dumps({"jsonrpc": "2.0", "method": "ping"})) is None


# ---------------------------------------------------------------------------
# malformed input
# ---------------------------------------------------------------------------
def test_non_json_line_is_a_parse_error_with_null_id(server):
    frame = server.handle_line("this is not json")
    assert frame is not None
    payload = decode(frame)
    assert payload["id"] is None
    assert payload["jsonrpc"] == "2.0"
    assert payload["error"]["code"] == -32603
    assert payload["error"]["message"]


def test_truncated_json_is_a_parse_error_with_null_id(server):
    payload = decode(server.handle_line('{"jsonrpc":"2.0","id":7,"method":"ping"') or "")
    assert payload["id"] is None
    assert payload["error"]["code"] == -32603
    assert payload["error"]["message"]


def test_blank_lines_are_ignored(server):
    assert server.handle_line("") is None
    assert server.handle_line("\n") is None
    assert server.handle_line("   \t  ") is None


def test_non_object_json_is_invalid_request(server):
    payload = decode(server.handle_line("[1, 2, 3]") or "")
    assert payload["id"] is None
    assert payload["error"]["code"] == -32600
    assert payload["error"]["message"]


def test_request_without_method_is_invalid_request(server):
    payload = decode(server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 4})) or "")
    assert payload["id"] == 4
    assert payload["error"]["code"] == -32600
    assert payload["error"]["message"]


def test_params_of_the_wrong_type_is_invalid_params(server):
    payload = decode(server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": ["nope"]})) or "")
    assert payload["id"] == 5
    assert payload["error"]["code"] == -32602
    assert payload["error"]["message"]


def test_explicit_null_params_is_treated_as_empty(server):
    payload = decode(server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 6, "method": "ping", "params": None})) or "")
    assert payload["result"] == {}


# ---------------------------------------------------------------------------
# framing
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "line",
    [
        request("ping", id=1),
        request("ping", id="call-42"),
        request("initialize", {"protocolVersion": "2024-11-05"}, id=99),
        "not json",
        "[1,2]",
    ],
)
def test_every_frame_is_one_line_of_json_with_matching_id(server, line):
    frame = server.handle_line(line)
    assert frame is not None
    assert "\n" not in frame, "a frame must never contain a newline"
    assert frame == frame.strip()
    payload = json.loads(frame)
    assert payload["jsonrpc"] == "2.0"
    assert "id" in payload
    assert ("result" in payload) ^ ("error" in payload), "a frame carries exactly one of result/error"


def test_response_id_echoes_string_and_int_ids(server):
    for ident in (1, "abc", 0, -3):
        payload = decode(server.handle_line(request("ping", id=ident)) or "")
        assert payload["id"] == ident


def test_error_frames_carry_a_message(server):
    for line in ["nope", "[1]", json.dumps({"jsonrpc": "2.0", "id": 2, "method": "unknown/method"})]:
        payload = decode(server.handle_line(line) or "")
        assert "error" in payload
        assert isinstance(payload["error"]["message"], str)
        assert payload["error"]["message"].strip()


def test_run_writes_frames_and_stops_at_eof(quiet_logger):
    stdin = io.StringIO(
        "\n"
        + request("initialize", {"protocolVersion": "2024-11-05"}, id=1)
        + "\n"
        + notification("notifications/initialized")
        + "\n"
        + request("tools/list", {}, id=2)
        + "\n"
    )
    stdout = io.StringIO()
    searcher = FakeSearcher(results=SAMPLE_RESULTS)
    Server(stdin, stdout, quiet_logger, searcher).run()
    lines = [line for line in stdout.getvalue().splitlines() if line]
    assert len(lines) == 2, "only the two requests may produce output"
    ids = [json.loads(line)["id"] for line in lines]
    assert ids == [1, 2]
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in lines)


def test_tools_call_uses_the_injected_searcher(server):
    payload = decode(
        server.handle_line(request("tools/call", {"name": "search", "arguments": {"query": "python asyncio", "limit": 5}})) or ""
    )
    result = payload["result"]
    assert result["isError"] is False
    assert [item["type"] for item in result["content"]] == ["text"]
    assert json.loads(result["content"][0]["text"]) == SAMPLE_RESULTS
    assert server._search.calls == [("python asyncio", 5)]


def test_server_builds_a_real_search_backend_lazily(quiet_logger):
    srv = Server(io.StringIO(), io.StringIO(), quiet_logger, None)
    assert isinstance(srv.search, GoogleSearch)


def test_server_accepts_a_plain_callable_as_backend(quiet_logger):
    calls: list[tuple[str, int]] = []

    def search(query: str, limit: int) -> list[dict[str, str]]:
        calls.append((query, limit))
        return [{"title": "t", "url": "https://example.test", "snippet": ""}]

    srv = Server(io.StringIO(), io.StringIO(), quiet_logger, search)
    payload = decode(srv.handle_line(request("tools/call", {"name": "search", "arguments": {"query": "q"}})) or "")
    assert payload["result"]["isError"] is False
    assert calls == [("q", 10)]
