"""The API functions behind the front end (pulse/web.py)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

import pytest

from pulse.web import MAX_UPLOAD_BYTES, check_secret, handle_upload, latest_pulse, trigger_run

SECRET = "test-trigger-secret-value"
HEADER = f"Bearer {SECRET}"
CSV = (
    "Review Link,Star Rating,Review Text,Review Submit Date and Time\n"
    "gp:1,1,My withdrawal is stuck for five days and support never replies,2026-12-14T10:00:00Z\n"
    "gp:2,5,Very easy to start a SIP and track mutual funds,2026-12-15T10:00:00Z\n"
    "gp:3,4,bahut achcha app hai,2026-12-15T11:00:00Z\n"
)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {"PULSE_TRIGGER_SECRET": SECRET, "DATABASE_URL": f"sqlite:///{tmp_path / 's.sqlite'}"}


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer wrong", SECRET + "x"])
def test_ec_ver_04_wrong_secret_is_refused(env, header) -> None:
    assert check_secret(header, env).status == 401
    assert trigger_run(header, env).status == 401
    assert handle_upload("a.csv", CSV.encode(), header, env).status == 401


def test_no_secret_configured_turns_actions_off() -> None:
    reply = check_secret(HEADER, {})
    assert reply.status == 503 and "PULSE_TRIGGER_SECRET" in reply.body["error"]


def test_right_secret_passes(env) -> None:
    assert check_secret(HEADER, env) is None
    assert check_secret(SECRET, env) is None  # without the Bearer prefix too


def test_upload_ingests_english_reviews_into_store(env) -> None:
    reply = handle_upload("export.csv", CSV.encode(), HEADER, env)
    assert reply.status == 200, reply.body
    assert reply.body["ingestion"]["rows_kept"] == 2
    assert reply.body["ingestion"]["skipped"]["other_language"] == 1
    assert reply.body["store"]["inserted"] == 2
    assert reply.body["reviews_stored"] == 2
    assert "withdrawal" not in json.dumps(reply.body)  # no review text goes back


def test_upload_twice_is_unchanged(env) -> None:
    handle_upload("export.csv", CSV.encode(), HEADER, env)
    again = handle_upload("export.csv", CSV.encode(), HEADER, env)
    assert again.body["store"]["unchanged"] == 2 and again.body["reviews_stored"] == 2


@pytest.mark.parametrize(
    ("name", "data", "status"),
    [
        ("notes.txt", b"x", 400),
        ("e.csv", b"", 400),
        ("e.csv", b"x" * (MAX_UPLOAD_BYTES + 1), 413),
        ("e.csv", b"just,one,header\n1,2,3\n", 422),
    ],
)
def test_bad_uploads_are_refused(env, name, data, status) -> None:
    assert handle_upload(name, data, HEADER, env).status == status


def test_ec_ver_06_vercel_without_database_is_refused(env) -> None:
    vercel = {"PULSE_TRIGGER_SECRET": SECRET, "VERCEL": "1"}
    reply = handle_upload("export.csv", CSV.encode(), HEADER, vercel)
    assert reply.status == 503 and "DATABASE_URL" in reply.body["error"]


def test_latest_pulse_and_run_are_not_built_yet(env) -> None:
    assert latest_pulse(env).status == 404
    assert trigger_run(HEADER, env).status == 501


def test_api_function_serves_http(env, monkeypatch) -> None:
    import importlib.util

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    path = Path(__file__).resolve().parent.parent / "api" / "upload.py"
    spec = importlib.util.spec_from_file_location("api_upload", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    server = HTTPServer(("127.0.0.1", 0), module.handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/upload"
        request = urllib.request.Request(
            url,
            data=CSV.encode(),
            method="POST",
            headers={"Authorization": HEADER, "X-Filename": "export.csv"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as response:
            body = json.loads(response.read())
        assert body["store"]["inserted"] == 2
        request = urllib.request.Request(
            url, data=b"x", method="POST", headers={"X-Filename": "export.csv"}
        )
        with pytest.raises(urllib.error.HTTPError) as info:
            opener.open(request, timeout=10)
        assert info.value.code == 401
    finally:
        server.shutdown()
