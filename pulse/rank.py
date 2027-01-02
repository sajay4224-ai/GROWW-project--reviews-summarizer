"""Ranking and statistics (architecture §3.6 and §4.4, plan Phase 6).

Plain code, no LLM: the same window and assignments always give the same top 3.

Terms:

- **Pulse period:** the pulse week, or the last ``low_volume_weeks`` weeks when
  the week has fewer than ``min_reviews_for_pulse`` reviews (EC-DATA-02).
- **Themed reviews:** themable reviews with an assignment, near-duplicates
  counted once (EC-DATA-05). Theme volumes and shares count these; shares
  include ``unassigned`` so that they add up to 100%.
- **Baseline:** the average weekly volume of a theme over the
  ``baseline_weeks`` weeks before the pulse period, counting only weeks that
  have data (EC-RK-04).

Nothing here returns review text: only counts, rates, dates and theme ids.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

from pulse.config import Settings, Taxonomy
from pulse.emotions import summarize_emojis
from pulse.models import Review
from pulse.store import Window
from pulse.themes import UNASSIGNED
from pulse.weeks import Week

Trend = Literal["up", "down", "flat", "new"]
SPIKE_DAYS = 28  # the trailing 4 weeks of daily counts a day is compared with


@dataclass
class ThemeStats:
    id: str
    name: str
    reviews: int  # in the pulse period
    share: float  # of themed reviews in the period; rounded so shares total ≤ 100% (EC-RN-07)
    average_rating: float | None
    low_star_share: float  # 1–2 stars
    negative_share: float  # sentiment read from the text
    baseline: float | None  # average weekly reviews before the period; None: no baseline weeks
    change: float | None  # vs the baseline; None when "new" (never ∞%, EC-RK-05)
    trend: Trend
    rise_boost: bool
    score: float
    spike_dates: list[str] = field(default_factory=list)
    emotions: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))


@dataclass
class Spike:
    date: str
    reviews: int
    trailing_median: float
    main_theme: str | None

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))


@dataclass
class Headline:
    reviews: int  # every review in the pulse week, themable or not
    average_rating: float | None
    previous_week_reviews: int
    reviews_change: float | None  # None when last week had no reviews
    average_rating_change: float | None

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))


@dataclass
class Ranking:
    week: str
    period: list[str]  # week labels, oldest first
    low_volume: bool
    ranked_by: Literal["score", "volume"]
    headline: Headline
    themed_reviews: int
    unassigned: int
    unassigned_share: float
    themes: list[ThemeStats]  # every theme, in ranked order
    top: list[str]  # at most 3 theme ids, only themes with reviews (EC-TH-05)
    spikes: list[Spike]
    emotions: dict[str, Any]
    flags: list[str]

    def theme(self, theme_id: str) -> ThemeStats:
        return next(t for t in self.themes if t.id == theme_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "week": self.week,
            "period": self.period,
            "low_volume": self.low_volume,
            "ranked_by": self.ranked_by,
            "headline": self.headline.to_dict(),
            "themed_reviews": self.themed_reviews,
            "unassigned": self.unassigned,
            "unassigned_share": self.unassigned_share,
            "themes": [t.to_dict() for t in self.themes],
            "top": self.top,
            "spikes": [s.to_dict() for s in self.spikes],
            "emotions": self.emotions,
            "flags": self.flags,
        }


# ---------------------------------------------------------------- helpers


def rounded_shares(counts: Mapping[str, int], places: int = 2) -> dict[str, float]:
    """Shares of ``counts`` rounded with the largest-remainder method.

    They total exactly 100% (or 0 when there are no counts), so the pulse never
    shows more than 100% (EC-RN-07). Ties go to the key that sorts first.
    """
    total = sum(counts.values())
    if total == 0:
        return dict.fromkeys(counts, 0.0)
    unit = 10**places
    exact = {k: v * unit / total for k, v in counts.items()}
    floors = {k: int(x) for k, x in exact.items()}
    left = unit - sum(floors.values())
    order = sorted(counts, key=lambda k: (-(exact[k] - floors[k]), k))
    for key in order[:left]:
        floors[key] += 1
    return {k: floors[k] / unit for k in counts}


def _mean_rating(reviews: Sequence[Review]) -> float | None:
    return round(statistics.fmean(r.rating for r in reviews), 2) if reviews else None


def _share(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _change(now: float, before: float) -> float | None:
    return round((now - before) / before, 4) if before else None


def _period(window: Window, settings: Settings) -> tuple[list[Week], bool]:
    week_reviews = len(window.in_week())
    if week_reviews >= settings.filtering.min_reviews_for_pulse:
        return [window.week], False
    return window.week.back(settings.ranking.low_volume_weeks), True


def _week_of(review: Review) -> Week:
    return Week.containing(review.review_date)


# ---------------------------------------------------------------- spikes


def find_spikes(
    window: Window,
    period: Sequence[Week],
    theme_of: Mapping[str, str | None],
    settings: Settings,
) -> list[Spike]:
    """Days in the period with over ``spike_multiplier`` × the trailing daily median (EC-DATA-04).

    The median is over the 28 days before the day, counting days with no
    reviews as 0, but only from the first day of data (so a short history
    doesn't make every day look like a spike). A spike also needs at least
    ``spike_min_reviews`` reviews.
    """
    daily: Counter[date] = Counter(r.review_date.date() for r in window.reviews)
    if not daily:
        return []
    first = min(daily)
    by_day: dict[date, list[Review]] = defaultdict(list)
    for review in window.for_theming:
        by_day[review.review_date.date()].append(review)
    spikes = []
    start, end = period[0].monday, period[-1].sunday
    day = start
    while day <= end:
        count = daily.get(day, 0)
        before = [
            daily.get(day - timedelta(days=i), 0)
            for i in range(1, SPIKE_DAYS + 1)
            if day - timedelta(days=i) >= first
        ]
        median = statistics.median(before) if before else 0.0
        if (
            before
            and count >= settings.ranking.spike_min_reviews
            and count > settings.ranking.spike_multiplier * median
        ):
            themes = Counter(
                theme_of.get(r.review_id) for r in by_day.get(day, []) if theme_of.get(r.review_id)
            )
            main = min(themes, key=lambda t: (-themes[t], t)) if themes else None
            spikes.append(Spike(day.isoformat(), count, float(median), main))
        day += timedelta(days=1)
    return spikes


# ---------------------------------------------------------------- ranking


def rank(
    window: Window,
    assignments: Mapping[str, Mapping[str, Any]],
    taxonomy: Taxonomy,
    settings: Settings,
) -> Ranking:
    """Statistics per theme, headline numbers, spikes and the top 3 for ``window``."""
    cfg = settings.ranking
    period, low_volume = _period(window, settings)
    in_period = set(period)
    history_weeks = {_week_of(r) for r in window.reviews}
    earlier = [w for w in window.weeks if w < period[0] and w in history_weeks]
    baseline_weeks = earlier[-cfg.baseline_weeks :]

    theme_of = {rid: a.get("theme_id") for rid, a in assignments.items()}
    sentiment_of = {rid: a.get("sentiment") for rid, a in assignments.items()}
    themed = [r for r in window.for_theming if r.review_id in assignments]
    now = [r for r in themed if _week_of(r) in in_period]
    by_theme: dict[str, list[Review]] = defaultdict(list)
    for review in now:
        by_theme[theme_of[review.review_id] or UNASSIGNED].append(review)
    baseline_counts: Counter[str] = Counter(
        theme_of[r.review_id] or UNASSIGNED for r in themed if _week_of(r) in set(baseline_weeks)
    )

    ids = taxonomy.ids()
    counts = {t: len(by_theme.get(t, [])) for t in [*ids, UNASSIGNED]}
    shares = rounded_shares(counts)
    spikes = find_spikes(window, period, theme_of, settings)
    weeks_in_period = len(period)

    stats: list[ThemeStats] = []
    for theme in taxonomy.themes:
        reviews = by_theme.get(theme.id, [])
        volume = len(reviews)
        negative = sum(1 for r in reviews if sentiment_of.get(r.review_id) == "negative")
        negative_share = _share(negative, volume)
        if not baseline_weeks:
            baseline, change, trend = None, None, "new"  # first run (EC-RK-04)
        else:
            baseline = round(baseline_counts[theme.id] / len(baseline_weeks), 2)
            per_week = volume / weeks_in_period
            change = _change(per_week, baseline)
            if change is None:
                trend = "new" if volume else "flat"  # baseline 0: "new this week" (EC-RK-05)
            elif change >= cfg.rise_threshold:
                trend = "up"
            elif change <= -cfg.rise_threshold:
                trend = "down"
            else:
                trend = "flat"
        boost = trend == "up" and volume >= cfg.min_volume_for_trend  # EC-RK-06
        # volume × negative share is the number of negative reviews.
        score = round(negative * ((1 + cfg.rise_boost) if boost else 1.0), 4)
        stats.append(
            ThemeStats(
                id=theme.id,
                name=theme.name,
                reviews=volume,
                share=shares[theme.id],
                average_rating=_mean_rating(reviews),
                low_star_share=_share(sum(1 for r in reviews if r.rating <= 2), volume),
                negative_share=negative_share,
                baseline=baseline,
                change=change,
                trend=trend,
                rise_boost=boost,
                score=score,
                spike_dates=[s.date for s in spikes if s.main_theme == theme.id],
                emotions=summarize_emojis(r.text for r in reviews).to_dict() if reviews else None,
            )
        )

    ranked_by: Literal["score", "volume"] = (
        "score" if any(s.score > 0 for s in stats) else "volume"  # EC-RK-03, EC-DATA-11
    )
    if ranked_by == "score":
        stats.sort(key=lambda s: (-s.score, -s.reviews, s.id))  # tie-break: EC-RK-01
    else:
        stats.sort(key=lambda s: (-s.reviews, s.id))
    top = [s.id for s in stats if s.reviews > 0][:3]  # EC-RK-02, EC-TH-05

    week_reviews = window.in_week()
    previous = window.in_week(window.week.previous())
    rating = _mean_rating(week_reviews)
    previous_rating = _mean_rating(previous)
    headline = Headline(
        reviews=len(week_reviews),
        average_rating=rating,
        previous_week_reviews=len(previous),
        reviews_change=_change(len(week_reviews), len(previous)),
        average_rating_change=(
            round(rating - previous_rating, 2)
            if rating is not None and previous_rating is not None
            else None
        ),
    )

    period_reviews = [r for r in window.reviews if _week_of(r) in in_period]
    flags = []
    if low_volume:
        flags.append("low_volume")
    if not baseline_weeks:
        flags.append("no_baseline")
    if ranked_by == "volume":
        flags.append("ranked_by_volume")
    if len(top) < 3:
        flags.append(f"only_{len(top)}_themes")
    flags += [f"spike:{s.date}" for s in spikes]
    themed_total = len(now)
    return Ranking(
        week=window.week.label,
        period=[w.label for w in period],
        low_volume=low_volume,
        ranked_by=ranked_by,
        headline=headline,
        themed_reviews=themed_total,
        unassigned=counts[UNASSIGNED],
        unassigned_share=shares[UNASSIGNED],
        themes=stats,
        top=top,
        spikes=spikes,
        emotions=summarize_emojis(r.text for r in period_reviews).to_dict(),
        flags=flags,
    )
