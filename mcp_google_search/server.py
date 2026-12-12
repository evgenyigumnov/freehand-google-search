"""stdio main loop, logging setup and wiring (CONTRACT.md sections 8-9).

stdout carries **only** MCP JSON-RPC frames - not even a stray ``print``.  All
diagnostics go to stderr through a logging handler that is redacted by
:class:`~mcp_google_search.redaction.RedactingFilter`.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Sequence, TextIO

from . import __version__
from .protocol import SERVER_NAME, Server
from .redaction import Redactor, RedactingFilter, add_secret, redact
from .search import resolve_cdp_url, resolve_timeout

__all__ = [
    "LOGGER_NAME",
    "DEFAULT_LOG_LEVEL",
    "LOG_LEVEL_ENV_VAR",
    "build_logger",
    "build_server",
    "main",
    "redact",
    "Redactor",
    "add_secret",
]

#: Name of the package logger.
LOGGER_NAME = "mcp_google_search"
#: Default log level; ``GOOGLE_SEARCH_LOG_LEVEL`` overrides it.
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVEL_ENV_VAR = "GOOGLE_SEARCH_LOG_LEVEL"


def _resolve_level(level: str | int | None) -> int:
    """Map a level name or number onto a :mod:`logging` level."""
    if isinstance(level, int):
        return level
    candidate = (level or os.environ.get(LOG_LEVEL_ENV_VAR) or DEFAULT_LOG_LEVEL).strip().upper()
    return logging.getLevelNamesMapping().get(candidate, logging.INFO)


def build_logger(level: str | int | None = None, stream: TextIO | None = None) -> logging.Logger:
    """Build the stderr logger used by the server.

    The handler is installed on the *package* logger, so it also covers log
    records emitted from submodules, and it redacts every message.  Calling this
    twice replaces the handler rather than duplicating it.
    """
    resolved_level = _resolve_level(level)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(resolved_level)
    logger.propagate = False

    for handler in list(logger.handlers):  # idempotent setup
        logger.removeHandler(handler)

    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    logger.addHandler(handler)
    return logger


def build_server(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    logger: logging.Logger | None = None,
    search: Any = None,
    *,
    cdp_url: str | None = None,
    timeout: float | None = None,
    connect: Any = None,
    version: str = __version__,
) -> Server:
    """Wire a :class:`~mcp_google_search.protocol.Server`.

    When ``search`` is omitted a :class:`~mcp_google_search.search.GoogleSearch`
    is created from the CDP URL and timeout (arguments, then environment, then
    defaults).  Nothing connects to a browser until the first ``tools/call``.
    """
    if search is None:
        from .search import GoogleSearch

        search = GoogleSearch(
            cdp_url=cdp_url if cdp_url is not None else resolve_cdp_url(),
            timeout=resolve_timeout(timeout),
            connect=connect,
            log=logger,
        )
    return Server(stdin, stdout, logger, search, version=version)



def _log_level_from_args(args: Any) -> str | int | None:
    """Extract the ``--log-level`` override (if any) from parsed arguments."""
    return getattr(args, "log_level", None)


def _parse_args(argv: Sequence[str] | None) -> Any:
    """Parse CLI overrides; every option also has an environment equivalent."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="google-search-mcp",
        description=(
            "MCP server exposing a single 'search' tool that searches Google "
            "through an already running Chrome over the DevTools Protocol."
        ),
    )
    parser.add_argument("--cdp-url", default=None, help="CDP endpoint (default: %s)" % "http://127.0.0.1:9222")
    parser.add_argument("--timeout", type=float, default=None, help="Per-search timeout in seconds")
    parser.add_argument(
        "--log-level",
        default=None,
        help="Logging level for stderr (default: %s)" % DEFAULT_LOG_LEVEL,
    )
    parser.add_argument("--version", action="version", version=f"{SERVER_NAME} {__version__}")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``python -m mcp_google_search`` and the console script.

    Returns:
        The process exit code; 0 means the stdio session ended cleanly at EOF.
    """
    args = _parse_args(argv)
    logger = build_logger(_log_level_from_args(args))
    logger.info("server.starting version=%s", __version__)

    search = None
    server: Server | None = None
    try:
        server = build_server(
            stdin=sys.stdin,
            stdout=sys.stdout,
            logger=logger,
            cdp_url=args.cdp_url,
            timeout=args.timeout,
        )
        search = server.search  # noqa: F841 - keeps the backend referenced
        server.run()
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        logger.info("server.interrupted")
        return 130
    except Exception as exc:
        logger.error("server.fatal exception=%s", type(exc).__name__)
        return 1
    finally:
        try:
            if search is not None and hasattr(search, "close"):
                search.close()
        except Exception as exc:  # pragma: no cover - cleanup must not mask errors
            logger.warning("server.cleanup_failed exception=%s", type(exc).__name__)
        # Everything on stderr is flushed; stdout only ever carried frames.
        for handler in logging.getLogger(LOGGER_NAME).handlers:
            handler.flush()
        try:
            sys.stdout.flush()
        except Exception:  # pragma: no cover
            pass
    logger.info("server.stopped")
    return 0
