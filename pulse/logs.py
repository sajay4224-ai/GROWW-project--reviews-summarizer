"""Structured JSON logging that never carries personal data (EC-PII-11).

Rules for every module:

- Never log review text, titles, quotes or the pulse itself. Refer to a
  review by its hashed ``review_id`` or a row number.
- Never log secrets.

As a safety net, ``JsonFormatter`` removes common PII patterns from every log
line it writes. Tests use ``find_pii`` (through the shared
fixture in ``tests/conftest.py``) to fail any test whose logs contain PII, so a
mistake is caught in development rather than hidden by the filter.

The full PII scrubber for review text is built in Phase 2 (``pulse/privacy.py``).
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

LOGGER_NAME = "pulse"

_run_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("run_id", default=None)

# Ordered: URLs and UPI IDs before emails, because they overlap.
PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("url", re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)),
    ("upi_id", re.compile(r"\b[\w.\-]{2,}@(?:ok)?[a-z]{2,}\b(?!\.)", re.IGNORECASE)),
    ("email", re.compile(r"\b[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+\b")),
    ("phone", re.compile(r"(?<!\w)(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("long_number", re.compile(r"(?<!\d)\d(?:[\s\-]?\d){8,}(?!\d)")),
)

REDACTED = "[redacted]"


def find_pii(text: str) -> list[str]:
    """Return the names of the PII patterns found in ``text`` (empty if none)."""
    return [name for name, pattern in PII_PATTERNS if pattern.search(text)]


def redact_pii(text: str) -> str:
    """Replace every PII pattern match in ``text`` with ``[redacted]``."""
    for _, pattern in PII_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


class JsonFormatter(logging.Formatter):
    """One JSON object per line: time, level, logger, run_id, message, fields.

    PII patterns are redacted here, in the output only. The log record itself is
    left unchanged, so other handlers (such as the test check) still see the
    original text and can report the leak.
    """

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "run_id": getattr(record, "run_id", None) or _run_id.get(),
            "message": redact_pii(record.getMessage()),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict) and fields:
            entry["fields"] = {
                k: redact_pii(v) if isinstance(v, str) else v for k, v in fields.items()
            }
        if record.exc_info:
            # Exception type only: tracebacks and messages can carry review text.
            entry["exception"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(entry, ensure_ascii=False, default=str)


def reset_logging() -> None:
    """Remove the handler added by ``configure_logging``."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        if getattr(handler, "_pulse_handler", False):
            logger.removeHandler(handler)


def configure_logging(level: int | str = logging.INFO, stream: Any = None) -> logging.Logger:
    """Send the ``pulse`` logger's records to ``stream`` (stderr) as redacted JSON lines."""
    reset_logging()
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler._pulse_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.propagate = True
    return logger


def get_logger(name: str) -> logging.Logger:
    """A child of the ``pulse`` logger, e.g. ``get_logger(__name__)``."""
    if name == LOGGER_NAME or name.startswith(LOGGER_NAME + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


@contextmanager
def run_context(run_id: str) -> Iterator[None]:
    """Tag every log line written inside the block with ``run_id``."""
    token = _run_id.set(run_id)
    try:
        yield
    finally:
        _run_id.reset(token)


def current_run_id() -> str | None:
    return _run_id.get()
