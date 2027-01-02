"""Delivery through the team's ``gmail-docs-mcp`` server (architecture §3.10, §6, plan Phase 9).

The pipeline is an MCP client. It starts the server as a subprocess over
stdio, checks it (pre-flight), then calls exactly two tools: it appends the
week's section to the running Google Doc and creates a Gmail **draft**.
Nothing is ever sent: ``send_email`` and every other tool are refused by the
client before a request is made (EC-MCP-14).

The server can't read a document back or update a draft, so the run record
(``DeliveryRecord``) is the only memory of what was delivered. It is saved
through ``on_record`` the moment something is written, so a crash right
after the append can't lead to a second one (EC-MCP-07, EC-MCP-09).

Outcomes:

- ``DELIVERED``: the section is in the document and the draft exists (either
  this run or an earlier one);
- ``PARTIAL``: the section was appended but the draft failed; a resume
  creates only the draft (EC-MCP-13);
- a ``DeliveryError`` with a state (``FAILED_STARTUP``, ``FAILED_PREFLIGHT``,
  ``FAILED_AUTH``, ``FAILED_DOCS``, ``FAILED_CONFIG``, ``DOC_UNCERTAIN``) when
  nothing more can safely happen.

No review text is logged: only tool names, states and error messages, which
come from the server and hold no document content (EC-MCP-05).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import ConnectionClosedError, MCPError, RequestTimeoutError

from pulse.config import FORBIDDEN_TOOLS, McpConfig
from pulse.logs import get_logger
from pulse.weeks import Week

log = get_logger(__name__)

SERVER_NAME = "gmail-docs"
DOC_FIELDS = ("document_id", "text")
DRAFT_FIELDS = ("to", "subject", "body")
MAX_RETRIES = 3  # for Google 429 and 5xx (EC-MCP-12)
RETRY_BASE_SECONDS = 1.0  # waits 1, 2, 4 s
TOKEN_ENV = "GOOGLE_TOKEN_FILE"  # noqa: S105 - a variable name, not a secret
SECRETS_ENV = "GOOGLE_CLIENT_SECRETS_FILE"
TOKEN_JSON_ENV = "GOOGLE_TOKEN_JSON"  # noqa: S105 - set on Vercel and in GitHub Actions
CREDENTIALS_JSON_ENV = "GOOGLE_CREDENTIALS_JSON"
SEPARATOR = "─" * 40


class DeliveryError(Exception):
    """Delivery stopped. ``state`` is the run's final state; the message says what to do."""

    def __init__(self, state: str, message: str) -> None:
        super().__init__(message)
        self.state = state


class ForbiddenToolError(DeliveryError):
    """A tool outside the allowlist was about to be called (EC-MCP-14)."""

    def __init__(self, name: str) -> None:
        super().__init__("FAILED_CONFIG", f"refused to call {name!r}: it isn't on the allowlist")


# ---------------------------------------------------------------- the run record


@dataclass
class DeliveryRecord:
    """What was delivered for one week. Persisted in the run record (Phase 10)."""

    week: str
    appended_at: str | None = None
    characters_appended: int | None = None
    revised: bool = False
    draft_id: str | None = None
    drafted_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DeliveryRecord:
        return cls(**{k: data.get(k) for k in cls.__dataclass_fields__ if k in data})


@dataclass
class DeliveryResult:
    status: str  # DELIVERED or PARTIAL
    record: DeliveryRecord
    steps: list[str] = field(default_factory=list)  # "appended", "append_skipped", ...
    error: str | None = None  # why the draft failed, for PARTIAL
    doc_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "record": self.record.to_dict(),
            "steps": self.steps,
            "error": self.error,
            "doc_url": self.doc_url,
        }


# ---------------------------------------------------------------- text


def doc_url(document_id: str) -> str:
    if document_id.startswith("http"):
        return document_id
    return f"https://docs.google.com/document/d/{document_id}/edit"


def section_text(week: Week, pulse_text: str, revised: bool = False) -> str:
    """The week's section: separator, dated heading, then the pulse below its title line."""
    heading = f"Groww Review Pulse — {week.label} (week of {week.monday.day} {week.monday:%b %Y})"
    if revised:
        heading += " (revised)"
    body = pulse_text.split("\n", 1)[1] if "\n" in pulse_text else ""
    return f"\n{SEPARATOR}\n{heading}\n{body.rstrip()}\n"


FLAG_TEXT = {
    "regulator": "a quote mentions a regulator (SEBI, RBI …)",
    "fraud_claim": "a quote claims fraud or a scam",
    "competitor": "a quote names a competitor",
    "lightly_masked": "a quote has masked swear words",
    "low_volume": "few reviews this week; themes ranked over 4 weeks",
    "taxonomy_changed": "the themes changed this week, so trends compare unlike themes",
    "unassigned_high": "many reviews fit no theme",
    "pinned_taxonomy_unassigned_high": "many reviews fit none of the pinned themes",
    "doc_revised": "this is a revised pulse; the earlier section is still in the document",
}


def describe_flag(flag: str) -> str:
    """A sentence for the draft's "please check" list."""
    parts = flag.split(":")
    if parts[0] == "quote_review" and len(parts) > 1:
        return FLAG_TEXT.get(parts[1], parts[1])
    if parts[0] == "action_review" and len(parts) > 2:
        return (
            f"action idea {parts[1]} says “{parts[2]}”: check it isn't a promise or a legal claim"
        )
    if parts[0] == "spike" and len(parts) > 1:
        return f"a spike in reviews on {parts[1]}"
    if parts[0] == "dominant_theme" and len(parts) > 1:
        return f"one theme ({parts[1]}) has most of the reviews"
    if parts[0] == "themes_overlap" and len(parts) > 1:
        return f"two themes overlap ({parts[1].replace('+', ' and ')})"
    return FLAG_TEXT.get(flag, flag.replace("_", " "))


def draft_subject(week: Week, revised: bool = False) -> str:
    subject = f"Groww Review Pulse — Week of {week.monday.day} {week.monday:%b %Y}"
    return subject + (" (revised)" if revised else "")


def draft_body(pulse_text: str, url: str, flags: list[str]) -> str:
    parts = [pulse_text.rstrip(), "", f"Running pulse document: {url}"]
    checks = list(dict.fromkeys(describe_flag(f) for f in flags))
    if checks:
        parts += ["", "Please check before sending:"] + [f"- {c}" for c in checks]
    parts += ["", "This is a draft: nothing has been sent."]
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------- Google files


def _private_file(path: Path, content: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


@contextmanager
def google_files(server_env: Mapping[str, str], env: Mapping[str, str]) -> Iterator[dict[str, str]]:
    """The server's environment, with the Google token and client file paths.

    Where ``GOOGLE_TOKEN_JSON`` is set (Vercel, GitHub Actions), it and
    ``GOOGLE_CREDENTIALS_JSON`` are written to owner-only files in a private
    temporary folder just for delivery, then deleted (decision 10, EC-VER-08).
    Otherwise the paths in ``config/mcp.yaml`` are used. The values are never
    logged or returned.
    """
    result = {k: os.path.expanduser(v) for k, v in server_env.items()}
    token = env.get(TOKEN_JSON_ENV, "").strip()
    if not token:
        yield result
        return
    folder = Path(tempfile.mkdtemp(prefix="pulse-google-"))
    os.chmod(folder, stat.S_IRWXU)
    try:
        for name, value in (
            (TOKEN_JSON_ENV, token),
            (CREDENTIALS_JSON_ENV, env.get(CREDENTIALS_JSON_ENV, "")),
        ):
            if value.strip():
                try:
                    json.loads(value)
                except json.JSONDecodeError:
                    raise DeliveryError(
                        "FAILED_PREFLIGHT", f"{name} is set but isn't valid JSON"
                    ) from None
        _private_file(folder / "token.json", token)
        result[TOKEN_ENV] = str(folder / "token.json")
        credentials = env.get(CREDENTIALS_JSON_ENV, "").strip()
        if credentials:
            _private_file(folder / "credentials.json", credentials)
            result[SECRETS_ENV] = str(folder / "credentials.json")
        yield result
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- errors from the server

# A timeout or a dropped connection after a call was sent: it may have happened.
_UNCERTAIN = (
    RequestTimeoutError,
    ConnectionClosedError,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
)

_AUTH = re.compile(r"Google authentication problem", re.I)
_NOT_FOUND = re.compile(r"Google API error (?:403|404)\b", re.I)
_TRANSIENT = re.compile(r"Google API error (?:429|5\d\d)\b", re.I)
_BAD_INPUT = re.compile(r"Invalid email address|Not a Google Docs id", re.I)


def _error_text(result: Any) -> str:
    texts = [getattr(c, "text", "") for c in (getattr(result, "content", None) or [])]
    return " ".join(t for t in texts if t).strip()[:300] or "error with no message"


def _payload(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured.get("result", structured) if len(structured) == 1 else structured
    for content in getattr(result, "content", None) or []:
        text = getattr(content, "text", None)
        if text:
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    return {}


class _Transient(Exception):
    pass


def _classify(tool: str, message: str) -> Exception:
    if _AUTH.search(message):
        return DeliveryError(
            "FAILED_AUTH",
            f"{tool}: Google sign-in failed ({message}). Run `gmail-docs-mcp auth` again and "
            "update the token (EC-MCP-02).",
        )
    if _TRANSIENT.search(message):
        return _Transient(message)
    if _BAD_INPUT.search(message):
        return DeliveryError(
            "FAILED_CONFIG", f"{tool}: the server rejected the input ({message}); check config"
        )
    if tool.startswith("append") and _NOT_FOUND.search(message):
        return DeliveryError(
            "FAILED_DOCS",
            f"{tool}: {message}. Check docs.document_id (PULSE_GOOGLE_DOC_ID) and that the "
            "document is shared with the server's Google account (EC-MCP-08).",
        )
    return DeliveryError(
        "FAILED_DOCS" if tool.startswith("append") else "FAILED_GMAIL", f"{tool}: {message}"
    )


# ---------------------------------------------------------------- the client


def _unwrap(exc: BaseException) -> BaseException:
    """The first meaningful error inside the task groups of the stdio transport."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        inner = [e for e in exc.exceptions if isinstance(e, DeliveryError)]
        exc = inner[0] if inner else exc.exceptions[0]
    return exc


def _resolve_command(command: str) -> str:
    path = os.path.expanduser(command)
    if os.sep in path:
        if not os.path.isfile(path) or not os.access(path, os.X_OK):
            raise DeliveryError(
                "FAILED_STARTUP",
                f"the MCP server command {path} doesn't exist or isn't executable; install "
                "gmail-docs-mcp (architecture §6.2)",
            )
        return path
    found = shutil.which(path)
    if not found:
        raise DeliveryError("FAILED_STARTUP", f"the MCP server command {path!r} isn't on PATH")
    return found


@dataclass
class Preflight:
    server_name: str
    tools: list[str]
    token_file: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Session:
    """One connected session: the allowlist is enforced here, on every call."""

    def __init__(self, session: ClientSession, config: McpConfig) -> None:
        self.session = session
        self.config = config
        self.allowlist = config.tools.allowlist() - FORBIDDEN_TOOLS

    async def preflight(self, token_file: str) -> Preflight:
        configured = {self.config.tools.docs_append, self.config.tools.create_draft}
        if configured & FORBIDDEN_TOOLS:
            raise ForbiddenToolError(sorted(configured & FORBIDDEN_TOOLS)[0])
        init = await self.session.initialize()
        name = getattr(getattr(init, "server_info", None), "name", "") or ""
        if name != SERVER_NAME:
            raise DeliveryError(
                "FAILED_PREFLIGHT",
                f"the MCP server says it is {name!r}, not {SERVER_NAME!r}; check server.command",
            )
        listed = await self.session.list_tools()
        tools = {t.name: t for t in listed.tools}
        for tool, fields in (
            (self.config.tools.docs_append, DOC_FIELDS),
            (self.config.tools.create_draft, DRAFT_FIELDS),
        ):
            if tool not in tools:
                raise DeliveryError(
                    "FAILED_PREFLIGHT",
                    f"the server has no {tool!r} tool; it lists {sorted(tools)} (EC-MCP-03)",
                )
            schema = tools[tool].input_schema or {}
            have = set(schema.get("properties", {}))
            missing = [f for f in fields if f not in have]
            if missing:
                raise DeliveryError(
                    "FAILED_PREFLIGHT",
                    f"{tool!r} no longer takes {missing}; its inputs are {sorted(have)} "
                    "(EC-MCP-04). Update the pipeline before delivering.",
                )
        return Preflight(server_name=name, tools=sorted(tools), token_file=token_file)

    async def call(self, name: str, arguments: dict[str, Any], retry: bool) -> dict[str, Any]:
        """Call an allowlisted tool. Google 429/5xx are retried when ``retry`` is set."""
        if name not in self.allowlist or name in FORBIDDEN_TOOLS:
            raise ForbiddenToolError(name)
        attempts = MAX_RETRIES + 1 if retry else 1
        for attempt in range(1, attempts + 1):
            result = await self.session.call_tool(
                name, arguments, read_timeout_seconds=self.config.server.call_timeout_seconds
            )
            if not getattr(result, "is_error", False):
                return _payload(result)
            message = _error_text(result)
            log.warning("mcp tool error", extra={"fields": {"tool": name, "error": message}})
            problem = _classify(name, message)
            if not isinstance(problem, _Transient):
                raise problem
            if attempt < attempts:
                await anyio.sleep(RETRY_BASE_SECONDS * 2 ** (attempt - 1))
                continue
            state = "FAILED_DOCS" if name == self.config.tools.docs_append else "FAILED_GMAIL"
            raise DeliveryError(state, f"{name}: still failing after {attempts} tries ({message})")
        raise AssertionError("unreachable")  # pragma: no cover


def _now() -> str:
    return datetime.now(tz=UTC).isoformat(timespec="seconds")


async def _deliver(
    config: McpConfig,
    server_env: dict[str, str],
    week: Week,
    pulse_text: str,
    flags: list[str],
    record: DeliveryRecord,
    force_append: bool,
    force_draft: bool,
    on_record: Callable[[DeliveryRecord], None],
    only_check: bool,
) -> DeliveryResult | Preflight:
    token_file = server_env.get(TOKEN_ENV, "")
    if not token_file or not os.path.isfile(token_file):
        raise DeliveryError(
            "FAILED_PREFLIGHT",
            f"no Google token at {token_file or '(GOOGLE_TOKEN_FILE not set)'}; run "
            "`gmail-docs-mcp auth` on a laptop, or set GOOGLE_TOKEN_JSON (EC-MCP-02)",
        )  # the file is checked, never opened
    params = StdioServerParameters(
        command=_resolve_command(config.server.command),
        args=list(config.server.args),
        env=server_env,
    )
    url = doc_url(config.docs.document_id)
    result = DeliveryResult(status="DELIVERED", record=record, doc_url=url)
    with open(os.devnull, "w") as errlog:  # the server's own log stays out of ours
        async with stdio_client(params, errlog=errlog) as (read, write):  # noqa: SIM117
            async with ClientSession(read, write) as client:
                session = Session(client, config)
                try:
                    with anyio.fail_after(config.server.start_timeout_seconds):
                        preflight = await session.preflight(token_file)
                except TimeoutError:
                    raise DeliveryError(
                        "FAILED_STARTUP",
                        f"the MCP server didn't answer within "
                        f"{config.server.start_timeout_seconds} s (EC-MCP-15)",
                    ) from None
                if only_check:
                    return preflight

                # Google Docs: one call for the whole section (EC-MCP-11).
                if record.appended_at and not force_append:
                    result.steps.append("append_skipped")  # EC-MCP-07
                else:
                    revised = bool(record.appended_at)
                    text = section_text(week, pulse_text, revised)
                    try:
                        answer = await session.call(
                            config.tools.docs_append,
                            {"document_id": config.docs.document_id, "text": text},
                            retry=True,
                        )
                    except _UNCERTAIN:
                        raise DeliveryError(
                            "DOC_UNCERTAIN",
                            "the append timed out or the connection dropped after it was sent, so "
                            "the section may be in the document. Check the end of the document, "
                            "then resume with --doc-present or --doc-missing (EC-MCP-06).",
                        ) from None
                    record.appended_at = _now()
                    record.characters_appended = answer.get("characters_appended")
                    record.revised = revised
                    on_record(record)  # saved before anything else can fail
                    result.steps.append("appended_revised" if revised else "appended")

                # Gmail: a new draft, never a sent message (EC-MCP-09, EC-MCP-14).
                if record.draft_id and not force_draft:
                    result.steps.append("draft_skipped")
                    return result
                draft_flags = flags + (["doc_revised"] if record.revised else [])
                try:
                    answer = await session.call(
                        config.tools.create_draft,
                        {
                            "to": list(config.gmail.to),
                            "subject": draft_subject(week, record.revised),
                            "body": draft_body(pulse_text, url, draft_flags),
                            "html": False,
                        },
                        retry=True,
                    )
                except _UNCERTAIN:
                    result.status = "PARTIAL"
                    result.error = (
                        "the draft call timed out; a draft may exist. Check Gmail's drafts before "
                        "resuming, which creates a new one"
                    )
                    return result
                except ForbiddenToolError:
                    raise
                except DeliveryError as exc:
                    # The section is in the document by now (this run or an earlier one).
                    result.status = "PARTIAL"  # EC-MCP-13
                    result.error = str(exc)
                    return result
                record.draft_id = answer.get("draft_id")
                record.drafted_at = _now()
                on_record(record)
                result.steps.append("drafted")
                return result


def _run(coro: Callable[[], Any]) -> Any:
    try:
        return anyio.run(coro)
    except BaseException as exc:  # noqa: BLE001 - unwrapped and re-raised below
        inner = _unwrap(exc)
        if isinstance(inner, DeliveryError):
            raise inner from None
        if isinstance(inner, OSError):
            raise DeliveryError(
                "FAILED_STARTUP", f"the MCP server couldn't start ({inner})"
            ) from None
        if isinstance(inner, MCPError):
            raise DeliveryError(
                "FAILED_STARTUP", f"the MCP server stopped or broke the protocol ({inner})"
            ) from None
        if isinstance(inner, (KeyboardInterrupt, SystemExit)):
            raise inner from None
        raise


def deliver(
    config: McpConfig,
    week: Week,
    pulse_text: str,
    flags: list[str],
    record: DeliveryRecord | None = None,
    *,
    force_append: bool = False,
    force_draft: bool = False,
    on_record: Callable[[DeliveryRecord], None] = lambda r: None,
    env: Mapping[str, str] | None = None,
) -> DeliveryResult:
    """Append this week's section and create the draft, skipping what the record shows done."""
    env = os.environ if env is None else env
    record = record or DeliveryRecord(week=week.label)
    with google_files(config.server.env, env) as server_env:
        result = _run(
            lambda: _deliver(
                config,
                server_env,
                week,
                pulse_text,
                flags,
                record,
                force_append,
                force_draft,
                on_record,
                only_check=False,
            )
        )
    log.info("delivery", extra={"fields": {"status": result.status, "steps": result.steps}})
    return result


def check(config: McpConfig, env: Mapping[str, str] | None = None) -> Preflight:
    """Start the server and run the pre-flight checks, writing nothing (``check-mcp``)."""
    env = os.environ if env is None else env
    with google_files(config.server.env, env) as server_env:
        return _run(
            lambda: _deliver(
                config,
                server_env,
                Week.parse("2000-W01"),
                "",
                [],
                DeliveryRecord(week=""),
                False,
                False,
                lambda r: None,
                only_check=True,
            )
        )
