"""Load and validate the project's configuration files.

Every file is validated against a typed model at start-up. Bad YAML, missing
keys, unknown keys, wrong types and out-of-range values all raise
``ConfigError`` naming the file and the key, so a run fails before it reads
any data (EC-OPS-06, EC-RK-07, EC-MCP-10).

``settings.yaml`` and ``themes.json`` are needed by every run. ``mcp.yaml`` is
only loaded when a run delivers, so ``--dry-run`` works before the MCP server
is set up.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"

# The only normalized fields a review may have; see architecture §3.1.
REQUIRED_REVIEW_FIELDS = ("rating", "text", "review_date")
OPTIONAL_REVIEW_FIELDS = ("review_id", "title", "last_updated", "app_version")

# Same rules as the gmail-docs-mcp server, so config errors are caught here first.
_EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
_DOC_URL_RE = re.compile(r"/document/(?:u/\d+/)?d/([A-Za-z0-9_-]+)")
_DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")
_THEME_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")

# Tools of gmail-docs-mcp that the pipeline must never call (EC-MCP-14).
FORBIDDEN_TOOLS = frozenset({"send_email"})


class ConfigError(Exception):
    """A configuration file is missing, unreadable or invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Share = Annotated[float, Field(ge=0, le=1)]
PositiveInt = Annotated[int, Field(gt=0)]


# ---------------------------------------------------------------- settings.yaml


class WindowSettings(_Strict):
    weeks: Annotated[int, Field(ge=8, le=12)]


class IngestionSettings(_Strict):
    raw_dir: Path
    processed_dir: Path
    delete_raw_after_ingest: bool
    archive_dir: Path | None = None
    max_invalid_row_share: Share
    naive_timestamp_timezone: str = "UTC"
    column_aliases: dict[str, list[str]]

    @field_validator("naive_timestamp_timezone")
    @classmethod
    def _known_zone(cls, name: str) -> str:
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone {name!r}") from exc
        return name

    @field_validator("column_aliases")
    @classmethod
    def _check_aliases(cls, aliases: dict[str, list[str]]) -> dict[str, list[str]]:
        allowed = set(REQUIRED_REVIEW_FIELDS) | set(OPTIONAL_REVIEW_FIELDS)
        unknown = sorted(set(aliases) - allowed)
        if unknown:
            raise ValueError(
                f"unknown review fields {unknown}; allowed fields are {sorted(allowed)}"
            )
        missing = [f for f in REQUIRED_REVIEW_FIELDS if not aliases.get(f)]
        if missing:
            raise ValueError(f"required fields need at least one alias: {missing}")
        return aliases

    @model_validator(mode="after")
    def _check_archive(self) -> IngestionSettings:
        if not self.delete_raw_after_ingest and self.archive_dir is None:
            raise ValueError("archive_dir is required when delete_raw_after_ingest is false")
        if self.archive_dir is not None:
            archive = self.archive_dir.expanduser()
            if not archive.is_absolute():
                archive = REPO_ROOT / archive
            if archive.resolve().is_relative_to(REPO_ROOT):
                raise ValueError("archive_dir must be outside the repository (EC-PII-12)")
        return self


class FilteringSettings(_Strict):
    min_words: PositiveInt
    languages: Annotated[list[str], Field(min_length=1)]  # reviews in others are dropped
    max_chars_for_assignment: PositiveInt
    retention_weeks: PositiveInt
    min_reviews_for_pulse: PositiveInt


class ThemeSettings(_Strict):
    max_themes: Annotated[int, Field(ge=1, le=5)]
    unassigned_flag_share: Share
    dominant_theme_share: Share
    overlap_flag_share: Share


class RankingSettings(_Strict):
    rise_boost: Annotated[float, Field(ge=0)]
    rise_threshold: Annotated[float, Field(gt=0, le=10)]  # +20% or more counts as rising
    min_volume_for_trend: PositiveInt
    baseline_weeks: PositiveInt
    low_volume_weeks: Annotated[int, Field(ge=2, le=8)]  # EC-DATA-02
    spike_multiplier: Annotated[float, Field(gt=1)]
    spike_min_reviews: PositiveInt


class QuoteSettings(_Strict):
    max_words: Annotated[int, Field(ge=5, le=40)]
    candidates_per_theme: PositiveInt
    max_redactions: Annotated[int, Field(ge=0)]


class PulseSettings(_Strict):
    max_words: Annotated[int, Field(gt=0, le=250)]
    target_words: PositiveInt

    @model_validator(mode="after")
    def _target_within_max(self) -> PulseSettings:
        if self.target_words > self.max_words:
            raise ValueError("target_words must not be greater than max_words")
        return self


class SafetyThreshold(StrEnum):
    BLOCK_LOW_AND_ABOVE = "BLOCK_LOW_AND_ABOVE"
    BLOCK_MEDIUM_AND_ABOVE = "BLOCK_MEDIUM_AND_ABOVE"
    BLOCK_ONLY_HIGH = "BLOCK_ONLY_HIGH"
    BLOCK_NONE = "BLOCK_NONE"


class SafetySettings(_Strict):
    harassment: SafetyThreshold
    hate_speech: SafetyThreshold


class LlmModels(_Strict):
    reasoning: Annotated[str, Field(min_length=1)]
    bulk: Annotated[str, Field(min_length=1)]


class LlmSettings(_Strict):
    backend: Literal["vertex", "developer"]
    free_tier: bool
    models: LlmModels
    temperature: Annotated[float, Field(ge=0, le=2)]
    max_tokens_per_run: PositiveInt
    step_timeout_seconds: PositiveInt
    max_attempts: Annotated[int, Field(ge=1, le=8)] = 4  # EC-LLM-01, EC-LLM-02
    retry_base_seconds: Annotated[float, Field(ge=0, le=60)] = 2.0
    safety: SafetySettings

    @field_validator("free_tier")
    @classmethod
    def _no_free_tier(cls, free_tier: bool) -> bool:
        if free_tier:
            raise ValueError(
                "free-tier Gemini keys must not be used: free-tier content may be used by "
                "Google to improve its products (EC-LLM-11). Use Vertex AI or a paid project."
            )
        return free_tier


class Settings(_Strict):
    window: WindowSettings
    ingestion: IngestionSettings
    filtering: FilteringSettings
    themes: ThemeSettings
    ranking: RankingSettings
    quotes: QuoteSettings
    pulse: PulseSettings
    llm: LlmSettings


# ---------------------------------------------------------------- themes.json


class Theme(_Strict):
    id: str
    name: Annotated[str, Field(min_length=1)]
    description: Annotated[str, Field(min_length=1)]
    # Hashed review IDs (never a source ID) and a few words that mark the theme.
    # Used by the overlap check (EC-TH-02); wording changes here don't make a new version.
    example_review_ids: Annotated[
        list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]], Field(max_length=5)
    ] = []
    key_terms: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=10)
    ] = []

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not _THEME_ID_RE.match(value):
            raise ValueError("must be a lowercase slug such as 'kyc_onboarding'")
        return value


class Taxonomy(_Strict):
    version: Annotated[int, Field(ge=0)]
    pinned: bool
    prompt_version: str | None = None
    created_at: str | None = None  # ISO 8601, set when discovery makes a version
    themes: Annotated[list[Theme], Field(max_length=5)]

    def ids(self) -> list[str]:
        return [t.id for t in self.themes]

    def same_themes(self, other: Taxonomy) -> bool:
        """True when IDs, names and descriptions match: examples and key terms don't count."""

        def key(taxonomy: Taxonomy) -> list[tuple[str, str, str]]:
            return sorted((t.id, t.name.strip(), t.description.strip()) for t in taxonomy.themes)

        return key(self) == key(other)

    @field_validator("themes")
    @classmethod
    def _unique_ids(cls, themes: list[Theme]) -> list[Theme]:
        ids = [t.id for t in themes]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate theme ids: {duplicates}")
        return themes

    @model_validator(mode="after")
    def _pinned_needs_themes(self) -> Taxonomy:
        if self.pinned and not self.themes:
            raise ValueError("a pinned taxonomy must list at least one theme")
        return self


# ---------------------------------------------------------------- mcp.yaml


class McpServer(_Strict):
    command: Annotated[str, Field(min_length=1)]
    args: list[str] = []
    env: dict[str, str] = {}
    start_timeout_seconds: PositiveInt
    call_timeout_seconds: PositiveInt

    @field_validator("command")
    @classmethod
    def _local_command(cls, command: str) -> str:
        if "://" in command:
            raise ValueError(
                "must be a local command; gmail-docs-mcp is started over stdio, not by URL"
            )
        return command

    def command_path(self) -> Path:
        return Path(self.command).expanduser()


class McpTools(_Strict):
    docs_append: Annotated[str, Field(min_length=1)]
    create_draft: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def _allowlist_is_safe(self) -> McpTools:
        names = [self.docs_append, self.create_draft]
        forbidden = sorted(set(names) & FORBIDDEN_TOOLS)
        if forbidden:
            raise ValueError(f"these tools must never be allowlisted: {forbidden}")
        if len(set(names)) != len(names):
            raise ValueError("docs_append and create_draft must be different tools")
        return self

    def allowlist(self) -> frozenset[str]:
        return frozenset({self.docs_append, self.create_draft})


class McpDocs(_Strict):
    document_id: str

    @field_validator("document_id")
    @classmethod
    def _doc_id_or_url(cls, value: str) -> str:
        value = value.strip()
        if not (_DOC_URL_RE.search(value) or _DOC_ID_RE.match(value)):
            raise ValueError("must be the running pulse document's Google Docs URL or ID")
        return value


class McpGmail(_Strict):
    to: Annotated[list[str], Field(min_length=1)]
    html: bool = False

    @field_validator("to")
    @classmethod
    def _emails(cls, addresses: list[str]) -> list[str]:
        cleaned = [a.strip() for a in addresses]
        bad = [a for a in cleaned if not _EMAIL_RE.match(a)]
        if bad:
            raise ValueError(f"invalid email addresses: {bad}")
        return cleaned


class McpConfig(_Strict):
    server: McpServer
    tools: McpTools
    docs: McpDocs
    gmail: McpGmail


# ---------------------------------------------------------------- loading


def _read_yaml(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"{path.name}: file not found at {path}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        where = ""
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            where = f" at line {mark.line + 1}, column {mark.column + 1}"
        raise ConfigError(f"{path.name}: invalid YAML{where}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: expected a mapping at the top level")
    return data


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"{path.name}: file not found at {path}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{path.name}: invalid JSON at line {exc.lineno}, column {exc.colno}"
        ) from exc


def _format_errors(file_name: str, error: ValidationError) -> str:
    lines = []
    for item in error.errors(include_url=False, include_input=False):
        key = ".".join(str(part) for part in item["loc"]) or "(top level)"
        message = item["msg"]
        if item["type"] == "extra_forbidden":
            message = "unknown key (check the spelling)"
        elif item["type"] == "missing":
            message = "required key is missing"
        lines.append(f"{file_name}: {key}: {message}")
    return "\n".join(lines)


M = TypeVar("M", bound=BaseModel)


def _validate(model: type[M], data: Any, file_name: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_errors(file_name, exc)) from None


def load_settings(path: Path | None = None) -> Settings:
    path = path or CONFIG_DIR / "settings.yaml"
    return _validate(Settings, _read_yaml(path), path.name)


def load_taxonomy(path: Path | None = None) -> Taxonomy:
    path = path or CONFIG_DIR / "themes.json"
    return _validate(Taxonomy, _read_json(path), path.name)


# Deployment settings that override mcp.yaml when set (Vercel and GitHub Actions).
DOC_ID_ENV = "PULSE_GOOGLE_DOC_ID"
RECIPIENT_ENV = "PULSE_RECIPIENT_EMAIL"  # one address, or several separated by commas


def load_mcp_config(path: Path | None = None, env: Mapping[str, str] | None = None) -> McpConfig:
    path = path or CONFIG_DIR / "mcp.yaml"
    env = os.environ if env is None else env
    data = _read_yaml(path)
    if doc_id := env.get(DOC_ID_ENV, "").strip():
        data.setdefault("docs", {})["document_id"] = doc_id
    if recipients := env.get(RECIPIENT_ENV, "").strip():
        data.setdefault("gmail", {})["to"] = [a for a in recipients.split(",") if a.strip()]
    return _validate(McpConfig, data, path.name)
