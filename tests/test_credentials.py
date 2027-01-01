"""Gemini credential checks (EC-OPS-07, EC-SEC-04)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulse.credentials import MissingSecretError, load_gemini_credentials

FAKE_KEY = "fake-key-value-1234"


def test_ec_ops_07_missing_developer_key_names_variable() -> None:
    with pytest.raises(MissingSecretError) as info:
        load_gemini_credentials("developer", env={})
    assert "GEMINI_API_KEY" in str(info.value)


def test_blank_developer_key_counts_as_missing() -> None:
    with pytest.raises(MissingSecretError):
        load_gemini_credentials("developer", env={"GEMINI_API_KEY": "   "})


def test_developer_key_found_but_never_shown() -> None:
    creds = load_gemini_credentials("developer", env={"GEMINI_API_KEY": FAKE_KEY})
    assert creds.api_key() == FAKE_KEY
    assert creds.source == "GEMINI_API_KEY"
    assert FAKE_KEY not in repr(creds)
    assert FAKE_KEY not in str(creds)


def test_google_api_key_also_accepted() -> None:
    creds = load_gemini_credentials("developer", env={"GOOGLE_API_KEY": FAKE_KEY})
    assert creds.source == "GOOGLE_API_KEY"


def test_ec_ops_07_vertex_missing_settings_named() -> None:
    with pytest.raises(MissingSecretError) as info:
        load_gemini_credentials("vertex", env={"GOOGLE_CLOUD_PROJECT": "groww-pulse"})
    assert "GOOGLE_CLOUD_LOCATION" in str(info.value)
    assert "GOOGLE_CLOUD_PROJECT" not in str(info.value)


def test_vertex_with_application_default_credentials() -> None:
    env = {"GOOGLE_CLOUD_PROJECT": "groww-pulse", "GOOGLE_CLOUD_LOCATION": "asia-south1"}
    creds = load_gemini_credentials("vertex", env=env)
    assert creds.backend == "vertex"
    assert creds.source == "Application Default Credentials"
    assert creds.api_key() is None


def test_vertex_service_account_file_must_exist(tmp_path: Path) -> None:
    env = {
        "GOOGLE_CLOUD_PROJECT": "groww-pulse",
        "GOOGLE_CLOUD_LOCATION": "asia-south1",
        "GOOGLE_APPLICATION_CREDENTIALS": str(tmp_path / "missing.json"),
    }
    with pytest.raises(MissingSecretError) as info:
        load_gemini_credentials("vertex", env=env)
    assert "does not exist" in str(info.value)
    assert "missing.json" not in str(info.value)


def test_vertex_service_account_file_present(tmp_path: Path) -> None:
    key_file = tmp_path / "sa.json"
    key_file.write_text("{}", encoding="utf-8")
    env = {
        "GOOGLE_CLOUD_PROJECT": "groww-pulse",
        "GOOGLE_CLOUD_LOCATION": "asia-south1",
        "GOOGLE_APPLICATION_CREDENTIALS": str(key_file),
    }
    creds = load_gemini_credentials("vertex", env=env)
    assert "GOOGLE_APPLICATION_CREDENTIALS" in creds.source
