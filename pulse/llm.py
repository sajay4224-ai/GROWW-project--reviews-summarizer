"""The one way the pipeline calls Gemini (architecture §5, plan Phase 4).

Every step goes through :class:`LlmClient.generate`, which:

- sends the shared preamble and the step's prompt as the system instruction,
  and review text only inside ``<review id="...">`` tags (EC-SEC-01);
- never sends tools or function declarations, so the model can't reach the MCP
  server (EC-SEC-01);
- asks for JSON matching the step's Pydantic model, then validates the answer
  again with Pydantic and the step's own check (EC-LLM-05, EC-LLM-06);
- turns safety blocks into :class:`SafetyBlockError` so callers can split the
  batch (EC-LLM-03), retries once with more room after ``MAX_TOKENS``
  (EC-LLM-04), and resends once after a bad answer (EC-LLM-05);
- retries 429 and 5xx errors with exponential backoff (EC-LLM-01, EC-LLM-02);
- keeps a token budget for the run (EC-LLM-07) and a timeout per call
  (EC-LLM-08).

Logs hold step names, models, token counts and outcomes, never prompt or
review text.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Generic, Literal, Protocol, TypeVar
from xml.sax.saxutils import escape

from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from pulse.config import LlmSettings
from pulse.credentials import GeminiCredentials
from pulse.logs import get_logger
from pulse.prompts import Prompt, system_instruction

log = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
SAFETY_FINISH = frozenset({"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"})
MAX_OUTPUT_TOKENS_CEILING = 65_536


# ---------------------------------------------------------------- errors


class LlmError(Exception):
    """A Gemini step failed. Messages never contain prompt or review text."""


class SafetyBlockError(LlmError):
    """Gemini blocked the prompt or the answer for safety. Split the batch and retry."""

    def __init__(self, step: str, reason: str) -> None:
        super().__init__(f"{step}: blocked by Gemini safety filters ({reason})")
        self.reason = reason


class LlmOutputError(LlmError):
    """The answer was unusable (bad JSON, wrong shape, failed checks) after a resend."""


class LlmApiError(LlmError):
    """The API refused the request, or kept failing after all retries."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class BudgetExceededError(LlmError):
    """The step would take the run over ``max_tokens_per_run``."""


class OutputCheckError(ValueError):
    """Raised by a step's check function when the answer is well-formed but wrong."""


# ---------------------------------------------------------------- the SDK surface we use


class ModelsApi(Protocol):
    """The part of ``genai.Client().models`` the wrapper uses; tests pass a fake."""

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any: ...

    def count_tokens(self, *, model: str, contents: Any) -> Any: ...


def make_models_api(credentials: GeminiCredentials, timeout_seconds: int) -> ModelsApi:
    """Build the real Gemini client for the chosen backend."""
    from google import genai

    http = types.HttpOptions(timeout=timeout_seconds * 1000)
    if credentials.backend == "vertex":
        client = genai.Client(
            vertexai=True,
            project=credentials.project,
            location=credentials.location,
            http_options=http,
        )
    else:
        client = genai.Client(api_key=credentials.api_key(), http_options=http)
    return client.models


# ---------------------------------------------------------------- steps and results


@dataclass(frozen=True)
class Step:
    """One kind of Gemini call, such as theme assignment."""

    name: str
    prompt: Prompt
    tier: Literal["reasoning", "bulk"]
    max_output_tokens: int
    temperature: float | None = None  # None: llm.temperature from settings
    thinking_budget: int | None = None  # 0 turns thinking off on Gemini 2.5 Flash


@dataclass
class Usage:
    prompt_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.output_tokens += other.output_tokens
        self.thinking_tokens += other.thinking_tokens
        self.cached_tokens += other.cached_tokens
        self.total_tokens += other.total_tokens

    @classmethod
    def from_response(cls, response: Any) -> Usage:
        meta = getattr(response, "usage_metadata", None)
        if meta is None:
            return cls()

        def n(name: str) -> int:
            return int(getattr(meta, name, None) or 0)

        usage = cls(
            prompt_tokens=n("prompt_token_count"),
            output_tokens=n("candidates_token_count"),
            thinking_tokens=n("thoughts_token_count"),
            cached_tokens=n("cached_content_token_count"),
            total_tokens=n("total_token_count"),
        )
        if not usage.total_tokens:
            usage.total_tokens = usage.prompt_tokens + usage.output_tokens + usage.thinking_tokens
        return usage


@dataclass(frozen=True)
class LlmResult(Generic[T]):
    value: T
    step: str
    model: str
    prompt_version: str  # such as "assign@2", stored with results (EC-OPS-10)
    usage: Usage
    attempts: int


@dataclass
class TokenBudget:
    """Tokens allowed and used in one run (EC-LLM-07)."""

    limit: int
    used: int = 0
    by_step: dict[str, Usage] = field(default_factory=dict)

    @property
    def remaining(self) -> int:
        return max(self.limit - self.used, 0)

    def check(self, step: str, estimate: int) -> None:
        if self.used + estimate > self.limit:
            raise BudgetExceededError(
                f"{step}: needs about {estimate:,} tokens but only {self.remaining:,} of the "
                f"run's {self.limit:,} are left (llm.max_tokens_per_run); stopping before it runs"
            )

    def record(self, step: str, usage: Usage) -> None:
        self.used += usage.total_tokens
        self.by_step.setdefault(step, Usage()).add(usage)


# ---------------------------------------------------------------- building prompts


def review_block(review_id: str, text: str) -> str:
    """One review as data. ``<``, ``>`` and ``&`` are escaped, so a review can't close its tag."""
    safe_id = escape(review_id, {'"': "&quot;"})
    return f'<review id="{safe_id}">\n{escape(text)}\n</review>'


def reviews_block(reviews: Iterable[tuple[str, str]]) -> str:
    return "\n".join(review_block(rid, text) for rid, text in reviews)


# ---------------------------------------------------------------- the client


class _Resend(Exception):
    """Internal: the answer was unusable; resend once."""


class LlmClient:
    def __init__(
        self,
        settings: LlmSettings,
        models: ModelsApi,
        *,
        budget: TokenBudget | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.settings = settings
        self.models = models
        self.budget = budget or TokenBudget(settings.max_tokens_per_run)
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - retry jitter, not security

    # -- public

    def model_for(self, step: Step) -> str:
        return getattr(self.settings.models, step.tier)

    def check_models(self) -> dict[str, str]:
        """Start-up check: one ``count_tokens`` call per configured model (EC-LLM-09)."""
        checked: dict[str, str] = {}
        for model in dict.fromkeys([self.settings.models.reasoning, self.settings.models.bulk]):
            try:
                self._with_retries(
                    "check_models",
                    lambda m=model: self.models.count_tokens(model=m, contents="ping"),
                )
            except LlmApiError as exc:
                if exc.status in (401, 403):
                    raise LlmApiError(
                        "the Gemini credential was refused (check GEMINI_API_KEY, or the Vertex "
                        "AI project and sign-in)",
                        exc.status,
                    ) from None
                if exc.status == 404:
                    raise LlmApiError(
                        f"model {model!r} isn't available to this project (llm.models in "
                        "settings.yaml)",
                        exc.status,
                    ) from None
                raise
            checked[model] = "ok"
        log.info("gemini models checked", extra={"fields": {"models": sorted(checked)}})
        return checked

    def generate(
        self,
        step: Step,
        content: str,
        schema: type[T],
        check: Callable[[T], None] | None = None,
    ) -> LlmResult[T]:
        """Run ``step`` on ``content`` and return a validated ``schema`` instance."""
        model = self.model_for(step)
        system = system_instruction(step.prompt)
        estimate = self._estimate(step, model, system, content)
        self.budget.check(step.name, estimate)

        max_tokens = step.max_output_tokens
        grew = resent = False
        attempts = 0
        total = Usage()
        while True:
            attempts += 1
            config = self._config(step, system, schema, max_tokens)
            response = self._with_retries(
                step.name,
                lambda cfg=config: self.models.generate_content(
                    model=model, contents=content, config=cfg
                ),
            )
            usage = Usage.from_response(response)
            total.add(usage)
            self.budget.record(step.name, usage)
            try:
                value = self._read(step, response, schema, check)
            except _MaxTokens:
                if grew or max_tokens >= MAX_OUTPUT_TOKENS_CEILING:
                    raise LlmOutputError(
                        f"{step.name}: the answer didn't fit in {max_tokens:,} output tokens "
                        "(EC-LLM-04); use a smaller batch"
                    ) from None
                grew = True
                max_tokens = min(max_tokens * 2, MAX_OUTPUT_TOKENS_CEILING)
                self._log("retry with more output tokens", step, model, attempts, usage)
                continue
            except _Resend as exc:
                if resent:
                    raise LlmOutputError(
                        f"{step.name}: unusable answer twice ({exc}) (EC-LLM-05)"
                    ) from None
                resent = True
                self._log("resend after unusable answer", step, model, attempts, usage, str(exc))
                continue
            self._log("gemini step done", step, model, attempts, total)
            return LlmResult(
                value=value,
                step=step.name,
                model=model,
                prompt_version=step.prompt.tag,
                usage=total,
                attempts=attempts,
            )

    # -- internals

    def _config(
        self, step: Step, system: str, schema: type[BaseModel], max_tokens: int
    ) -> types.GenerateContentConfig:
        thinking = (
            types.ThinkingConfig(thinking_budget=step.thinking_budget)
            if step.thinking_budget is not None
            else None
        )
        return types.GenerateContentConfig(
            system_instruction=system,
            temperature=(
                step.temperature if step.temperature is not None else self.settings.temperature
            ),
            max_output_tokens=max_tokens,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
            safety_settings=[
                types.SafetySetting(
                    category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
                    threshold=types.HarmBlockThreshold(self.settings.safety.harassment.value),
                ),
                types.SafetySetting(
                    category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                    threshold=types.HarmBlockThreshold(self.settings.safety.hate_speech.value),
                ),
            ],
            thinking_config=thinking,
            # No tools, ever (EC-SEC-01); and no automatic function calling.
            tools=None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            http_options=types.HttpOptions(timeout=self.settings.step_timeout_seconds * 1000),
        )

    def _estimate(self, step: Step, model: str, system: str, content: str) -> int:
        """Tokens the step may use: the counted input, plus the most it may write."""
        response = self._with_retries(
            step.name,
            lambda: self.models.count_tokens(model=model, contents=f"{system}\n\n{content}"),
        )
        counted = int(getattr(response, "total_tokens", 0) or 0)
        return counted + step.max_output_tokens

    def _read(
        self,
        step: Step,
        response: Any,
        schema: type[T],
        check: Callable[[T], None] | None,
    ) -> T:
        feedback = getattr(response, "prompt_feedback", None)
        block = getattr(feedback, "block_reason", None) if feedback else None
        if block:
            raise SafetyBlockError(step.name, f"prompt: {_name(block)}")

        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            raise _Resend("no answer returned")
        finish = _name(getattr(candidates[0], "finish_reason", None))
        if finish in SAFETY_FINISH:
            raise SafetyBlockError(step.name, f"answer: {finish}")
        if finish == "MAX_TOKENS":
            raise _MaxTokens
        if finish not in ("STOP", ""):
            raise _Resend(f"finish_reason {finish}")

        text = _text(candidates[0])
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise _Resend("not valid JSON") from None
        try:
            value = schema.model_validate(data)
        except ValidationError as exc:
            # Only field paths and error types: values may be review text.
            where = sorted({".".join(map(str, e["loc"])) or "(top)" for e in exc.errors()})
            raise _Resend(f"schema mismatch at {', '.join(where[:5])}") from None
        if check is not None:
            try:
                check(value)
            except OutputCheckError as exc:
                raise _Resend(f"check failed: {exc}") from None
        return value

    def _with_retries(self, step: str, call: Callable[[], Any]) -> Any:
        attempts = max(self.settings.max_attempts, 1)
        for attempt in range(1, attempts + 1):
            try:
                return call()
            except errors.APIError as exc:
                status = getattr(exc, "code", None)
                if status not in RETRYABLE_STATUS:
                    raise LlmApiError(
                        f"{step}: Gemini API error {status} {exc.status or ''}".rstrip(),
                        status,
                    ) from None
                error: LlmApiError = LlmApiError(
                    f"{step}: Gemini API error {status}, still failing after {attempts} attempts",
                    status,
                )
            except TimeoutError:
                error = LlmApiError(f"{step}: timed out after {attempts} attempts (EC-LLM-08)")
            except Exception as exc:  # httpx timeouts and connection errors
                if not _is_transient_network_error(exc):
                    raise
                error = LlmApiError(
                    f"{step}: network error ({type(exc).__name__}) after {attempts} attempts"
                )
            if attempt == attempts:
                raise error
            delay = self.settings.retry_base_seconds * 2 ** (attempt - 1)
            delay *= 1 + self._rng.random() * 0.25  # jitter
            log.warning(
                "gemini call retried",
                extra={
                    "fields": {
                        "step": step,
                        "attempt": attempt,
                        "status": error.status,
                        "wait_seconds": round(delay, 1),
                    }
                },
            )
            self._sleep(delay)
        raise AssertionError("unreachable")

    def _log(
        self,
        message: str,
        step: Step,
        model: str,
        attempts: int,
        usage: Usage,
        reason: str | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "step": step.name,
            "model": model,
            "prompt": step.prompt.tag,
            "attempt": attempts,
            "tokens": usage.total_tokens,
            "budget_used": self.budget.used,
        }
        if reason:
            fields["reason"] = reason
        log.info(message, extra={"fields": fields})

    def describe(self, credentials: GeminiCredentials) -> Mapping[str, Any]:
        """What goes in the run record about the LLM (EC-LLM-11, EC-OPS-10)."""
        return {
            "backend": credentials.backend,
            "project": credentials.project,
            "location": credentials.location,
            "models": {
                "reasoning": self.settings.models.reasoning,
                "bulk": self.settings.models.bulk,
            },
            "tokens_used": self.budget.used,
            "token_limit": self.budget.limit,
        }


class _MaxTokens(Exception):
    """Internal: the answer was cut off at max_output_tokens."""


def _name(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "name", value))


def _text(candidate: Any) -> str:
    content = getattr(candidate, "content", None)
    parts = getattr(content, "parts", None) or []
    # Thought summaries, if any, are not part of the answer.
    return "".join(
        p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False)
    )


def _is_transient_network_error(exc: Exception) -> bool:
    """Timeouts and dropped connections from whichever HTTP library the SDK uses."""
    import requests

    kinds: list[type[BaseException]] = [requests.Timeout, requests.ConnectionError]
    for module_name in ("httpx2", "httpx"):
        try:
            module = __import__(module_name)
        except ImportError:
            continue
        kinds += [module.TimeoutException, module.NetworkError]
    return isinstance(exc, tuple(kinds))
