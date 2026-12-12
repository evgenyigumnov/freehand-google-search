"""End-to-end stdio tests (CONTRACT.md sections 3 and 9).

Two levels:

* an in-process session driven through :class:`io.StringIO` streams, and
* a real subprocess running ``python -m mcp_google_search``, which is the only way
  to prove that **stdout carries JSON-RPC frames and nothing else**.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_google_search.protocol import PROTOCOL_VERSION, SERVER_NAME
from mcp_google_search.server import build_server, main

from conftest import SAMPLE_RESULTS, FakeSearcher, RecordingConnect, read_fixture

REPO_ROOT = Path(__file__).resolve().parent.parent


def frame(id: object, method: str, params: dict | None = None) -> str:
    message: dict[str, object] = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        message["params"] = params
    return json.dumps(message)


def notification(method: str) -> str:
    return json.dumps({"jsonrpc": "2.0", "method": method})


def parse_frames(text: str) -> list[dict]:
    """Parse stdout, asserting every line is exactly one JSON-RPC object."""
    frames = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        assert line == line.strip(), f"stdout line {number} must not be padded"
        try:
            payload = json.loads(line)
        except ValueError as exc:  # pragma: no cover - the interesting failure
            pytest.fail(f"stdout line {number} is not valid JSON ({exc}): {line[:200]!r}")
        assert isinstance(payload, dict), f"stdout line {number} is not a JSON object"
        assert payload.get("jsonrpc") == "2.0", f"stdout line {number} has no jsonrpc member"
        assert "id" in payload, f"stdout line {number} has no id member"
        assert ("\n" not in line)
        frames.append(payload)
    return frames


@pytest.fixture
def session(quiet_logger):
    """An in-process stdio session with a recording fake searcher."""
    stdin, stdout = io.StringIO(), io.StringIO()
    searcher = FakeSearcher(results=SAMPLE_RESULTS)
    server = build_server(stdin, stdout, quiet_logger, searcher)
    return {"stdin": stdin, "stdout": stdout, "server": server, "searcher": searcher}


def run(session, *lines: str) -> list[dict]:
    for line in lines:
        session["stdin"].write(line + "\n")
    session["stdin"].seek(0)
    session["server"].run()
    return parse_frames(session["stdout"].getvalue())


# ---------------------------------------------------------------------------
# in-process session
# ---------------------------------------------------------------------------
def test_full_session_over_stringio(session):
    frames = run(
        session,
        frame(1, "initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}),
        notification("notifications/initialized"),
        frame(2, "tools/list"),
        frame(3, "tools/call", {"name": "search", "arguments": {"query": "python asyncio", "limit": 5}}),
        frame(4, "ping"),
    )
    assert [payload["id"] for payload in frames] == [1, 2, 3, 4]
    assert set(frames[0]["result"]) == {"protocolVersion", "capabilities", "serverInfo"}
    assert frames[0]["result"]["serverInfo"]["name"] == SERVER_NAME
    assert len(frames[1]["result"]["tools"]) == 1
    call = frames[2]["result"]
    assert call["isError"] is False
    assert json.loads(call["content"][0]["text"]) == SAMPLE_RESULTS
    assert frames[3]["result"] == {}
    assert session["searcher"].calls == [("python asyncio", 5)]


def test_stdout_carries_only_frames_not_logs(session, quiet_logger):
    run(
        session,
        frame(1, "initialize", {"protocolVersion": PROTOCOL_VERSION}),
        "this is not json",
        notification("notifications/initialized"),
        "",
        frame(2, "no/such/method"),
        frame(3, "tools/call", {"name": "search", "arguments": {}}),
    )
    stdout_text = session["stdout"].getvalue()
    frames = parse_frames(stdout_text)
    assert [payload["id"] for payload in frames] == [1, None, 2, 3]
    assert frames[1]["error"]["code"] == -32603, "the bad line is a parse error with id null"
    assert frames[2]["error"]["code"] == -32601
    assert frames[3]["error"]["code"] == -32602
    # Nothing that is not a frame ever reached stdout.
    assert all("initialize" not in line or '"result"' in line for line in stdout_text.splitlines())
    assert quiet_logger.handlers  # the logs went to the logger, not to stdout


def test_notifications_produce_no_stdout_during_a_session(session):
    run(session, notification("notifications/initialized"), notification("notifications/cancelled"), "")
    assert session["stdout"].getvalue() == ""


def test_server_keeps_serving_after_an_operational_error(session):
    session["searcher"].error = ConnectionRefusedError("CDP endpoint refused the connection")
    frames = run(
        session,
        frame(1, "tools/call", {"name": "search", "arguments": {"query": "python asyncio"}}),
        frame(2, "ping"),
    )
    assert frames[0]["result"]["isError"] is True
    assert frames[0]["result"]["content"][0]["text"]
    assert "error" not in frames[0], "an operational failure is a tool result, not a protocol error"
    assert frames[1]["result"] == {}, "the server must stay alive after a failed call"


def test_empty_result_set_is_reported_as_an_empty_array(session):
    session["searcher"].results = []
    frames = run(session, frame(1, "tools/call", {"name": "search", "arguments": {"query": "zzz qqq"}}))
    assert frames[0]["result"]["isError"] is False
    assert json.loads(frames[0]["result"]["content"][0]["text"]) == []


def test_unexpected_backend_crash_becomes_a_tool_error(session):
    class Boom:
        def search(self, query: str, limit: int) -> list[dict]:
            raise KeyError("exploded")

    session["server"].search = Boom()
    frames = run(session, frame(1, "tools/call", {"name": "search", "arguments": {"query": "python"}}))
    assert frames[0]["result"]["isError"] is True
    assert "error" not in frames[0]


def test_build_server_creates_a_google_search_backend(quiet_logger):
    server = build_server(io.StringIO(), io.StringIO(), quiet_logger, None, cdp_url="http://127.0.0.1:9333", timeout=3)
    backend = server.search
    assert type(backend).__name__ == "GoogleSearch"
    assert backend.cdp_url == "http://127.0.0.1:9333"
    assert backend.timeout == 3.0


def test_build_server_wires_an_injected_connect_callable(quiet_logger):
    connect = RecordingConnect(raises=OSError("refused"))
    server = build_server(io.StringIO(), io.StringIO(), quiet_logger, None, cdp_url="http://127.0.0.1:9333", connect=connect)
    frames = parse_frames_after(server, frame(1, "tools/call", {"name": "search", "arguments": {"query": "python asyncio"}}))
    assert frames[0]["result"]["isError"] is True
    assert "CDP" in frames[0]["result"]["content"][0]["text"]
    assert connect.calls, "the injected connect callable must be used"


def parse_frames_after(server, *lines: str) -> list[dict]:
    for line in lines:
        server.stdin.write(line + "\n")
    server.stdin.seek(0)
    server.run()
    return parse_frames(server.stdout.getvalue())


def test_main_returns_zero_and_keeps_stdout_clean(monkeypatch, quiet_logger):
    """``server.main`` over StringIO streams: frames on stdout, logs on stderr."""
    stdin = io.StringIO(
        frame(1, "initialize", {"protocolVersion": PROTOCOL_VERSION})
        + "\n"
        + notification("notifications/initialized")
        + "\n"
        + frame(2, "tools/list")
        + "\n"
    )
    stdout, stderr = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    import logging

    import mcp_google_search.server as server_module

    logger = server_module.build_logger("DEBUG", stream=stderr)
    try:
        assert main(["--cdp-url", "http://127.0.0.1:9333", "--timeout", "2"]) == 0
    finally:
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)
    frames = parse_frames(stdout.getvalue())
    assert [payload["id"] for payload in frames] == [1, 2]
    assert stderr.getvalue(), "diagnostics must land on stderr"


# ---------------------------------------------------------------------------
# subprocess level
# ---------------------------------------------------------------------------
BASE_ENV = {
    **os.environ,
    "GOOGLE_SEARCH_LOG_LEVEL": "DEBUG",
    "GOOGLE_SEARCH_CDP_URL": "http://127.0.0.1:9",  # discard port: instant refusal
    "PYTHONPATH": str(REPO_ROOT),
}


def run_subprocess(lines: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    """Run ``python -m mcp_google_search`` with ``lines`` on stdin."""
    command = [
        sys.executable,
        "-m",
        "mcp_google_search",
        "--cdp-url",
        "http://127.0.0.1:9",
        "--timeout",
        "3",
    ]
    return subprocess.run(
        command,
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=BASE_ENV,
        timeout=timeout,
    )


def test_subprocess_stdout_is_pure_jsonrpc_and_stderr_holds_the_logs():
    completed = run_subprocess(
        [
            frame(1, "initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}}),
            notification("notifications/initialized"),
            "",
            frame(2, "tools/list"),
            frame(3, "ping"),
        ]
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    frames = parse_frames(completed.stdout)
    assert [payload["id"] for payload in frames] == [1, 2, 3]
    assert frames[0]["result"]["serverInfo"]["name"] == SERVER_NAME
    assert frames[0]["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert len(frames[1]["result"]["tools"]) == 1
    assert frames[2]["result"] == {}
    assert completed.stderr.strip(), "logs must be written to stderr"
    assert "server.starting" in completed.stderr
    assert "server.stopped" in completed.stderr
    assert "Traceback" not in completed.stderr


def test_subprocess_reports_a_bad_line_and_survives():
    completed = run_subprocess(
        [
            "definitely not json",
            frame(1, "initialize", {"protocolVersion": PROTOCOL_VERSION}),
            "",
            "   ",
            frame(2, "ping"),
        ]
    )
    frames = parse_frames(completed.stdout)
    assert [payload["id"] for payload in frames] == [None, 1, 2]
    assert frames[0]["error"]["code"] == -32603
    assert frames[1]["result"]["serverInfo"]["name"] == SERVER_NAME
    assert frames[2]["result"] == {}


def test_subprocess_search_failure_is_a_tool_error_and_stdout_stays_clean():
    completed = run_subprocess(
        [
            frame(1, "initialize", {"protocolVersion": PROTOCOL_VERSION}),
            frame(2, "tools/call", {"name": "search", "arguments": {"query": "python asyncio", "limit": 5}}),
            frame(3, "ping"),
        ]
    )
    frames = parse_frames(completed.stdout)
    assert [payload["id"] for payload in frames] == [1, 2, 3]
    call = frames[1]["result"]
    assert call["isError"] is True, "a dead CDP endpoint must surface as a tool error"
    assert "error" not in frames[1]
    message = call["content"][0]["text"]
    assert "CDP" in message
    assert frames[2]["result"] == {}, "the server must still answer after a failed search"
    assert completed.stderr.strip()


def test_subprocess_invalid_arguments_are_a_protocol_error():
    completed = run_subprocess([frame(1, "tools/call", {"name": "search", "arguments": {"limit": 50}})])
    frames = parse_frames(completed.stdout)
    assert frames[0]["error"]["code"] == -32602
    assert "query" in frames[0]["error"]["message"]


def test_subprocess_never_prints_the_query_to_stdout():
    completed = run_subprocess([frame(1, "tools/call", {"name": "search", "arguments": {"query": "zucchini quantum lattice"}})])
    assert "zucchini" not in completed.stdout
    assert "zucchini" not in completed.stderr


def test_module_is_runnable_as_a_package():
    """``python -m mcp_google_search`` must start, i.e. ``__main__`` wires ``main``."""
    source = (REPO_ROOT / "mcp_google_search" / "__main__.py").read_text(encoding="utf-8")
    assert "from .server import main" in source


def test_main_fixture_is_a_complete_document():
    text = read_fixture("serp_modern.html").lower()
    assert "<!doctype html>" in text
    assert "</html>" in text
