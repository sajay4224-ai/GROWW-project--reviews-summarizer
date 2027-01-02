"""Action ideas (architecture §3.8, plan Phase 7).

Gemini writes exactly 3 ideas from the top themes' numbers and a few of their
reviews. Code checks them (EC-AC-01 … 05): each names a top theme, is specific
(at least 6 words, not just a generic phrase), and differs from the others;
every top theme gets at least one. A failed check is resent once, then the run
fails (``FAILED_ANALYSIS``). Ideas that promise something or mention a regulator
are kept but flagged for the reader (EC-AC-04).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pulse.config import Settings, Taxonomy
from pulse.llm import LlmClient, LlmError, OutputCheckError, Step, reviews_block
from pulse.logs import get_logger
from pulse.prompts import load_prompt
from pulse.quotes import candidates
from pulse.rank import Ranking
from pulse.store import Window
from pulse.weeks import Week

log = get_logger(__name__)

ACTIONS_PER_PULSE = 3
SAMPLES_PER_THEME = 5
MIN_WORDS = 6
MAX_OVERLAP = 0.6

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "for",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "into",
        "it",
        "its",
        "is",
        "are",
        "be",
        "this",
        "that",
        "these",
        "their",
        "users",
        "user",
        "app",
        "groww",
        "so",
        "as",
        "more",
        "better",
    ]
)
GENERIC = (
    "improve the app",
    "improve app",
    "improve user experience",
    "improve the user experience",
    "improve customer support",
    "improve support",
    "fix bugs",
    "fix the bugs",
    "fix issues",
    "fix the issues",
    "listen to users",
    "listen to customers",
    "make the app better",
    "make it faster",
    "improve performance",
    "enhance the app",
)
_REVIEW_WORDS = re.compile(
    r"\b(?:guarantee\w*|refund\w* within|within \d+ (?:hours?|days?)|promise\w*|compensat\w*|"
    r"sebi|rbi|legal\w*|lawsuit|compliance|regulat\w*)\b",
    re.I,
)


class ActionError(Exception):
    """No usable action ideas after a retry: the run fails with FAILED_ANALYSIS."""


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ActionIdea(_Answer):
    theme_id: str
    title: Annotated[str, Field(min_length=1, max_length=200)]
    rationale: Annotated[str, Field(min_length=1, max_length=300)]
    owner_hint: Literal["Product", "Support", "Engineering"]


class ActionIdeas(_Answer):
    items: Annotated[list[ActionIdea], Field(min_length=3, max_length=3)]  # EC-AC-01


def action_step() -> Step:
    return Step(
        name="actions",
        prompt=load_prompt("actions"),
        tier="reasoning",
        max_output_tokens=4096,
        thinking_budget=1024,
    )


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _content(text: str) -> set[str]:
    return {w for w in _words(text) if w not in _STOP}


def is_generic(title: str) -> bool:
    """Too short, or nothing left once generic phrases are taken out (EC-AC-02)."""
    if len(_words(title)) < MIN_WORDS:
        return True
    rest = " ".join(_words(title))
    for phrase in GENERIC:
        rest = rest.replace(phrase, " ")
    return len(_content(rest)) < 3


def overlap(a: str, b: str) -> float:
    left, right = _content(a), _content(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def check_ideas(top: Sequence[str]) -> Any:
    def check(value: ActionIdeas) -> None:
        items = value.items
        if len(items) != ACTIONS_PER_PULSE:
            raise OutputCheckError(f"{len(items)} ideas; exactly 3 are needed")
        for item in items:
            if item.theme_id not in top:
                raise OutputCheckError("an idea names a theme that isn't in the top themes")
            if is_generic(item.title):
                raise OutputCheckError("an idea is too short or too generic")
        missing = set(top) - {i.theme_id for i in items}
        if missing:
            raise OutputCheckError("a top theme has no idea")
        for i, a in enumerate(items):
            for b in items[i + 1 :]:
                if overlap(a.title, b.title) > MAX_OVERLAP:
                    raise OutputCheckError("two ideas are nearly the same")  # EC-AC-05

    return check


@dataclass
class ActionReport:
    ideas: list[ActionIdea] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    calls: int = 0
    tokens: int = 0
    prompt_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ideas": [i.model_dump() for i in self.ideas],
            "flags": self.flags,
            "calls": self.calls,
            "tokens": self.tokens,
            "prompt_version": self.prompt_version,
        }


def _themes_block(ranking: Ranking, taxonomy: Taxonomy) -> str:
    descriptions = {t.id: t.description for t in taxonomy.themes}
    lines = []
    for rank_no, theme_id in enumerate(ranking.top, start=1):
        t = ranking.theme(theme_id)
        trend = {"up": "rising", "down": "falling", "flat": "steady", "new": "new"}[t.trend]
        if t.change is not None:
            trend += f" ({t.change:+.0%} against the usual week)"
        lines.append(
            f"- id: {t.id}\n  rank: {rank_no}\n  name: {t.name}\n"
            f"  description: {descriptions.get(t.id, '')}\n"
            f"  reviews: {t.reviews} ({t.share:.0%} of themed reviews)\n"
            f"  average rating: {t.average_rating}\n  negative: {t.negative_share:.0%}\n"
            f"  trend: {trend}"
            + (f"\n  spike days: {', '.join(t.spike_dates)}" if t.spike_dates else "")
        )
    period = ", ".join(ranking.period)
    return f'<top_themes period="{period}">\n' + "\n".join(lines) + "\n</top_themes>"


def suggest_actions(
    llm: LlmClient,
    window: Window,
    ranking: Ranking,
    assignments: dict[str, dict[str, Any]],
    taxonomy: Taxonomy,
    settings: Settings,
) -> ActionReport:
    if not ranking.top:
        raise ActionError("no top themes to base action ideas on")
    theme_of = {rid: a.get("theme_id") for rid, a in assignments.items()}
    period = [Week.parse(w) for w in ranking.period]
    parts = [_themes_block(ranking, taxonomy)]
    for theme_id in ranking.top:
        sample = candidates(
            window.for_theming, theme_id, theme_of, period, set(), SAMPLES_PER_THEME
        )
        block = reviews_block((f"{theme_id}_{i}", r.text) for i, r in enumerate(sample, start=1))
        parts.append(f'<theme_reviews theme="{theme_id}">\n{block}\n</theme_reviews>')
    step = action_step()
    try:
        result = llm.generate(step, "\n\n".join(parts), ActionIdeas, check=check_ideas(ranking.top))
    except LlmError as exc:
        raise ActionError(
            f"action ideas failed the checks twice or weren't returned ({exc})"
        ) from exc
    order = {t: i for i, t in enumerate(ranking.top)}
    ideas = sorted(result.value.items, key=lambda i: order[i.theme_id])
    report = ActionReport(
        ideas=ideas,
        calls=result.attempts,
        tokens=result.usage.total_tokens,
        prompt_version=result.prompt_version,
    )
    for n, idea in enumerate(ideas, start=1):
        for match in _REVIEW_WORDS.finditer(f"{idea.title} {idea.rationale}"):
            report.flags.append(f"action_review:{n}:{match.group().lower()}")  # EC-AC-04
    report.flags = list(dict.fromkeys(report.flags))
    log.info(
        "action ideas written", extra={"fields": {"flags": report.flags, "calls": report.calls}}
    )
    return report
