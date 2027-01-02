"""Quote selection with the verbatim check (architecture §3.7 and §4.5, plan Phase 7).

Gemini only *chooses*: a review and a snippet from it. Code decides whether the
snippet is published, and the published text always comes from the stored,
scrubbed review, never from Gemini's answer:

1. the review is one of this theme's candidates (EC-Q-03);
2. the snippet is an exact substring of the review, after normalizing only
   whitespace and quotation marks (EC-Q-01, EC-Q-02, EC-Q-04);
3. at most ``max_words`` words, or cut at a sentence or clause boundary with
   "…" (EC-Q-07);
4. the PII rules find nothing new, and a small Gemini check finds no personal
   data (EC-Q-05);
5. at most ``max_redactions`` ``[redacted]`` tokens (EC-PII-09);
6. the review isn't quoted for another theme already (EC-Q-06).

Profanity is masked (``f***``), the only change ever made to a quote (EC-Q-08).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pulse.config import Settings, Taxonomy
from pulse.llm import LlmClient, LlmOutputError, SafetyBlockError, Step, reviews_block
from pulse.logs import get_logger
from pulse.models import Review
from pulse.privacy import REDACTED, scrub
from pulse.prompts import load_prompt
from pulse.rank import Ranking
from pulse.store import Window
from pulse.weeks import Week

log = get_logger(__name__)

MIN_WORDS = 5
QUOTES_PER_PULSE = 3

# ---------------------------------------------------------------- normalizing

_DOUBLE = dict.fromkeys(map(ord, "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb"), '"')
_SINGLE = dict.fromkeys(map(ord, "\u2018\u2019\u201a\u201b\u2032"), "'")
_SPACES = re.compile(r"\s+")
_WORDS = re.compile(r"\S+")


def normalize(text: str) -> str:
    """Only whitespace and quotation marks: anything else must match as written (EC-Q-04)."""
    return _SPACES.sub(" ", text.translate(_DOUBLE).translate(_SINGLE)).strip()


def word_count(text: str) -> int:
    return len(_WORDS.findall(text))


def _strip_wrapping(snippet: str) -> str:
    """Quotation marks or an ellipsis Gemini put around the snippet, not in the review."""
    value = normalize(snippet)
    for _ in range(2):
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].strip()
        value = re.sub(r"^(?:\.\.\.|…)\s*|\s*(?:\.\.\.|…)$", "", value)
    return value


# ---------------------------------------------------------------- cutting


_BOUNDARY = re.compile(r"[.!?;:,](?=\s)|\s[-–—]\s")


def cut(text: str, max_words: int) -> str | None:
    """``text`` cut to at most ``max_words`` words at a sentence or clause end, plus "…".

    The kept part is a verbatim prefix. ``None`` when no boundary leaves at
    least ``MIN_WORDS`` words (EC-Q-07).
    """
    if word_count(text) <= max_words:
        return text
    words = list(_WORDS.finditer(text))
    limit = words[max_words - 1].end()
    best = None
    for match in _BOUNDARY.finditer(text, 0, limit + 1):
        prefix = text[: match.start() + (1 if match.group().strip() in ".!?" else 0)].rstrip()
        if word_count(prefix) >= MIN_WORDS:
            best = prefix
    if best is None:
        return None
    return best.rstrip(".,;:–—- ") + "…"


def first_sentence(text: str) -> str:
    match = re.search(r"[.!?](?=\s|$)", text)
    return text[: match.end()] if match else text


# ---------------------------------------------------------------- profanity and review flags

_PROFANITY = re.compile(
    r"\b(?:fuck\w*|f\*+k\w*|shit\w*|bullshit|bitch\w*|bastard\w*|asshole\w*|arsehole\w*|"
    r"dick(?:head)?s?|crap|damn|wtf|chutiya\w*|madarchod\w*|bhenchod\w*|behenchod\w*|"
    r"bsdk|harami\w*|kamine?|saala|sala)\b",
    re.IGNORECASE,
)


def mask_profanity(text: str) -> tuple[str, bool]:
    """``f***``: the first letter kept, the rest masked (EC-Q-08)."""
    masked = _PROFANITY.sub(lambda m: m.group()[0] + "*" * 3, text)
    return masked, masked != text


_REVIEW_FLAGS = {
    "regulator": re.compile(r"\b(?:sebi|rbi|npci|amfi|ombudsman)\b", re.I),
    "fraud_claim": re.compile(
        r"\b(?:fraud\w*|scam\w*|cheat\w*|chor|looted|theft|stole\w*)\b", re.I
    ),
    "competitor": re.compile(
        r"\b(?:zerodha|upstox|angel\s?one|paytm\s?money|dhan|5\s?paisa|indmoney|"
        r"kuvera|fyers|icici\s?direct|hdfc\s?sky|sharekhan)\b",
        re.I,
    ),
}


def review_flags(text: str) -> list[str]:
    """Allowed in a quote, but the reader should check it before sending (EC-Q-11)."""
    return [name for name, pattern in _REVIEW_FLAGS.items() if pattern.search(text)]


# ---------------------------------------------------------------- schemas and steps


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")


class QuoteChoice(_Answer):
    review_id: str
    snippet: str = Field(min_length=1, max_length=400)


class PiiVerdict(_Answer):
    contains_personal_data: bool


def quote_step() -> Step:
    return Step(
        name="quote",
        prompt=load_prompt("quote"),
        tier="reasoning",
        max_output_tokens=1024,
        thinking_budget=0,
    )


def pii_step() -> Step:
    return Step(
        name="quote_pii_check",
        prompt=load_prompt("pii_check"),
        tier="bulk",
        max_output_tokens=128,
        temperature=0.0,
        thinking_budget=0,
    )


# ---------------------------------------------------------------- results


@dataclass
class Quote:
    theme_id: str
    review_id: str
    text: str  # as published: verbatim, maybe cut with "…" or masked
    rating: int
    source: str  # "gemini", "first_sentence"
    period: str  # "week" or "4_weeks"
    masked: bool = False
    flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))


@dataclass
class QuoteReport:
    quotes: list[Quote] = field(default_factory=list)
    rejected: dict[str, int] = field(default_factory=dict)  # reason → count
    missing: list[str] = field(default_factory=list)  # why the pulse has fewer quotes
    calls: int = 0
    tokens: int = 0

    def reject(self, reason: str) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1

    @property
    def flags(self) -> list[str]:
        flags = [f"quote_review:{f}" for q in self.quotes for f in q.flags]
        if any(q.masked for q in self.quotes):
            flags.append("lightly_masked")
        if len(self.quotes) < QUOTES_PER_PULSE:
            flags.append(f"only_{len(self.quotes)}_quotes")
        return list(dict.fromkeys(flags))

    def to_dict(self, with_text: bool = False) -> dict[str, Any]:
        """``with_text=False`` for logs and run records: no review text."""
        quotes = [
            q.to_dict() if with_text else {k: v for k, v in q.to_dict().items() if k != "text"}
            for q in self.quotes
        ]
        return {
            "quotes": quotes,
            "rejected": self.rejected,
            "missing": self.missing,
            "flags": self.flags,
            "calls": self.calls,
            "tokens": self.tokens,
        }


# ---------------------------------------------------------------- candidates


def candidates(
    reviews: Sequence[Review],
    theme_id: str,
    theme_of: dict[str, str | None],
    weeks: Sequence[Week],
    exclude: set[str],
    limit: int,
) -> list[Review]:
    """This theme's best quote sources in ``weeks``: no redactions first, then low rating,
    detail, recency (EC-PII-09); profanity after clean reviews (EC-Q-08)."""
    wanted = set(weeks)
    pool = [
        r
        for r in reviews
        if theme_of.get(r.review_id) == theme_id
        and r.review_id not in exclude
        and Week.containing(r.review_date) in wanted
        and word_count(r.text) >= MIN_WORDS
    ]
    pool.sort(
        key=lambda r: (
            r.redaction_count > 0,
            bool(_PROFANITY.search(r.text)),
            r.rating,
            -min(word_count(r.text), 60),
            -r.review_date.timestamp(),
            r.review_id,
        )
    )
    return pool[:limit]


# ---------------------------------------------------------------- the selector


class QuoteSelector:
    def __init__(
        self,
        llm: LlmClient,
        window: Window,
        ranking: Ranking,
        assignments: dict[str, dict[str, Any]],
        taxonomy: Taxonomy,
        settings: Settings,
    ) -> None:
        self.llm = llm
        self.window = window
        self.ranking = ranking
        self.theme_of = {rid: a.get("theme_id") for rid, a in assignments.items()}
        self.themes = {t.id: t for t in taxonomy.themes}
        self.settings = settings
        self.max_words = settings.quotes.max_words
        self.report = QuoteReport()
        self.quoted: set[str] = set()
        self.period = [Week.parse(w) for w in ranking.period]
        self.four_weeks = window.week.back(settings.ranking.low_volume_weeks)

    # -- checks

    def verify(self, review: Review, snippet: str) -> str | None:
        """The text to publish, or ``None`` (with the reason counted) if it fails a check."""
        if review.review_id in self.quoted:
            self.report.reject("already_quoted")  # EC-Q-06
            return None
        source = normalize(review.text)
        value = _strip_wrapping(snippet)
        if not value or value not in source:
            self.report.reject("not_verbatim")  # EC-Q-01, EC-Q-02
            return None
        if word_count(value) < MIN_WORDS and value != source:
            self.report.reject("too_short")
            return None
        text = cut(value, self.max_words)
        if text is None or text.removesuffix("…") not in source:
            self.report.reject("too_long")  # EC-Q-07
            return None
        if text.count(REDACTED) > self.settings.quotes.max_redactions:
            self.report.reject("redacted")  # EC-PII-09
            return None
        if scrub(text).text != text:
            self.report.reject("pii_rules")  # EC-Q-05
            return None
        if self._llm_finds_pii(text):
            self.report.reject("pii_llm")  # EC-Q-05
            return None
        return text

    def _llm_finds_pii(self, text: str) -> bool:
        try:
            result = self.llm.generate(pii_step(), reviews_block([("q1", text)]), PiiVerdict)
        except (SafetyBlockError, LlmOutputError):
            return True  # no clear answer: never publish it
        self._count(result)
        return result.value.contains_personal_data

    def _count(self, result: Any) -> None:
        self.report.calls += 1
        self.report.tokens += result.usage.total_tokens

    # -- one theme

    def _ask(self, theme_id: str, pool: Sequence[Review]) -> tuple[Review, str] | None:
        """Gemini chooses; one retry (EC-Q-01)."""
        local = {f"c{i}": r for i, r in enumerate(pool, start=1)}
        theme = self.themes[theme_id]
        header = (
            f"<theme>\nid: {theme.id}\nname: {theme.name}\n"
            f"description: {theme.description}\n</theme>"
        )
        content = header + "\n\n" + reviews_block((cid, r.text) for cid, r in local.items())
        for attempt in range(2):
            try:
                result = self.llm.generate(quote_step(), content, QuoteChoice)
            except (SafetyBlockError, LlmOutputError):
                self.report.reject("gemini_no_answer")
                return None
            self._count(result)
            review = local.get(result.value.review_id.strip())
            if review is None:
                self.report.reject("wrong_id")  # EC-Q-03
            else:
                text = self.verify(review, result.value.snippet)
                if text is not None:
                    return review, text
            if attempt == 0:
                content += (
                    "\n\n<note>The previous answer was rejected: the snippet must be copied "
                    "exactly from the review with the given id.</note>"
                )
        return None

    def _first_sentences(self, pool: Sequence[Review]) -> tuple[Review, str] | None:
        for review in pool:
            text = self.verify(review, first_sentence(normalize(review.text)))
            if text is not None:
                return review, text
        return None

    def _quote(self, theme_id: str, pool: Sequence[Review], label: str) -> Quote | None:
        if not pool:
            return None
        found = self._ask(theme_id, pool)
        source = "gemini"
        if found is None:
            found, source = self._first_sentences(pool), "first_sentence"
        if found is None:
            return None
        review, text = found
        published, masked = mask_profanity(text)
        self.quoted.add(review.review_id)
        return Quote(
            theme_id=theme_id,
            review_id=review.review_id,
            text=published,
            rating=review.rating,
            source=source,
            period=label,
            masked=masked,
            flags=review_flags(text),
        )

    def _pool(self, theme_id: str, weeks: Sequence[Week]) -> list[Review]:
        return candidates(
            self.window.for_theming,
            theme_id,
            self.theme_of,
            weeks,
            self.quoted,
            self.settings.quotes.candidates_per_theme,
        )

    def for_theme(self, theme_id: str) -> Quote | None:
        """The pulse period first, then the last 4 weeks of the same theme (EC-Q-09)."""
        quote = self._quote(theme_id, self._pool(theme_id, self.period), "week")
        if quote is None and self.four_weeks != self.period:
            quote = self._quote(theme_id, self._pool(theme_id, self.four_weeks), "4_weeks")
        return quote

    # -- the pulse

    def select(self) -> QuoteReport:
        """Three quotes: one per top theme; extras and fallbacks from the other top themes."""
        top = self.ranking.top
        if not top:
            self.report.missing.append("no themes with reviews in the pulse period")
            return self.report
        slots = [top[i % len(top)] for i in range(QUOTES_PER_PULSE)]  # EC-TH-05
        failed = []
        for theme_id in slots:
            quote = self.for_theme(theme_id)
            if quote is None:
                failed.append(theme_id)
            else:
                self.report.quotes.append(quote)
        for theme_id in failed:  # another top theme's next candidate (EC-Q-09)
            for other in top:
                if other == theme_id:
                    continue
                quote = self._quote(other, self._pool(other, self.period), "week")
                if quote is not None:
                    self.report.quotes.append(quote)
                    break
            else:
                self.report.missing.append(f"no usable quote for {theme_id}")
        order = {t: i for i, t in enumerate(top)}
        self.report.quotes.sort(key=lambda q: order[q.theme_id])
        log.info("quotes chosen", extra={"fields": self.report.to_dict()})
        return self.report


def select_quotes(
    llm: LlmClient,
    window: Window,
    ranking: Ranking,
    assignments: dict[str, dict[str, Any]],
    taxonomy: Taxonomy,
    settings: Settings,
) -> QuoteReport:
    return QuoteSelector(llm, window, ranking, assignments, taxonomy, settings).select()
