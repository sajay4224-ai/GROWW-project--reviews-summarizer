"""Shared test setup.

Every test's log output is checked for PII patterns (EC-PII-11). A test that
logs PII on purpose must be marked ``@pytest.mark.allow_pii_in_logs``.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from pulse.logs import find_pii

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"


@pytest.fixture(autouse=True)
def no_pii_in_logs(request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    yield
    if request.node.get_closest_marker("allow_pii_in_logs"):
        return
    leaks = []
    # After the test, caplog.records only holds the teardown phase; read setup and call.
    records = caplog.get_records("setup") + caplog.get_records("call")
    for record in records:
        found = find_pii(record.getMessage())
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            for value in fields.values():
                if isinstance(value, str):
                    found += find_pii(value)
        if found:
            leaks.append(f"{record.name} {record.levelname}: {sorted(set(found))}")
    if leaks:
        pytest.fail("PII-like text found in log output (EC-PII-11):\n" + "\n".join(leaks))


@pytest.fixture
def config_dir() -> Path:
    return CONFIG_DIR
