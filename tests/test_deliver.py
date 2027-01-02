"""Delivery through gmail-docs-mcp (plan Phase 9), against a fake server over stdio."""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
from pathlib import Path

import anyio
import pytest

import pulse.deliver as deliver_module
from pulse.config import McpConfig
from pulse.deliver import (
    DeliveryError,
    DeliveryRecord,
    ForbiddenToolError,
    Session,
    check,
    deliver,
    describe_flag,
    draft_body,
    google_files,
    section_text,
)
from pulse.weeks import Week

FAKE = Path(__file__).with_name("fake_mcp_server.py")
WEEK = Week.parse("2026-W51")
DOC = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd/edit"
PULSE = (
    "Groww Review Pulse — Week of 14 Dec 2026 (2026-W51)\n"
    "Reviews this week: 724 (avg ★4.5, −7% vs last week)\n\n"
    "Top themes\n1. Withdrawals and payments — 57 reviews (27%), rising +50%\n"
)


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(deliver_module, "RETRY_BASE_SECONDS", 0.01)


@pytest.fixture
def server(tmp_path):
    """Builds a config for the fake server; ``calls()`` reads what it recorded."""
    token = tmp_path / "token.json"
    token.write_text("{}", encoding="utf-8")
    log = tmp_path / "calls.jsonl"

    class Fake:
        def __init__(self):
            self.log = log
            self.token = token

        def config(self, start=10, call=5, tools=None, **fake_env) -> McpConfig:
            env = {
                "GOOGLE_TOKEN_FILE": str(token),
                "FAKE_MCP_LOG": str(log),
                **{f"FAKE_MCP_{k.upper()}": v for k, v in fake_env.items()},
            }
            data = {
                "server": {
                    "command": sys.executable,
                    "args": [str(FAKE)],
                    "env": env,
                    "start_timeout_seconds": start,
                    "call_timeout_seconds": call,
                },
                "tools": tools
                or {"docs_append": "append_to_google_doc", "create_draft": "create_gmail_draft"},
                "docs": {"document_id": DOC},
                "gmail": {"to": ["pulse-team@example.com"], "html": False},
            }
            return McpConfig.model_validate(data)

        def calls(self, tool=None):
            if not log.exists():
                return []
            rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            return [r for r in rows if tool is None or r["tool"] == tool]

    return Fake()


def script(**tools) -> str:
    return json.dumps(tools)


def run(config, record=None, env=None, **kwargs):
    saved = []
    result = deliver(
        config,
        WEEK,
        PULSE,
        ["quote_review:regulator", "spike:2026-12-17"],
        record,
        on_record=lambda r: saved.append(r.to_dict()),
        env=env or {},
        **kwargs,
    )
    return result, saved


# ---------------------------------------------------------------- the happy path


def test_one_append_and_one_draft(server):
    result, saved = run(server.config())
    assert result.status == "DELIVERED" and result.steps == ["appended", "drafted"]
    appends, drafts = server.calls("append_to_google_doc"), server.calls("create_gmail_draft")
    assert len(appends) == 1 and len(drafts) == 1 and not server.calls("send_email")
    text = appends[0]["arguments"]["text"]
    assert text.startswith(
        "\n" + "─" * 40 + "\nGroww Review Pulse — 2026-W51 (week of 14 Dec 2026)\n"
    )
    assert "Reviews this week: 724" in text and "Week of 14 Dec 2026 (2026-W51)" not in text
    draft = drafts[0]["arguments"]
    assert draft["to"] == ["pulse-team@example.com"] and draft["html"] is False
    assert draft["subject"] == "Groww Review Pulse — Week of 14 Dec 2026"
    assert DOC in draft["body"] and "Please check before sending:" in draft["body"]
    assert "a quote mentions a regulator" in draft["body"]
    assert result.record.draft_id == "r-draft-1" and result.record.characters_appended == len(text)
    # The record is saved right after the append, and again after the draft.
    assert saved[0]["appended_at"] and saved[0]["draft_id"] is None
    assert saved[1]["draft_id"] == "r-draft-1"


def test_a_rerun_skips_both_steps(server):
    first, _ = run(server.config())
    again, _ = run(server.config(), record=first.record)
    assert again.steps == ["append_skipped", "draft_skipped"]
    assert len(server.calls()) == 2


def test_force_append_labels_the_section_revised(server):
    first, _ = run(server.config())
    again, _ = run(server.config(), record=first.record, force_append=True, force_draft=True)
    assert again.steps == ["appended_revised", "drafted"]
    appends = server.calls("append_to_google_doc")
    assert len(appends) == 2 and "(revised)" in appends[1]["arguments"]["text"].split("\n")[2]
    draft = server.calls("create_gmail_draft")[1]["arguments"]
    assert draft["subject"].endswith("(revised)") and "revised pulse" in draft["body"]


def test_force_draft_alone_makes_only_a_new_draft(server):
    first, _ = run(server.config())
    again, _ = run(server.config(), record=first.record, force_draft=True)
    assert again.steps == ["append_skipped", "drafted"]
    assert len(server.calls("append_to_google_doc")) == 1
    assert again.record.draft_id == "r-draft-1"  # a new server process counts from 1 again


# ---------------------------------------------------------------- the allowlist


class _NoServer:
    def __init__(self):
        self.calls = []

    async def call_tool(self, *args, **kwargs):
        self.calls.append(args)
        raise AssertionError("must not be reached")


def test_send_email_is_refused_before_any_request(server):
    fake = _NoServer()
    session = Session(fake, server.config())
    for name in ("send_email", "delete_document", "append_to_google_doc_v2"):
        with pytest.raises(ForbiddenToolError):
            anyio.run(lambda n=name: session.call(n, {"to": ["x@example.com"]}, retry=False))
    assert fake.calls == []


def test_a_config_naming_send_email_is_refused_at_preflight(server):
    config = server.config()
    tools = config.tools.model_construct(
        docs_append="append_to_google_doc", create_draft="send_email"
    )
    config = config.model_copy(update={"tools": tools})
    with pytest.raises(ForbiddenToolError):
        run(config)
    assert server.calls() == []  # nothing written, nothing sent


# ---------------------------------------------------------------- pre-flight


def test_missing_tool(server):
    with pytest.raises(DeliveryError, match="no 'create_gmail_draft' tool") as err:
        run(server.config(drop_tool="create_gmail_draft"))
    assert err.value.state == "FAILED_PREFLIGHT" and server.calls() == []


def test_changed_schema(server):
    with pytest.raises(DeliveryError, match=r"no longer takes \['text'\]") as err:
        run(server.config(rename_text="1"))
    assert err.value.state == "FAILED_PREFLIGHT" and server.calls() == []


def test_wrong_server(server):
    with pytest.raises(DeliveryError, match="says it is 'other-server'"):
        run(server.config(name="other-server"))


def test_missing_token_file(server):
    server.token.unlink()
    with pytest.raises(DeliveryError, match="no Google token") as err:
        run(server.config())
    assert err.value.state == "FAILED_PREFLIGHT" and server.calls() == []


def test_check_writes_nothing(server):
    found = check(server.config(), env={})
    assert found.server_name == "gmail-docs"
    assert found.tools == ["append_to_google_doc", "create_gmail_draft", "send_email"]
    assert server.calls() == []


# ---------------------------------------------------------------- server errors


def test_auth_error_stops_without_retry(server):
    config = server.config(
        script=script(append_to_google_doc=["error:Google authentication problem: token revoked"])
    )
    with pytest.raises(DeliveryError, match="gmail-docs-mcp auth") as err:
        run(config)
    assert err.value.state == "FAILED_AUTH" and len(server.calls()) == 1


def test_document_not_found(server):
    config = server.config(
        script=script(append_to_google_doc=["error:Google API error 404: not found"])
    )
    with pytest.raises(DeliveryError, match="PULSE_GOOGLE_DOC_ID") as err:
        run(config)
    assert err.value.state == "FAILED_DOCS" and len(server.calls()) == 1


def test_rate_limit_succeeds_on_retry(server):
    config = server.config(
        script=script(append_to_google_doc=["error:Google API error 429: slow down", "ok"])
    )
    result, _ = run(config)
    assert result.status == "DELIVERED" and len(server.calls("append_to_google_doc")) == 2


def test_server_errors_give_up_after_three_retries(server):
    config = server.config(script=script(append_to_google_doc=["error:Google API error 503: down"]))
    with pytest.raises(DeliveryError, match="after 4 tries") as err:
        run(config)
    assert err.value.state == "FAILED_DOCS" and len(server.calls("append_to_google_doc")) == 4


def test_timeout_after_the_append_is_doc_uncertain(server):
    config = server.config(call=1, script=script(append_to_google_doc=["ok_then_hang"]))
    saved = []
    with pytest.raises(DeliveryError, match="may be in the document") as err:
        deliver(config, WEEK, PULSE, [], on_record=saved.append, env={})
    assert err.value.state == "DOC_UNCERTAIN"
    assert len(server.calls("append_to_google_doc")) == 1  # never retried
    assert server.calls("create_gmail_draft") == [] and saved == []


def test_gmail_failing_after_docs_is_partial_then_resumes(server):
    config = server.config(script=script(create_gmail_draft=["error:Google API error 400: bad"]))
    result, saved = run(config)
    assert result.status == "PARTIAL" and "400" in result.error
    assert result.record.appended_at and result.record.draft_id is None
    assert saved and saved[-1]["appended_at"]
    resumed, _ = run(server.config(), record=DeliveryRecord.from_dict(saved[-1]))
    assert resumed.status == "DELIVERED" and resumed.steps == ["append_skipped", "drafted"]
    assert len(server.calls("append_to_google_doc")) == 1


def test_errors_are_logged_without_content(server, caplog):
    config = server.config(script=script(create_gmail_draft=["error:Invalid email address: x"]))
    run(config)
    messages = [r for r in caplog.records if r.getMessage() == "mcp tool error"]
    assert messages and all("Reviews this week" not in json.dumps(r.fields) for r in messages)


# ---------------------------------------------------------------- start-up


def test_server_that_wont_start(server):
    with pytest.raises(DeliveryError) as err:
        run(server.config(exit="3"))
    assert err.value.state == "FAILED_STARTUP"


def test_server_that_starts_too_slowly(server):
    with pytest.raises(DeliveryError, match="didn't answer within 1 s") as err:
        run(server.config(start=1, start_delay="4"))
    assert err.value.state == "FAILED_STARTUP" and server.calls() == []


def test_missing_command(server, tmp_path):
    config = server.config()
    config = config.model_copy(
        update={"server": config.server.model_copy(update={"command": str(tmp_path / "nope")})}
    )
    with pytest.raises(DeliveryError, match="doesn't exist") as err:
        run(config)
    assert err.value.state == "FAILED_STARTUP"


def test_the_server_gets_no_other_secrets(server, tmp_path, monkeypatch):
    env_log = tmp_path / "env.json"
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("DATABASE_URL", "postgres://db.example.com/pulse")
    run(server.config(env_log=str(env_log)))
    names = set(json.loads(env_log.read_text()))
    assert "GEMINI_API_KEY" not in names and "DATABASE_URL" not in names
    assert "GOOGLE_TOKEN_FILE" in names


# ---------------------------------------------------------------- Google files from the environment


def test_token_json_is_written_privately_and_removed(server):
    server.token.unlink()
    env = {"GOOGLE_TOKEN_JSON": '{"token": "t"}', "GOOGLE_CREDENTIALS_JSON": '{"installed": {}}'}
    with google_files({"GOOGLE_TOKEN_FILE": "~/unused.json"}, env) as files:
        token = Path(files["GOOGLE_TOKEN_FILE"])
        assert token.read_text() == '{"token": "t"}'
        assert stat.S_IMODE(token.stat().st_mode) == 0o600
        assert stat.S_IMODE(token.parent.stat().st_mode) == 0o700
        assert Path(files["GOOGLE_CLIENT_SECRETS_FILE"]).exists()
    assert not token.exists() and not token.parent.exists()
    result, _ = run(server.config(), env=env)  # delivers with the token from the environment
    assert result.status == "DELIVERED"


def test_bad_token_json_is_refused_without_showing_it():
    bad = {"GOOGLE_TOKEN_JSON": "secret-value-{"}
    with (
        pytest.raises(DeliveryError, match="GOOGLE_TOKEN_JSON is set but isn't valid JSON") as err,
        google_files({}, bad),
    ):
        pass
    assert "secret-value" not in str(err.value)


def test_config_paths_are_expanded():
    with google_files({"GOOGLE_TOKEN_FILE": "~/t.json"}, {}) as files:
        assert files["GOOGLE_TOKEN_FILE"] == os.path.expanduser("~/t.json")


# ---------------------------------------------------------------- text


def test_section_and_draft_text():
    section = section_text(WEEK, PULSE, revised=True)
    assert "Groww Review Pulse — 2026-W51 (week of 14 Dec 2026) (revised)" in section
    body = draft_body(PULSE, DOC, ["action_review:2:guarantee", "lightly_masked"])
    assert "action idea 2 says “guarantee”" in body and "masked swear words" in body
    assert body.rstrip().endswith("nothing has been sent.")
    assert describe_flag("themes_overlap:payments+adding_funds") == (
        "two themes overlap (payments and adding_funds)"
    )


def test_delivery_logs_hold_no_pulse_text(server, caplog):
    caplog.set_level(logging.DEBUG)
    run(server.config())
    assert all("Withdrawals and payments" not in r.getMessage() for r in caplog.records)
