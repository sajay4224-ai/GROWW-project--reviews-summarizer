"""Structured logging without PII (EC-PII-11)."""

from __future__ import annotations

import io
import json
import logging

import pytest

from pulse.logs import (
    configure_logging,
    find_pii,
    get_logger,
    redact_pii,
    reset_logging,
    run_context,
)


@pytest.fixture
def log_stream():
    stream = io.StringIO()
    configure_logging(logging.DEBUG, stream=stream)
    yield stream
    reset_logging()


def _lines(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("contact me at someone.name@gmail.com", "email"),
        ("call +91 98765 43210 please", "phone"),
        ("my number 9876543210", "phone"),
        ("PAN ABCDE1234F", "pan"),
        ("account 1234 5678 9012", "long_number"),
        ("pay to rahul@okhdfcbank", "upi_id"),
        ("see https://bit.ly/abc123", "url"),
    ],
)
def test_find_pii_detects_common_patterns(text: str, kind: str) -> None:
    assert kind in find_pii(text)


@pytest.mark.parametrize(
    "text",
    [
        "processed 1,00,000 rows",
        "app version 7.45.2",
        "week 2027-W01 done in 12.5 s",
        "review_id 3f2a9c",
        "rating 4 of 5",
    ],
)
def test_find_pii_leaves_ordinary_log_text_alone(text: str) -> None:
    assert find_pii(text) == []


def test_redact_pii() -> None:
    assert redact_pii("mail a.b@gmail.com now") == "mail [redacted] now"


def test_json_lines_with_run_id(log_stream: io.StringIO) -> None:
    log = get_logger("pulse.test")
    with run_context("run-123"):
        log.info("ingested %d rows", 42, extra={"fields": {"kept": 40}})
    entry = _lines(log_stream)[-1]
    assert entry["run_id"] == "run-123"
    assert entry["message"] == "ingested 42 rows"
    assert entry["fields"] == {"kept": 40}
    assert entry["level"] == "INFO"


def test_get_logger_is_under_pulse() -> None:
    assert get_logger("ingest").name == "pulse.ingest"
    assert get_logger("pulse.ingest").name == "pulse.ingest"


@pytest.mark.allow_pii_in_logs
def test_ec_pii_11_output_redacts_a_planted_email(log_stream: io.StringIO) -> None:
    get_logger("pulse.test").warning("bad row from %s", "someone@gmail.com")
    get_logger("pulse.test").warning("row", extra={"fields": {"note": "call 9876543210"}})
    output = log_stream.getvalue()
    assert "someone@gmail.com" not in output
    assert "9876543210" not in output
    assert output.count("[redacted]") == 2


@pytest.mark.allow_pii_in_logs
def test_ec_pii_11_shared_fixture_would_catch_the_leak(
    log_stream: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    # The autouse fixture in conftest.py inspects caplog the same way. This test is
    # marked so the planted leak doesn't fail it, and checks that the leak stays
    # visible to that check even while the redacting JSON handler is installed.
    get_logger("pulse.test").error("failed for someone@gmail.com")
    assert "someone@gmail.com" not in log_stream.getvalue()
    leaked = [r for r in caplog.records if find_pii(r.getMessage())]
    assert leaked, "the shared fixture relies on raw records keeping the PII visible"


def test_exception_logs_only_the_type(log_stream: io.StringIO) -> None:
    try:
        raise ValueError("review text could be in here")
    except ValueError:
        get_logger("pulse.test").exception("step failed")
    entry = _lines(log_stream)[-1]
    assert entry["exception"] == "ValueError"
    assert "review text" not in log_stream.getvalue()
