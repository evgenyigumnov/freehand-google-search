"""Argument validation and limits for the ``search`` tool (CONTRACT.md section 5).

Validation is pure and side-effect free: it runs before any browser work and
raises :class:`~mcp_google_search.errors.ValidationError` (a JSON-RPC
``-32602`` protocol error) for anything the client got wrong.

Messages name the offending field and, where useful, its value, but never echo
user supplied query text.
"""

from __future__ import annotations

from typing import Any, Mapping

from .errors import UnknownToolError, ValidationError

__all__ = [
    "TOOL_NAME",
    "DEFAULT_LIMIT",
    "MIN_LIMIT",
    "MAX_LIMIT",
    "MAX_QUERY_LENGTH",
    "ALLOWED_ARGUMENTS",
    "validate_tool_name",
    "validate_search_arguments",
]

#: Name of the single tool exposed by this server.
TOOL_NAME = "search"
#: Default number of organic results returned when the client omits ``limit``.
DEFAULT_LIMIT = 10
MIN_LIMIT = 1
MAX_LIMIT = 20
MAX_QUERY_LENGTH = 1000
#: The tool schema declares ``additionalProperties: false``.
ALLOWED_ARGUMENTS = frozenset({"query", "limit"})


def validate_tool_name(name: Any) -> str:
    """Return ``name`` if it is the known tool, else raise :class:`UnknownToolError`.

    The error message mentions the tool name so the client can see the typo.
    """
    if not isinstance(name, str) or not name:
        raise UnknownToolError(name if isinstance(name, str) else repr(name))
    if name != TOOL_NAME:
        raise UnknownToolError(name)
    return name


def _validate_limit(value: Any) -> int:
    """Coerce and range-check the optional ``limit`` argument."""
    if isinstance(value, bool):  # bool is a subclass of int but not a valid limit
        raise ValidationError(f"Invalid 'limit': expected an integer between {MIN_LIMIT} and {MAX_LIMIT}, got a boolean.")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValidationError(
                f"Invalid 'limit': expected an integer between {MIN_LIMIT} and {MAX_LIMIT}, got {value!r}."
            )
        value = int(value)
    if not isinstance(value, int):
        raise ValidationError(
            f"Invalid 'limit': expected an integer between {MIN_LIMIT} and {MAX_LIMIT}, got {type(value).__name__}."
        )
    if value < MIN_LIMIT or value > MAX_LIMIT:
        raise ValidationError(
            f"Invalid 'limit': {value} is outside the allowed range; 'limit' must be an integer between {MIN_LIMIT} and {MAX_LIMIT}."
        )
    return value


def validate_search_arguments(arguments: Any) -> tuple[str, int]:
    """Validate ``tools/call`` arguments and return ``(query, limit)``.

    Args:
        arguments: The raw ``arguments`` member of a ``tools/call`` request.

    Returns:
        A ``(query, limit)`` tuple where ``query`` is stripped of surrounding
        whitespace and ``limit`` is an ``int`` in ``[1, 20]``.

    Raises:
        ValidationError: For every rule listed in CONTRACT.md section 5.
    """
    if not isinstance(arguments, Mapping):
        raise ValidationError(
            f"Invalid 'arguments': expected an object with a 'query' string, got {type(arguments).__name__}."
        )

    unknown = sorted(str(key) for key in arguments if key not in ALLOWED_ARGUMENTS)
    if unknown:
        raise ValidationError(
            f"Unknown argument(s): {', '.join(unknown)}. Only 'query' and 'limit' are accepted."
        )

    if "query" not in arguments:
        raise ValidationError("Missing required argument 'query': it must be a non-empty search string.")

    raw_query = arguments["query"]
    if not isinstance(raw_query, str):
        raise ValidationError(
            f"Invalid 'query': expected a string, got {type(raw_query).__name__}."
        )

    query = raw_query.strip()
    if not query:
        raise ValidationError("'query' must be a non-empty string; it was empty or whitespace only.")
    if len(query) > MAX_QUERY_LENGTH:
        raise ValidationError(
            f"Invalid 'query': {len(query)} characters is longer than the maximum of {MAX_QUERY_LENGTH} characters."
        )

    limit = arguments.get("limit", DEFAULT_LIMIT)
    if limit is None and "limit" in arguments:
        limit = DEFAULT_LIMIT
    limit = _validate_limit(limit)
    return query, limit
