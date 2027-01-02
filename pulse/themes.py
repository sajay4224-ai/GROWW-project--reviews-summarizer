"""Theme discovery and assignment (architecture §3.4–3.5, plan Phase 5).

Two Gemini steps:

1. **Discovery** reads a stratified sample of the window's reviews and the
   current taxonomy, and proposes at most 5 themes. The current themes are kept
   unless the reviews clearly call for a change; any change makes a new
   taxonomy version, with stable theme IDs (EC-TH-03). A pinned taxonomy skips
   discovery (EC-TH-10).
2. **Assignment** gives every themable review in the window one primary theme
   (or ``unassigned``) and a sentiment, in batches of about 100. Results are
   cached per taxonomy version, so reruns don't reclassify (EC-LLM-10).

Reviews are sent with short batch-local ids (``r1``, ``r2`` …) instead of their
64-character hashes: fewer tokens, and fewer ways to get an id wrong. Nothing
here logs or returns review text.
"""

from __future__ import annotations

import random
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pulse.config import Settings, Taxonomy, Theme
from pulse.llm import (
    LlmClient,
    OutputCheckError,
    SafetyBlockError,
    Step,
    Usage,
    reviews_block,
)
from pulse.logs import get_logger
from pulse.models import Review
from pulse.prompts import load_prompt
from pulse.store import ReviewStore, Window, for_assignment
from pulse.weeks import Week

log = get_logger(__name__)

UNASSIGNED = "unassigned"
SENTIMENTS = ("positive", "negative", "mixed", "neutral")
SAMPLE_SIZE = 300
BATCH_SIZE = 100
SAMPLE_CHARS = 600  # discovery needs the gist, not the whole review
_THEME_ID = r"^[a-z][a-z0-9_]{1,40}$"
_WORD = re.compile(r"[a-z0-9]+")


class ThemingError(Exception):
    """Discovery or assignment can't go on: the run fails with FAILED_ANALYSIS."""


# ---------------------------------------------------------------- answer schemas


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ProposedTheme(_Answer):
    id: Annotated[str, Field(pattern=_THEME_ID)]
    name: Annotated[str, Field(min_length=1, max_length=60)]
    description: Annotated[str, Field(min_length=1, max_length=300)]
    example_review_ids: Annotated[list[str], Field(max_length=5)] = []
    key_terms: Annotated[list[str], Field(max_length=8)] = []


class Proposal(_Answer):
    themes: Annotated[list[ProposedTheme], Field(min_length=1, max_length=5)]  # EC-TH-01
    changed: bool
    reason: Annotated[str, Field(max_length=300)] = ""


class AssignedReview(_Answer):
    review_id: str
    theme_id: str
    sentiment: Literal["positive", "negative", "mixed", "neutral"]


class Assignments(_Answer):
    items: list[AssignedReview]


# ---------------------------------------------------------------- steps


def discovery_step() -> Step:
    return Step(
        name="theme_discovery",
        prompt=load_prompt("discover"),
        tier="reasoning",
        max_output_tokens=8192,
        thinking_budget=2048,
    )


def assignment_step() -> Step:
    return Step(
        name="theme_assignment",
        prompt=load_prompt("assign"),
        tier="bulk",
        max_output_tokens=8192,
        temperature=0.0,
        thinking_budget=0,
    )


# ---------------------------------------------------------------- results


@dataclass
class ThemingReport:
    """What theming did in one run: counts, versions and flags, never review text."""

    taxonomy_version: int = 0
    pinned: bool = False
    discovered: bool = False
    taxonomy_changed: bool = False
    change_reason: str = ""
    old_assignments_cleared: int = 0
    reviews_to_theme: int = 0
    cached: int = 0
    newly_assigned: int = 0
    unassigned: int = 0
    invented_ids_discarded: int = 0
    resent: int = 0
    safety_isolated: int = 0
    calls: int = 0
    tokens: int = 0
    shares: dict[str, float] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)

    def add_usage(self, usage: Usage) -> None:
        self.calls += 1
        self.tokens += usage.total_tokens

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))


# ---------------------------------------------------------------- sampling


def stratified_sample(
    reviews: Sequence[Review], size: int = SAMPLE_SIZE, seed: int = 0
) -> list[Review]:
    """About ``size`` reviews, balanced across (week, star rating) groups.

    Groups are visited in turn, one review at a time, so a week or a rating with
    many reviews can't crowd out the rest. The order inside each group is
    shuffled with a fixed seed, so the same window gives the same sample.
    """
    groups: dict[tuple[str, int], list[Review]] = defaultdict(list)
    for review in sorted(reviews, key=lambda r: r.review_id):
        groups[(Week.containing(review.review_date).label, review.rating)].append(review)
    rng = random.Random(seed)  # noqa: S311 - sampling, not security
    queues = []
    for key in sorted(groups):
        items = groups[key]
        rng.shuffle(items)
        queues.append(items)
    sample: list[Review] = []
    while len(sample) < size and any(queues):
        for queue in queues:
            if queue and len(sample) < size:
                sample.append(queue.pop())
    return sample


def _review_text(review: Review, max_chars: int) -> str:
    text = f"{review.title}. {review.text}" if review.title else review.text
    return for_assignment(text, max_chars)


def _local_ids(reviews: Sequence[Review]) -> dict[str, Review]:
    return {f"r{i}": review for i, review in enumerate(reviews, start=1)}


# ---------------------------------------------------------------- discovery


def _themes_block(taxonomy: Taxonomy | None) -> str:
    if taxonomy is None or not taxonomy.themes:
        return "<current_themes>none yet</current_themes>"
    lines = [
        f"- id: {t.id}\n  name: {t.name}\n  description: {t.description}" for t in taxonomy.themes
    ]
    return "<current_themes>\n" + "\n".join(lines) + "\n</current_themes>"


def _check_proposal(max_themes: int) -> Callable[[Proposal], None]:
    def check(value: Proposal) -> None:
        if len(value.themes) > max_themes:
            raise OutputCheckError(f"{len(value.themes)} themes; at most {max_themes} allowed")
        ids = [t.id for t in value.themes]
        if len(set(ids)) != len(ids):
            raise OutputCheckError("theme ids are not unique")
        names = [t.name.strip().lower() for t in value.themes]
        if len(set(names)) != len(names):
            raise OutputCheckError("theme names are not unique")
        if any(t.id == UNASSIGNED for t in value.themes):
            raise OutputCheckError(f"'{UNASSIGNED}' can't be a theme id")
        if any(not t.description.strip() or not t.name.strip() for t in value.themes):
            raise OutputCheckError("a theme has an empty name or description")

    return check


def discover(
    llm: LlmClient,
    sample: Sequence[Review],
    current: Taxonomy | None,
    settings: Settings,
    report: ThemingReport,
    note: str = "",
) -> tuple[list[Theme], bool, str]:
    """Ask Gemini for at most ``max_themes`` themes. Returns (themes, changed, reason)."""
    if not sample:
        raise ThemingError("no themable reviews in the window to discover themes from")
    local = _local_ids(sample)
    content = (
        _themes_block(current)
        + (f"\n<note>{note}</note>" if note else "")
        + "\n\n"
        + reviews_block((rid, _review_text(r, SAMPLE_CHARS)) for rid, r in local.items())
    )
    try:
        result = llm.generate(
            discovery_step(), content, Proposal, check=_check_proposal(settings.themes.max_themes)
        )
    except SafetyBlockError as exc:
        raise ThemingError(
            f"theme discovery was blocked by Gemini's safety filter ({exc})"
        ) from exc
    report.add_usage(result.usage)
    themes = [
        Theme(
            id=t.id,
            name=t.name.strip(),
            description=t.description.strip(),
            # Example ids that weren't in the sample are discarded (EC-TH-08).
            example_review_ids=list(
                dict.fromkeys(local[i].review_id for i in t.example_review_ids if i in local)
            )[:5],
            key_terms=list(dict.fromkeys(k.strip().lower() for k in t.key_terms if k.strip()))[:8],
        )
        for t in result.value.themes
    ]
    return themes, result.value.changed, result.value.reason.strip()


def resolve_taxonomy(
    store: ReviewStore,
    seed: Taxonomy,
    window: Window,
    llm: LlmClient,
    settings: Settings,
    report: ThemingReport,
) -> Taxonomy:
    """The taxonomy for this run: pinned, or discovered and versioned (§4.3).

    ``seed`` is ``config/themes.json``. It starts the store's history, and when
    it is pinned it is used as it is.
    """
    stored = store.latest_taxonomy()
    if seed.pinned:
        report.pinned = True
        if stored is None or not stored.same_themes(seed) or stored.version < seed.version:
            version = max(seed.version, (stored.version + 1) if stored else 0)
            pinned = seed.model_copy(update={"version": version})
            store.save_taxonomy(pinned)
            report.taxonomy_changed = stored is not None
            stored = pinned
        report.taxonomy_version = stored.version
        return stored

    if stored is None or (seed.version > stored.version and seed.themes):
        store.save_taxonomy(seed)
        stored = seed

    note = ""
    if stored.themes and store.needs_rediscovery(stored.version):
        report.flags.append("rediscovery_forced")  # EC-TH-06
        note = (
            "In the last run, more than "
            f"{settings.themes.unassigned_flag_share:.0%} of reviews fit none of the current "
            "themes. Check whether a theme is missing or too narrow."
        )
    sample = stratified_sample(window.for_theming)
    themes, changed, reason = discover(
        llm, sample, stored if stored.themes else None, settings, report, note
    )
    report.discovered = True
    proposed = Taxonomy(
        version=stored.version,
        pinned=False,
        prompt_version=discovery_step().prompt.tag,
        created_at=stored.created_at,
        themes=themes,
    )
    if stored.themes and proposed.same_themes(stored):
        # Same themes: keep the version, refresh examples and key terms for the overlap check.
        kept = stored.model_copy(update={"themes": _merge_examples(stored.themes, themes)})
        store.save_taxonomy(kept)
        report.taxonomy_version = kept.version
        return kept

    new = proposed.model_copy(
        update={
            "version": stored.version + 1,
            "created_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        }
    )
    store.save_taxonomy(new)
    report.taxonomy_version = new.version
    report.taxonomy_changed = True
    report.change_reason = reason if stored.themes else "first taxonomy"
    report.old_assignments_cleared = store.clear_old_assignments(
        (r.review_id for r in window.reviews), keep_version=new.version
    )  # EC-TH-11
    report.flags.append("taxonomy_changed")
    log.info(
        "new taxonomy version",
        extra={"fields": {"version": new.version, "themes": new.ids(), "changed": changed}},
    )
    return new


def _merge_examples(kept: Sequence[Theme], fresh: Sequence[Theme]) -> list[Theme]:
    by_id = {t.id: t for t in fresh}
    return [
        t.model_copy(
            update={
                "example_review_ids": by_id[t.id].example_review_ids or t.example_review_ids,
                "key_terms": by_id[t.id].key_terms or t.key_terms,
            }
        )
        for t in kept
    ]


# ---------------------------------------------------------------- assignment


def _taxonomy_block(taxonomy: Taxonomy) -> str:
    lines = [f"- {t.id}: {t.name}. {t.description}" for t in taxonomy.themes]
    lines.append(f"- {UNASSIGNED}: no theme fits.")
    return "<themes>\n" + "\n".join(lines) + "\n</themes>"


@dataclass
class _Outcome:
    theme_id: str | None
    sentiment: str | None


class Assigner:
    """Assigns one batch at a time, with the checks of §4.3 (EC-TH-07 … 09, EC-LLM-03)."""

    def __init__(
        self, llm: LlmClient, taxonomy: Taxonomy, settings: Settings, report: ThemingReport
    ):
        self.llm = llm
        self.taxonomy = taxonomy
        self.theme_ids = set(taxonomy.ids())
        self.max_chars = settings.filtering.max_chars_for_assignment
        self.report = report
        self.step = assignment_step()
        self.header = _taxonomy_block(taxonomy)

    def assign(self, batch: Sequence[Review]) -> dict[str, _Outcome]:
        """Outcomes by hashed review id, for every review in ``batch``."""
        results: dict[str, _Outcome] = {}
        retry = self._ask(batch, results)
        if retry:
            self.report.resent += len(retry)
            still = self._ask(retry, results)
            for review in still:  # twice missing or invalid: unassigned (EC-TH-08, EC-TH-09)
                results[review.review_id] = _Outcome(None, None)
        return results

    def _ask(self, batch: Sequence[Review], results: dict[str, _Outcome]) -> list[Review]:
        """One call (split on a safety block). Returns the reviews to send again."""
        local = _local_ids(batch)
        content = (
            self.header
            + "\n\n"
            + reviews_block((rid, _review_text(r, self.max_chars)) for rid, r in local.items())
        )
        try:
            result = self.llm.generate(self.step, content, Assignments)
        except SafetyBlockError:
            return self._split(batch, results)
        self.report.add_usage(result.usage)
        answered: set[str] = set()
        retry: list[Review] = []
        for item in result.value.items:
            rid = item.review_id.strip()
            review = local.get(rid)
            if review is None:
                self.report.invented_ids_discarded += 1
                continue
            if rid in answered:
                continue  # a second answer for the same review: the first one counts
            answered.add(rid)
            theme = item.theme_id.strip()
            if theme == UNASSIGNED:
                results[review.review_id] = _Outcome(None, item.sentiment)
            elif theme in self.theme_ids:
                results[review.review_id] = _Outcome(theme, item.sentiment)
            else:
                retry.append(review)
        retry.extend(r for rid, r in local.items() if rid not in answered)
        return retry

    def _split(self, batch: Sequence[Review], results: dict[str, _Outcome]) -> list[Review]:
        """Halve a blocked batch until the blocked review is alone; it is unassigned (EC-LLM-03)."""
        if len(batch) == 1:
            self.report.safety_isolated += 1
            results[batch[0].review_id] = _Outcome(None, None)
            return []
        middle = len(batch) // 2
        return self._ask(batch[:middle], results) + self._ask(batch[middle:], results)


# ---------------------------------------------------------------- checks after assignment


def _terms(theme: Theme) -> set[str]:
    words: set[str] = set()
    for term in theme.key_terms:
        words.update(_WORD.findall(term.lower()))
    return words


def overlap_flags(taxonomy: Taxonomy, share: float) -> list[str]:
    """Two themes sharing over ``share`` of their key terms or examples (EC-TH-02)."""
    flags = []
    themes = taxonomy.themes
    for i, a in enumerate(themes):
        for b in themes[i + 1 :]:
            for left, right in (
                (_terms(a), _terms(b)),
                (set(a.example_review_ids), set(b.example_review_ids)),
            ):
                smaller = min(len(left), len(right))
                if smaller and len(left & right) / smaller > share:
                    flags.append(f"themes_overlap:{a.id}+{b.id}")
                    break
    return flags


def quality_flags(
    shares: dict[str, float], unassigned_share: float, settings: Settings, pinned: bool
) -> list[str]:
    flags = []
    if unassigned_share > settings.themes.unassigned_flag_share:
        # EC-TH-06 (pinned: EC-TH-10, the team's choice is kept and only flagged)
        flags.append("pinned_taxonomy_unassigned_high" if pinned else "unassigned_high")
    for theme_id, value in shares.items():
        if value > settings.themes.dominant_theme_share:
            flags.append(f"dominant_theme:{theme_id}")  # EC-TH-04
    return flags


# ---------------------------------------------------------------- cost estimate


def estimate(window: Window, settings: Settings, cached: int = 0) -> dict[str, int]:
    """Rough calls and tokens for theming this window, without calling Gemini.

    Tokens are taken as characters / 4, plus each prompt's fixed part, plus about
    25 output tokens per assigned review. Good enough to check the run budget.
    """
    reviews = window.for_theming
    pending = max(len(reviews) - cached, 0)
    fixed = 700  # preamble, task and theme list, per call
    sample = stratified_sample(reviews)
    discovery = fixed + sum(len(_review_text(r, SAMPLE_CHARS)) for r in sample) // 4 + 3000
    chars = sum(len(_review_text(r, settings.filtering.max_chars_for_assignment)) for r in reviews)
    per_review_in = (chars // max(len(reviews), 1)) // 4 + 12
    batches = -(-pending // BATCH_SIZE)
    assignment = batches * fixed + pending * (per_review_in + 25)
    return {
        "reviews_to_theme": len(reviews),
        "cached": min(cached, len(reviews)),
        "discovery_calls": 1,
        "assignment_calls": batches,
        "tokens_discovery": discovery,
        "tokens_assignment": assignment,
        "tokens_total": discovery + assignment,
        "run_budget": settings.llm.max_tokens_per_run,
    }


# ---------------------------------------------------------------- the whole step


def theme_window(
    store: ReviewStore,
    window: Window,
    llm: LlmClient,
    settings: Settings,
    seed: Taxonomy,
    batch_size: int = BATCH_SIZE,
) -> ThemingReport:
    """Resolve the taxonomy, then assign every uncached themable review in the window."""
    report = ThemingReport()
    taxonomy = resolve_taxonomy(store, seed, window, llm, settings, report)
    reviews = window.for_theming
    report.reviews_to_theme = len(reviews)
    cached = store.assignments(taxonomy.version, (r.review_id for r in reviews))
    report.cached = len(cached)
    pending = [r for r in reviews if r.review_id not in cached]  # EC-LLM-10

    assigner = Assigner(llm, taxonomy, settings, report)
    prompt_version = assignment_step().prompt.tag
    for start in range(0, len(pending), batch_size):
        outcomes = assigner.assign(pending[start : start + batch_size])
        rows = [
            {"review_id": rid, "theme_id": o.theme_id, "sentiment": o.sentiment}
            for rid, o in outcomes.items()
        ]
        # Saved after each batch, so an interrupted run resumes where it stopped.
        store.save_assignments(rows, taxonomy.version, prompt_version)
        report.newly_assigned += len(rows)
        log.info(
            "assignment batch saved",
            extra={"fields": {"done": report.newly_assigned, "of": len(pending)}},
        )

    final = store.assignments(taxonomy.version, (r.review_id for r in reviews))
    counts = Counter(a["theme_id"] or UNASSIGNED for a in final.values())
    total = sum(counts.values())
    report.unassigned = counts.get(UNASSIGNED, 0)
    report.shares = {
        t: round(counts.get(t, 0) / total, 4) if total else 0.0
        for t in [*taxonomy.ids(), UNASSIGNED]
    }
    unassigned_share = report.unassigned / total if total else 0.0
    themed = {t: report.shares[t] for t in taxonomy.ids()}
    report.flags += quality_flags(themed, unassigned_share, settings, taxonomy.pinned)
    report.flags += overlap_flags(taxonomy, settings.themes.overlap_flag_share)
    if "unassigned_high" in report.flags:
        store.set_needs_rediscovery(taxonomy.version)
    log.info(
        "theming done",
        extra={"fields": {k: v for k, v in report.to_dict().items() if k != "shares"}},
    )
    return report
