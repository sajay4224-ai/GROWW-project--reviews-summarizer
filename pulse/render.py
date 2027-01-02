"""Pulse rendering and validation (architecture §3.9 and §4.6, plan Phase 8).

The pulse is filled in by code, not written by the LLM, so its layout is
always the same. Three versions come from one ``PulseData``:

- **plain text**, delivered to Google Docs and the Gmail draft (the
  server inserts plain text), and the one whose words are counted;
- **Markdown**, for ``output/pulse-YYYY-Www.md``, with review text escaped
  so it can't change the layout or inject markup (EC-RN-02, EC-SEC-03);
- **JSON** for the front end and the audit trail.

Words are counted one way everywhere: split on whitespace (EC-RN-05). The
pulse aims for ``target_words`` and may never exceed ``max_words``: over the
target, trimming steps run in order; over the limit after all of them, the
run fails with ``FAILED_RENDER`` (EC-RN-01).
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from pulse.actions import ActionReport
from pulse.config import Settings, Taxonomy
from pulse.llm import LlmClient, LlmError, OutputCheckError, Step
from pulse.logs import get_logger
from pulse.privacy import scrub
from pulse.prompts import load_prompt
from pulse.quotes import MIN_WORDS, QuoteReport
from pulse.rank import Ranking, ThemeStats
from pulse.weeks import IST, Week

log = get_logger(__name__)

TITLE = "Groww Review Pulse"
SEP = " · "
MIN_EMOJI_REVIEWS = 5  # fewer than this and the "How users felt" line is left out
QUOTE_TRIM_WORDS = 15


class RenderError(Exception):
    """The pulse can't be published: the run fails with FAILED_RENDER."""


def word_count(text: str) -> int:
    """The one rule: split on whitespace (EC-RN-05)."""
    return len(text.split())


# ---------------------------------------------------------------- data


@dataclass(frozen=True)
class ThemeLine:
    id: str
    name: str
    reviews: int
    share: float
    trend: str  # "up", "down", "flat", "new"
    change: float | None
    spike_dates: tuple[str, ...] = ()
    has_baseline: bool = True  # False: no earlier weeks to compare with (EC-RK-04)


@dataclass(frozen=True)
class QuoteLine:
    theme_id: str
    text: str
    rating: int


@dataclass(frozen=True)
class ActionLine:
    theme_id: str
    title: str
    rationale: str
    owner: str


@dataclass(frozen=True)
class PulseData:
    week: Week
    reviews: int
    average_rating: float | None
    reviews_change: float | None
    previous_week_reviews: int
    notes: tuple[str, ...]
    emotions: dict[str, Any] | None
    themes: tuple[ThemeLine, ...]
    quotes: tuple[QuoteLine, ...]
    actions: tuple[ActionLine, ...]
    theme_names: dict[str, str]
    show_trends: bool = True
    low_volume_weeks: int = 1


@dataclass
class Rendered:
    data: PulseData
    text: str  # plain text: Docs and Gmail
    markdown: str
    words: int
    trimming: list[str] = field(default_factory=list)  # steps that ran


# ---------------------------------------------------------------- notes


def _day(value: date) -> str:
    return f"{value.day} {value:%b %Y}"


def header_notes(
    ranking: Ranking,
    quotes: QuoteReport,
    weeks_of_history: int,
    window_weeks: int,
    data_until: date | None,
    week: Week,
) -> list[str]:
    """Notes that apply this week, in a fixed order (§3.9)."""
    notes = []
    if ranking.low_volume:
        notes.append(
            f"Low volume: {ranking.headline.reviews} reviews; themes ranked over "
            f"{len(ranking.period)} weeks"
        )  # EC-DATA-02
    if weeks_of_history < window_weeks:
        notes.append(f"History: {weeks_of_history} weeks")  # EC-DATA-03
    if data_until is not None and data_until < week.sunday:
        notes.append(f"Data up to {_day(data_until)}")  # EC-IN-14
    for spike in ranking.spikes:
        notes.append(f"Spike on {_day(date.fromisoformat(spike.date))}")  # EC-DATA-04
    if len(ranking.top) < 3:
        notes.append(
            f"Only {len(ranking.top)} theme{'s' if len(ranking.top) != 1 else ''} this week"
        )
    if len(quotes.quotes) < 3:
        notes.append(f"Only {len(quotes.quotes)} quote{'s' if len(quotes.quotes) != 1 else ''}")
    if any(q.masked for q in quotes.quotes):
        notes.append("Quotes lightly masked")  # EC-Q-08
    return notes


def build(
    ranking: Ranking,
    quotes: QuoteReport,
    actions: ActionReport,
    taxonomy: Taxonomy,
    weeks_of_history: int,
    settings: Settings,
    data_until: date | None = None,
) -> PulseData:
    week = Week.parse(ranking.week)
    names = {t.id: t.name for t in taxonomy.themes}
    themes = tuple(
        ThemeLine(
            id=t.id,
            name=t.name,
            reviews=t.reviews,
            share=t.share,
            trend=t.trend,
            change=t.change,
            spike_dates=tuple(t.spike_dates),
            has_baseline=t.baseline is not None,
        )
        for t in (ranking.theme(i) for i in ranking.top)
    )
    return PulseData(
        week=week,
        reviews=ranking.headline.reviews,
        average_rating=ranking.headline.average_rating,
        reviews_change=ranking.headline.reviews_change,
        previous_week_reviews=ranking.headline.previous_week_reviews,
        notes=tuple(
            header_notes(ranking, quotes, weeks_of_history, settings.window.weeks, data_until, week)
        ),
        emotions=ranking.emotions,
        themes=themes,
        quotes=tuple(QuoteLine(q.theme_id, q.text, q.rating) for q in quotes.quotes),
        actions=tuple(
            ActionLine(a.theme_id, a.title.strip(), a.rationale.strip(), a.owner_hint)
            for a in actions.ideas
        ),
        theme_names=names,
        low_volume_weeks=len(ranking.period),
    )


# ---------------------------------------------------------------- text pieces


def _percent(value: float) -> str:
    return f"{round(value * 100)}%"


def _signed_percent(value: float) -> str:
    pct = round(value * 100)
    return f"+{pct}%" if pct > 0 else f"−{abs(pct)}%" if pct < 0 else "±0%"


def _trend(theme: ThemeLine) -> str:
    """Empty when there is nothing to compare with: the "History" note says why."""
    if not theme.has_baseline:
        return ""
    if theme.trend == "new":
        return "new this week"  # baseline 0: never a percentage (EC-RK-05)
    words = {"up": "rising", "down": "falling", "flat": "steady"}[theme.trend]
    if theme.change is not None and theme.trend != "flat":
        words += f" {_signed_percent(theme.change)}"
    return words


def _headline(data: PulseData) -> str:
    parts = [f"Reviews this week: {data.reviews:,}"]
    details = []
    if data.average_rating is not None:
        details.append(f"avg ★{data.average_rating:.1f}")
    if data.reviews_change is not None:
        details.append(f"{_signed_percent(data.reviews_change)} vs last week")
    elif data.previous_week_reviews == 0:
        details.append("none last week")
    if details:
        parts.append(f"({', '.join(details)})")
    return " ".join(parts)


def _feelings(data: PulseData) -> str | None:
    """ "How users felt: 👍73 👌11 😊10, 94% positive" (plan step 4b)."""
    emotions = data.emotions
    if not emotions or emotions.get("reviews_with_emoji", 0) < MIN_EMOJI_REVIEWS:
        return None
    top = " ".join(f"{e['emoji']}{e['reviews']}" for e in emotions["top"][:4])
    tone = emotions["tone"]
    main = max(("positive", "negative"), key=lambda k: tone.get(k, 0))
    return f"How users felt: {top}, {_percent(tone[main])} {main}"


def _theme_line(n: int, theme: ThemeLine, show_trend: bool) -> str:
    line = f"{n}. {plain(theme.name)} — {theme.reviews:,} reviews ({_percent(theme.share)})"
    trend = _trend(theme) if show_trend else ""
    if trend:
        line += f", {trend}"
    return line


# Review text never starts a line (it follows "- “"), so only inline markup needs escaping.
_MD_SPECIAL = re.compile(r"([\\`*_\[\]|~#])")


def escape_markdown(text: str) -> str:
    """Review text as literal text in Markdown: markup characters escaped, HTML neutralized."""
    value = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return _MD_SPECIAL.sub(r"\\\1", value)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069]")


def plain(text: str) -> str:
    """One line of review text for plain text: no control or direction-changing characters."""
    return re.sub(r"\s+", " ", _CONTROL.sub("", text)).strip()


# ---------------------------------------------------------------- rendering


def title_line(week: Week) -> str:
    return f"{TITLE} — Week of {_day(week.monday)} ({week.label})"


def render_text(data: PulseData) -> str:
    lines = [title_line(data.week), _headline(data)]
    if data.notes:
        lines.append("Notes: " + SEP.join(data.notes))
    feelings = _feelings(data)
    if feelings:
        lines.append(feelings)
    lines += ["", "Top themes"]
    lines += [_theme_line(n, t, data.show_trends) for n, t in enumerate(data.themes, start=1)]
    if data.quotes:
        lines += ["", "What users said"]
        lines += [
            f"• “{plain(q.text)}” — {plain(data.theme_names.get(q.theme_id, q.theme_id))}"
            for q in data.quotes
        ]
    lines += ["", "Next steps"]
    for n, a in enumerate(data.actions, start=1):
        line = f"{n}. {plain(a.title)}"
        if a.rationale:
            line += f" — {plain(a.rationale)}"
        lines.append(line)
    return "\n".join(lines) + "\n"


def render_markdown(data: PulseData) -> str:
    lines = [f"# {title_line(data.week)}", "", _headline(data)]
    if data.notes:
        lines += ["", "*" + escape_markdown(SEP.join(data.notes)) + "*"]
    feelings = _feelings(data)
    if feelings:
        lines += ["", feelings]
    lines += ["", "## Top themes", ""]
    lines += [
        escape_markdown(_theme_line(n, t, data.show_trends))
        for n, t in enumerate(data.themes, start=1)
    ]
    if data.quotes:
        lines += ["", "## What users said", ""]
        lines += [
            f"- “{escape_markdown(plain(q.text))}” — "
            f"{escape_markdown(data.theme_names.get(q.theme_id, q.theme_id))}"
            for q in data.quotes
        ]
    lines += ["", "## Next steps", ""]
    for n, a in enumerate(data.actions, start=1):
        line = f"{n}. **{escape_markdown(plain(a.title))}**"
        if a.rationale:
            line += f" — {escape_markdown(plain(a.rationale))}"
        lines.append(line)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- trimming


class _Short(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rationales: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]],
        Field(min_length=1, max_length=3),
    ]


def shorten_step() -> Step:
    return Step(
        name="shorten_rationales",
        prompt=load_prompt("shorten"),
        tier="bulk",
        max_output_tokens=512,
        temperature=0.0,
        thinking_budget=0,
    )


def llm_shortener(llm: LlmClient) -> Callable[[Sequence[str], int], list[str] | None]:
    """Trimming step 1: one small Gemini call with a word budget per rationale."""

    def shorten(rationales: Sequence[str], budget: int) -> list[str] | None:
        def check(value: _Short) -> None:
            if len(value.rationales) != len(rationales):
                raise OutputCheckError("one shortened rationale per input is needed")
            if any(word_count(r) > budget for r in value.rationales):
                raise OutputCheckError(f"a rationale is over {budget} words")

        content = f"<budget>{budget} words each</budget>\n" + "\n".join(
            f'<rationale n="{i}">{plain(r)}</rationale>' for i, r in enumerate(rationales, start=1)
        )
        try:
            result = llm.generate(shorten_step(), content, _Short, check=check)
        except LlmError:
            return None
        return [plain(r) for r in result.value.rationales]

    return shorten


def _cut_quote(text: str, words: int) -> str:
    """A verbatim start of the quote at a word boundary, plus "…"."""
    parts = text.removesuffix("…").split()
    if len(parts) <= words:
        return text
    return " ".join(parts[:words]).rstrip(",;:.–—-") + "…"


def fit(
    data: PulseData,
    settings: Settings,
    shorten: Callable[[Sequence[str], int], list[str] | None] | None = None,
) -> Rendered:
    """Render, trimming in the order of §4.6; fail if still over the limit (EC-RN-01).

    Shortening the rationales aims for ``target_words``. The steps that remove
    content (rationales, trends, quote endings) run only while over ``max_words``.
    """
    target, limit = settings.pulse.target_words, settings.pulse.max_words
    steps: list[str] = []

    def result(current: PulseData) -> Rendered:
        text = render_text(current)
        return Rendered(current, text, render_markdown(current), word_count(text), steps)

    current = data
    rendered = result(current)
    if rendered.words <= target:
        return rendered

    # Step 1: shorter action rationales (Gemini, with a word budget), else none at all.
    over = rendered.words - target
    rationales = [a.rationale for a in current.actions]
    longest = max((word_count(r) for r in rationales), default=0)
    budget = max(4, longest - math.ceil(over / len(rationales or [1])))
    shorter = shorten(rationales, budget) if shorten and any(rationales) else None
    if shorter is not None:
        steps.append("rationales_shortened")
        current = replace(
            current,
            actions=tuple(
                replace(a, rationale=s) for a, s in zip(current.actions, shorter, strict=True)
            ),
        )
        rendered = result(current)
    if rendered.words > limit:
        steps.append("rationales_dropped")
        current = replace(current, actions=tuple(replace(a, rationale="") for a in current.actions))
        rendered = result(current)

    # Step 2: no trend text on the theme lines.
    if rendered.words > limit:
        steps.append("trends_dropped")
        current = replace(current, show_trends=False)
        rendered = result(current)

    # Step 3: shorter quotes, keeping a verbatim start.
    if rendered.words > limit:
        steps.append("quotes_shortened")
        words = max(QUOTE_TRIM_WORDS, MIN_WORDS)
        current = replace(
            current,
            quotes=tuple(replace(q, text=_cut_quote(q.text, words)) for q in current.quotes),
        )
        rendered = result(current)

    if rendered.words > limit:
        raise RenderError(
            f"the pulse is {rendered.words} words after every trimming step; the limit is "
            f"{limit} (EC-RN-01)"
        )
    return rendered


# ---------------------------------------------------------------- checks


def validate(rendered: Rendered, ranking: Ranking, settings: Settings) -> None:
    """Counts, shares, length and a PII scan of the whole text (§3.9)."""
    data = rendered.data
    if not 1 <= len(data.themes) <= 3:
        raise RenderError(f"{len(data.themes)} themes in the pulse; 1 to 3 are allowed")
    if len(data.quotes) > 3:
        raise RenderError(f"{len(data.quotes)} quotes in the pulse; at most 3 are allowed")
    if len(data.actions) != 3:
        raise RenderError(f"{len(data.actions)} action ideas; exactly 3 are needed")
    total = sum(t.share for t in ranking.themes) + ranking.unassigned_share
    if total > 1.0 + 1e-9:
        raise RenderError(f"theme shares add up to {total:.2%}, over 100% (EC-RN-07)")
    for text in (rendered.text, rendered.markdown):
        if word_count(text) > settings.pulse.max_words:
            raise RenderError("the pulse is over the word limit (EC-RN-01)")
    cleaned = scrub(rendered.text)
    if cleaned.redaction_count:
        kinds = ", ".join(sorted(cleaned.kinds))
        raise RenderError(f"the PII scan of the final pulse found something ({kinds})")


# ---------------------------------------------------------------- outputs


def _frontend_trend(trend: str) -> str | None:
    return None if trend == "new" else trend


def pulse_json(
    rendered: Rendered,
    ranking: Ranking,
    quotes: QuoteReport,
    actions: ActionReport,
    taxonomy: Taxonomy,
    extra: dict[str, Any] | None = None,
    generated_at: datetime | None = None,
    doc_url: str | None = None,
    max_words: int = 250,
) -> dict[str, Any]:
    """The pulse for the front end (``src/lib/types.ts``), plus everything behind it."""
    data = rendered.data
    generated = (generated_at or datetime.now(tz=UTC)).astimezone(IST)
    themes = sorted(ranking.themes, key=lambda t: (-t.reviews, t.id))

    def theme(t: ThemeStats) -> dict[str, Any]:
        return {
            "id": t.id,
            "name": t.name,
            "reviews": t.reviews,
            "share": t.share,
            "trend": _frontend_trend(t.trend),
            "emotions": t.emotions,
        }

    return {
        "week": data.week.label,
        "week_start": data.week.monday.isoformat(),
        "week_end": data.week.sunday.isoformat(),
        "generated_at": generated.isoformat(timespec="seconds"),
        "reviews_in_week": data.reviews,
        "word_count": rendered.words,
        "max_words": max_words,
        "themes": [theme(t) for t in themes if t.reviews > 0],
        "top_theme_ids": [t.id for t in data.themes],
        "quotes": [
            {"theme_id": q.theme_id, "text": q.text, "rating": q.rating} for q in data.quotes
        ],
        "actions": [
            {"theme_id": a.theme_id, "text": a.title, "rationale": a.rationale, "owner": a.owner}
            for a in data.actions
        ],
        "emotions": ranking.emotions,
        "notes": list(data.notes),
        "doc_url": doc_url,
        "text": rendered.text,
        "audit": {
            "taxonomy_version": taxonomy.version,
            "prompt_versions": {"actions": actions.prompt_version},
            "trimming": rendered.trimming,
            "ranking": ranking.to_dict(),
            "quotes": quotes.to_dict(),  # without review text: the quotes are above
            "actions": actions.to_dict(),
            "flags": list(dict.fromkeys(ranking.flags + quotes.flags + actions.flags)),
            **(extra or {}),
        },
    }


def save(rendered: Rendered, data: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    """``output/pulse-YYYY-Www.md``, ``.txt`` (the email body) and ``.json``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = out_dir / f"pulse-{rendered.data.week.label}"
    paths = {
        "markdown": stem.with_suffix(".md"),
        "text": stem.with_suffix(".txt"),
        "json": stem.with_suffix(".json"),
    }
    paths["markdown"].write_text(rendered.markdown, encoding="utf-8")
    paths["text"].write_text(rendered.text, encoding="utf-8")
    paths["json"].write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return paths


# ---------------------------------------------------------------- CSV safety


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value: Any) -> Any:
    """A cell a spreadsheet won't run as a formula (EC-SEC-06)."""
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def write_csv(rows: Iterable[Sequence[Any]], handle: io.TextIOBase | Any) -> None:
    writer = csv.writer(handle)
    for row in rows:
        writer.writerow([csv_safe(v) for v in row])
