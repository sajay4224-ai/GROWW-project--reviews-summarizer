"""Config loading and validation (EC-OPS-06, EC-RK-07, EC-MCP-10, EC-MCP-14, EC-LLM-11)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from pulse.config import (
    ConfigError,
    load_mcp_config,
    load_settings,
    load_taxonomy,
)

VALID_MCP = {
    "server": {
        "command": "~/tools/MCP-server/.venv/bin/gmail-docs-mcp",
        "args": [],
        "env": {"GOOGLE_TOKEN_FILE": "~/.config/gmail-docs-mcp/token.json"},
        "start_timeout_seconds": 20,
        "call_timeout_seconds": 60,
    },
    "tools": {"docs_append": "append_to_google_doc", "create_draft": "create_gmail_draft"},
    "docs": {"document_id": "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOp/edit"},
    "gmail": {"to": ["pulse-team@example.com"], "html": False},
}


def _settings_data(config_dir: Path) -> dict:
    return yaml.safe_load((config_dir / "settings.yaml").read_text(encoding="utf-8"))


def _write_yaml(tmp_path: Path, name: str, data: dict) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _error(loader, path: Path) -> str:
    with pytest.raises(ConfigError) as info:
        loader(path)
    return str(info.value)


# ---------------------------------------------------------------- settings.yaml


def test_repository_settings_load(config_dir: Path) -> None:
    settings = load_settings(config_dir / "settings.yaml")
    assert 8 <= settings.window.weeks <= 12
    assert settings.pulse.max_words == 250
    assert settings.llm.free_tier is False
    assert settings.themes.max_themes == 5


def test_ec_ops_06_invalid_yaml_reports_file_and_line(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("window:\n  weeks: [12\n", encoding="utf-8")
    message = _error(load_settings, path)
    assert "settings.yaml: invalid YAML at line" in message


def test_ec_ops_06_missing_file(tmp_path: Path) -> None:
    assert "file not found" in _error(load_settings, tmp_path / "settings.yaml")


def test_ec_ops_06_missing_key_is_named(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    del data["pulse"]["max_words"]
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "settings.yaml: pulse.max_words: required key is missing" in message


def test_ec_ops_06_wrong_type_is_named(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["window"]["weeks"] = "twelve"
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "settings.yaml: window.weeks:" in message


def test_ec_ops_06_unknown_key_is_rejected(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["ranking"]["rise_bost"] = 0.5  # typo
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "ranking.rise_bost: unknown key" in message


@pytest.mark.parametrize("weeks", [7, 13])
def test_window_must_be_8_to_12_weeks(config_dir: Path, tmp_path: Path, weeks: int) -> None:
    data = _settings_data(config_dir)
    data["window"]["weeks"] = weeks
    assert "window.weeks" in _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))


def test_ec_rk_07_negative_ranking_weight_rejected(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["ranking"]["rise_boost"] = -1
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "ranking.rise_boost" in message


def test_pulse_word_limit_cannot_exceed_250(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["pulse"]["max_words"] = 300
    assert "pulse.max_words" in _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))


def test_target_words_within_max(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["pulse"]["target_words"] = 260
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "target_words must not be greater than max_words" in message


def test_max_themes_cannot_exceed_5(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["themes"]["max_themes"] = 6
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "themes.max_themes" in message


def test_ec_llm_11_free_tier_is_refused(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["llm"]["free_tier"] = True
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "llm.free_tier" in message
    assert "EC-LLM-11" in message


def test_unknown_llm_backend_rejected(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["llm"]["backend"] = "openai"
    assert "llm.backend" in _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))


def test_required_column_alias_missing(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["ingestion"]["column_aliases"]["rating"] = []
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "ingestion.column_aliases" in message
    assert "rating" in message


def test_unknown_review_field_alias_rejected(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["ingestion"]["column_aliases"]["author_name"] = ["Reviewer Name"]
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "author_name" in message


def test_keeping_raw_files_needs_an_archive(config_dir: Path, tmp_path: Path) -> None:
    data = _settings_data(config_dir)
    data["ingestion"]["delete_raw_after_ingest"] = False
    data["ingestion"]["archive_dir"] = None
    message = _error(load_settings, _write_yaml(tmp_path, "settings.yaml", data))
    assert "archive_dir is required" in message


# ---------------------------------------------------------------- themes.json


def test_repository_taxonomy_loads(config_dir: Path) -> None:
    taxonomy = load_taxonomy(config_dir / "themes.json")
    assert taxonomy.version == 0
    assert taxonomy.themes == []


def _theme(theme_id: str) -> dict:
    return {"id": theme_id, "name": theme_id.title(), "description": "A theme."}


def _write_json(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "themes.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_taxonomy_more_than_5_themes_rejected(tmp_path: Path) -> None:
    data = {"version": 1, "pinned": False, "themes": [_theme(f"theme_{i}") for i in range(6)]}
    assert "themes.json: themes:" in _error(load_taxonomy, _write_json(tmp_path, data))


def test_taxonomy_duplicate_ids_rejected(tmp_path: Path) -> None:
    data = {"version": 1, "pinned": False, "themes": [_theme("kyc"), _theme("kyc")]}
    assert "duplicate theme ids" in _error(load_taxonomy, _write_json(tmp_path, data))


def test_pinned_taxonomy_needs_themes(tmp_path: Path) -> None:
    data = {"version": 1, "pinned": True, "themes": []}
    assert "pinned taxonomy" in _error(load_taxonomy, _write_json(tmp_path, data))


def test_invalid_json_reports_line(tmp_path: Path) -> None:
    path = tmp_path / "themes.json"
    path.write_text('{"version": 1,\n "pinned": }', encoding="utf-8")
    assert "invalid JSON at line 2" in _error(load_taxonomy, path)


# ---------------------------------------------------------------- mcp.yaml


def test_valid_mcp_config_loads(tmp_path: Path) -> None:
    mcp = load_mcp_config(_write_yaml(tmp_path, "mcp.yaml", VALID_MCP))
    assert mcp.tools.allowlist() == {"append_to_google_doc", "create_gmail_draft"}
    assert mcp.server.command_path().is_absolute()


def test_repository_mcp_template_cannot_be_used_until_filled_in(config_dir: Path) -> None:
    # The committed template has no document or recipient yet; it must fail, naming both.
    message = _error(load_mcp_config, config_dir / "mcp.yaml")
    assert "mcp.yaml: docs.document_id:" in message
    assert "mcp.yaml: gmail.to:" in message


def test_doc_and_recipient_come_from_environment(config_dir: Path) -> None:
    env = {
        "PULSE_GOOGLE_DOC_ID": "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdEFG/edit",
        "PULSE_RECIPIENT_EMAIL": "pulse-team@example.com, lead@example.com",
    }
    mcp = load_mcp_config(config_dir / "mcp.yaml", env=env)
    assert mcp.docs.document_id == env["PULSE_GOOGLE_DOC_ID"]
    assert mcp.gmail.to == ["pulse-team@example.com", "lead@example.com"]


def test_bad_recipient_from_environment_is_rejected(config_dir: Path) -> None:
    env = {
        "PULSE_GOOGLE_DOC_ID": "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdEFG",
        "PULSE_RECIPIENT_EMAIL": "not-an-address",
    }
    with pytest.raises(ConfigError, match="gmail.to"):
        load_mcp_config(config_dir / "mcp.yaml", env=env)


def _mcp_with(**changes) -> dict:
    data = json.loads(json.dumps(VALID_MCP))
    for dotted, value in changes.items():
        section, key = dotted.split("__")
        data[section][key] = value
    return data


def test_ec_mcp_10_invalid_recipient_rejected(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(gmail__to=["not-an-email"]))
    assert "gmail.to: Value error, invalid email addresses" in _error(load_mcp_config, path)


def test_ec_mcp_10_empty_recipient_list_rejected(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(gmail__to=[]))
    assert "gmail.to" in _error(load_mcp_config, path)


@pytest.mark.parametrize("field", ["docs_append", "create_draft"])
def test_ec_mcp_14_send_email_can_never_be_allowlisted(tmp_path: Path, field: str) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(**{f"tools__{field}": "send_email"}))
    assert "must never be allowlisted: ['send_email']" in _error(load_mcp_config, path)


def test_same_tool_twice_rejected(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(tools__create_draft="append_to_google_doc"))
    assert "must be different tools" in _error(load_mcp_config, path)


def test_bad_document_id_rejected(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(docs__document_id="my doc"))
    assert "docs.document_id" in _error(load_mcp_config, path)


def test_bare_document_id_accepted(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(docs__document_id="1AbCdEfGhIjKlMnOp"))
    assert load_mcp_config(path).docs.document_id == "1AbCdEfGhIjKlMnOp"


def test_server_must_be_a_local_command(tmp_path: Path) -> None:
    path = _write_yaml(tmp_path, "mcp.yaml", _mcp_with(server__command="https://mcp.example.com"))
    assert "must be a local command" in _error(load_mcp_config, path)
