"""What the Vercel API functions do, as plain functions so they can be tested.

The functions under ``api/`` only translate HTTP to these calls. Three endpoints:

- ``GET  /api/pulse_latest``: the latest weekly pulse and its themes. Public:
  a pulse holds no PII by construction (quotes are scrubbed and checked).
- ``POST /api/upload``: ingest a CSV or JSON review export into the store.
- ``POST /api/run_pulse``: start the weekly run.

Upload and run need ``Authorization: Bearer <PULSE_TRIGGER_SECRET>`` (EC-VER-04,
EC-VER-05). The secret is typed into the page by a team member and is never
part of the front end's code.
"""

from __future__ import annotations

import hmac
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from pulse.config import load_settings
from pulse.ingest import IngestError, ingest_and_dispose
from pulse.logs import get_logger
from pulse.store import ReviewStore, StoreError, database_url

log = get_logger(__name__)

SECRET_ENV = "PULSE_TRIGGER_SECRET"  # noqa: S105 - the variable name, not a secret
MAX_UPLOAD_BYTES = 4 * 1024 * 1024  # under Vercel's 4.5 MB request body limit (EC-VER-09)
UPLOAD_SUFFIXES = (".csv", ".json")


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict[str, Any]


def _error(status: int, message: str) -> Reply:
    return Reply(status, {"error": message})


def check_secret(authorization: str | None, env: Mapping[str, str] | None = None) -> Reply | None:
    """``None`` if the request carries the right secret, otherwise the reply to send."""
    env = os.environ if env is None else env
    expected = env.get(SECRET_ENV, "").strip()
    if not expected:
        return _error(503, f"{SECRET_ENV} is not set on the server, so runs and uploads are off")
    given = (authorization or "").removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        return _error(401, "wrong or missing trigger secret")
    return None


def _store_url(env: Mapping[str, str]) -> str:
    # On Vercel only /tmp is writable; without DATABASE_URL the store would vanish
    # with the function instance, so refuse rather than pretend (EC-VER-06).
    if env.get("VERCEL") and not env.get("DATABASE_URL"):
        raise StoreError("DATABASE_URL is not set: the review store needs Postgres on Vercel")
    return database_url(dict(env))


def handle_upload(
    filename: str,
    data: bytes,
    authorization: str | None,
    env: Mapping[str, str] | None = None,
) -> Reply:
    env = os.environ if env is None else env
    if denied := check_secret(authorization, env):
        return denied
    name = Path(filename or "").name
    if not name.lower().endswith(UPLOAD_SUFFIXES):
        return _error(400, "upload a .csv or .json review export")
    if not data:
        return _error(400, "the file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        return _error(413, f"the file is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")

    settings = load_settings()
    # A private folder of its own: the raw export may hold reviewer names, and it is
    # deleted after ingestion, or with the folder if ingestion fails (EC-PII-12).
    with tempfile.TemporaryDirectory(prefix="pulse-upload-") as folder:
        os.chmod(folder, 0o700)
        raw = Path(folder) / ("upload" + Path(name).suffix.lower())
        raw.write_bytes(data)
        try:
            result = ingest_and_dispose(raw.parent, settings.ingestion, settings.filtering)
        except IngestError as exc:
            return _error(422, str(exc))
    try:
        with ReviewStore.open(_store_url(env)) as store:
            upserted = store.upsert(result.reviews)
            total = store.count()
    except StoreError as exc:
        return _error(503, str(exc))
    report = result.report.to_dict()
    log.info(
        "upload ingested",
        extra={"fields": {"kept": report.get("rows_kept"), "inserted": upserted.inserted}},
    )
    return Reply(200, {"ingestion": report, "store": upserted.to_dict(), "reviews_stored": total})


def latest_pulse(env: Mapping[str, str] | None = None) -> Reply:
    """The latest delivered pulse. Pulses are stored from Phase 9; until then there is none."""
    return _error(404, "no pulse has been generated yet")


def trigger_run(authorization: str | None, env: Mapping[str, str] | None = None) -> Reply:
    env = os.environ if env is None else env
    if denied := check_secret(authorization, env):
        return denied
    return _error(501, "the weekly run isn't built yet (plan Phases 5 to 10)")


# ---------------------------------------------------------------- HTTP plumbing for api/


def send(request: BaseHTTPRequestHandler, reply: Reply) -> None:
    body = json.dumps(reply.body).encode()
    request.send_response(reply.status)
    request.send_header("Content-Type", "application/json")
    request.send_header("Cache-Control", "no-store")
    request.send_header("Content-Length", str(len(body)))
    request.end_headers()
    request.wfile.write(body)


def read_body(request: BaseHTTPRequestHandler, limit: int) -> bytes | None:
    """The request body, or ``None`` if it is larger than ``limit`` bytes."""
    length = int(request.headers.get("Content-Length") or 0)
    if length > limit:
        return None
    return request.rfile.read(length) if length else b""
