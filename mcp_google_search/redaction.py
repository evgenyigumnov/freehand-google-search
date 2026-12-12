"""Log redaction helpers (CONTRACT.md section 9).

Everything this server logs goes to stderr and must never contain user data:
no query text, no result titles/snippets/URLs, no cookies and no CDP page or
session identifiers.  :func:`redact` is the safety net applied to any exception
message or page-derived text before it reaches stderr.
"""

from __future__ import annotations

import logging
import re
import threading

__all__ = ["REDACTED", "Redactor", "redact", "add_secret", "clear_secrets", "RedactingFilter"]

#: Replacement text for every redacted occurrence.
REDACTED = "[redacted]"

#: Patterns that identify browser/page/session identifiers even when they were
#: not explicitly registered as secrets.
_IDENTIFIER_PATTERNS = (
    re.compile(r"(?i)\b(devtools/(?:page|browser)/[A-Z0-9]+)"),
    re.compile(r"(?i)\b(session[_-]?id[\"'\s:=]+[A-Za-z0-9_\-]+)"),
    re.compile(r"(?i)\b(page[@\s:=]+[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(?i)\b(ws://[^\s\"']+/[A-Z0-9]{8,})"),
    re.compile(r"(?i)\b(q=[^&\s\"']+)&"),
)


class Redactor:
    """Replaces registered sensitive strings (and identifier patterns) in text.

    Instances are thread-safe; the query and the search URL are registered for
    the duration of a search and cleared afterwards.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: list[str] = []

    def add(self, value: object) -> None:
        """Register a sensitive string (query text, search URL, ...)."""
        if not isinstance(value, str):
            return
        text = value.strip()
        if len(text) < 3:  # too short to be worth matching, too risky to guess
            return
        with self._lock:
            if text not in self._secrets:
                self._secrets.append(text)

    def clear(self) -> None:
        """Forget every registered secret."""
        with self._lock:
            self._secrets.clear()

    @property
    def secrets(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._secrets)

    def redact(self, text: object) -> str:
        """Return ``text`` with every sensitive string replaced by ``[redacted]``."""
        if text is None:
            return ""
        if not isinstance(text, str):
            text = str(text)
        result = text
        with self._lock:
            # Longest first so that a URL is redacted before its query part.
            for secret in sorted(self._secrets, key=len, reverse=True):
                if secret and secret in result:
                    result = result.replace(secret, REDACTED)
        for pattern in _IDENTIFIER_PATTERNS:
            result = pattern.sub(lambda m: REDACTED, result)
        return result


#: Process-wide redactor used by :func:`redact` and by the logging filter.
_DEFAULT_REDACTOR = Redactor()


def redact(text: object) -> str:
    """Redact sensitive strings from ``text`` using the shared redactor."""
    return _DEFAULT_REDACTOR.redact(text)


def add_secret(value: object) -> None:
    """Register a sensitive string with the shared redactor."""
    _DEFAULT_REDACTOR.add(value)


def clear_secrets() -> None:
    """Clear the shared redactor."""
    _DEFAULT_REDACTOR.clear()


class RedactingFilter(logging.Filter):
    """Logging filter that redacts the message and its arguments in place."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {key: redact(value) for key, value in record.args.items()}
                else:
                    record.args = tuple(redact(arg) if isinstance(arg, str) else arg for arg in record.args)
        except Exception:  # pragma: no cover - logging must never break the server
            pass
        return True
