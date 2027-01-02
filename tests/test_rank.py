"""Ranking and statistics (plan Phase 6)."""

from __future__ import annotations

import hashlib
import json
import random
from datetime import timedelta
from itertools import count

import pytest

from pulse.config import Taxonomy, Theme, load_settings
from pulse.models import Review
from pulse.rank import rank, rounded_shares
from pulse.store import Window
from pulse.weeks import Week

WEEK = Week.parse("2026-W51")
TAXONOMY = Taxonomy(
    version=1,
    pinned=False,
    themes=[
        Theme(id=i, name=i.title(), description=f"About {i}.")
        for i in ("withdrawals", "support", "kyc", "charges", "app")
    ],
)
_ids = count()


@pytest.fixture
def settings():
    return load_settings()


def make(
    theme: str | None,
    weeks_back: int = 0,
    sentiment: str = "negative",
    rating: int = 2,
    day: int | None = None,  # default: spread over the week
    text: str = "Some words about the app",
) -> tuple[Review, dict]:
    n = next(_ids)
    day = n % 7 if day is None else day
    when = WEEK.previous(weeks_back).start + timedelta(days=day, hours=10, minutes=n % 60)
    review = Review(
        review_id=hashlib.sha256(f"r{n}".encode()).hexdigest(),
        rating=rating,
        text=f"{text} {n}",
        review_date=when,
        last_updated=when,
        language="en",
        themable=True,
    )
    return review, {"theme_id": theme, "sentiment": sentiment}


def many(n: int, theme: str | None, **kwargs) -> list[tuple[Review, dict]]:
    return [make(theme, **kwargs) for _ in range(n)]


def window_of(rows, extra: list[Review] | None = None) -> tuple[Window, dict]:
    reviews = sorted([r for r, _ in rows] + (extra or []), key=lambda r: r.review_date)
    window = Window(
        week=WEEK,
        weeks=WEEK.back(12),
        reviews=reviews,
        for_theming=[r for r, _ in rows],
        near_duplicates_removed=0,
        weeks_of_history=12,
    )
    return window, {r.review_id: a for r, a in rows}


def baseline(per_week: dict[str, int], weeks: int = 4, sentiment: str = "negative"):
    rows = []
    for back in range(1, weeks + 1):
        for theme, n in per_week.items():
            rows += many(n, theme, weeks_back=back, sentiment=sentiment)
    return rows


def run(rows, settings, extra=None):
    window, assignments = window_of(rows, extra)
    return rank(window, assignments, TAXONOMY, settings)


# ---------------------------------------------------------------- shares


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ({"a": 1, "b": 1, "c": 1}, {"a": 0.34, "b": 0.33, "c": 0.33}),
        ({"a": 2, "b": 1}, {"a": 0.67, "b": 0.33}),
        ({"a": 0, "b": 0}, {"a": 0.0, "b": 0.0}),
        ({"a": 1, "b": 0}, {"a": 1.0, "b": 0.0}),
    ],
)
def test_rounded_shares_total_100(counts, expected):
    shares = rounded_shares(counts)
    assert shares == expected
    assert round(sum(shares.values()), 6) in (0.0, 1.0)


def test_shares_never_exceed_100_with_many_themes():
    rng = random.Random(1)  # noqa: S311
    for _ in range(200):
        counts = {str(i): rng.randint(0, 50) for i in range(6)}
        assert sum(int(round(v * 100)) for v in rounded_shares(counts).values()) in (0, 100)


# ---------------------------------------------------------------- weeks


def test_normal_week(settings):
    rows = baseline({"withdrawals": 8, "support": 8, "kyc": 5, "charges": 2})
    rows += many(12, "withdrawals")  # +50%: rising, boosted
    rows += many(6, "support", sentiment="mixed") + many(2, "support")
    rows += many(5, "kyc") + many(5, "kyc", sentiment="positive", rating=5)
    rows += many(2, "charges") + many(3, None, sentiment="neutral")
    result = run(rows, settings)

    assert result.ranked_by == "score" and result.top == ["withdrawals", "kyc", "support"]
    w = result.theme("withdrawals")
    assert (w.reviews, w.trend, w.rise_boost, w.change, w.baseline) == (12, "up", True, 0.5, 8.0)
    assert w.score == 18.0  # 12 negative × 1.5
    kyc = result.theme("kyc")
    assert kyc.trend == "up" and kyc.negative_share == 0.5 and kyc.average_rating == 3.5
    assert kyc.low_star_share == 0.5
    assert result.theme("support").trend == "flat"
    assert result.theme("app").reviews == 0 and "app" not in result.top
    assert result.themed_reviews == 35 and result.unassigned == 3
    assert round(sum(t.share for t in result.themes) + result.unassigned_share, 6) == 1.0
    assert result.headline.reviews == 35 and result.headline.previous_week_reviews == 23
    assert result.headline.reviews_change == round((35 - 23) / 23, 4)
    assert result.flags == []


def test_all_positive_week_ranks_by_volume(settings):
    rows = baseline({"withdrawals": 3, "support": 3}, sentiment="positive")
    rows += many(4, "support", sentiment="positive", rating=5)
    rows += many(9, "app", sentiment="positive", rating=5)
    rows += many(9, "kyc", sentiment="positive", rating=4)
    result = run(rows, settings)
    assert result.ranked_by == "volume" and "ranked_by_volume" in result.flags
    assert result.top == ["app", "kyc", "support"]  # volume, then id for the tie


def test_first_run_has_no_trend_and_no_boost(settings):
    rows = many(20, "withdrawals") + many(10, "kyc")
    result = run(rows, settings)
    assert {t.trend for t in result.themes} == {"new"}
    assert not any(t.rise_boost for t in result.themes)
    assert all(t.baseline is None and t.change is None for t in result.themes)
    assert "no_baseline" in result.flags and result.top == ["withdrawals", "kyc"]


def test_zero_baseline_is_new_this_week_not_a_percentage(settings):
    rows = baseline({"support": 5}) + many(8, "charges") + many(20, "support")
    charges = run(rows, settings).theme("charges")
    assert charges.trend == "new" and charges.change is None and charges.baseline == 0.0
    assert not charges.rise_boost
    dumped = json.dumps(charges.to_dict())
    assert "Infinity" not in dumped and "inf" not in dumped


def test_tiny_theme_with_a_big_rise_gets_no_boost(settings):
    rows = baseline({"kyc": 1, "support": 5}) + many(4, "kyc") + many(6, "support")
    rows += many(15, "app", sentiment="positive")  # enough reviews for a one-week pulse
    result = run(rows, settings)
    kyc = result.theme("kyc")
    assert kyc.change == 3.0 and kyc.trend == "up" and not kyc.rise_boost
    assert kyc.score == 4.0
    assert result.theme("support").rise_boost  # 6 ≥ 5 and +20%


def test_falling_theme(settings):
    rows = baseline({"app": 10, "kyc": 10}) + many(5, "app") + many(20, "kyc")
    assert run(rows, settings).theme("app").trend == "down"


def test_ties_break_on_volume_then_id(settings):
    rows = baseline({"kyc": 5, "app": 5, "charges": 5})
    rows += many(4, "kyc") + many(4, "app") + many(8, "charges", sentiment="mixed")
    rows += many(4, "charges")  # charges: same score, more volume
    rows += many(12, "withdrawals", sentiment="positive")
    result = run(rows, settings)
    assert result.top == ["charges", "app", "kyc"]


def test_only_two_themes_have_reviews(settings):
    rows = baseline({"kyc": 5}) + many(15, "kyc") + many(10, "support", sentiment="positive")
    result = run(rows, settings)
    assert result.top == ["kyc", "support"] and "only_2_themes" in result.flags


def test_low_volume_week_ranks_over_four_weeks(settings):
    rows = many(6, "app", weeks_back=8)  # baseline, before the 4-week period
    rows += many(6, "support", weeks_back=1) + many(4, "support", weeks_back=2)
    rows += many(5, "kyc", weeks_back=3)
    rows += many(3, "kyc") + many(2, "support")  # only 5 reviews this week
    result = run(rows, settings)
    assert result.low_volume and "low_volume" in result.flags
    assert result.period == ["2026-W48", "2026-W49", "2026-W50", "2026-W51"]
    assert result.theme("support").reviews == 12 and result.theme("kyc").reviews == 8
    assert result.top == ["support", "kyc"]
    assert result.headline.reviews == 5  # the headline is still about the week


def test_spike_day_is_marked_with_its_main_theme(settings):
    rows = []
    for back in range(1, 5):  # about 2 reviews a day for 4 weeks
        for day in range(7):
            rows += many(2, "support", weeks_back=back, day=day)
    rows += many(35, "app", day=3) + many(5, "support", day=3) + many(2, "kyc", day=5)
    result = run(rows, settings)
    assert [s.to_dict() for s in result.spikes] == [
        {"date": "2026-12-17", "reviews": 40, "trailing_median": 2.0, "main_theme": "app"}
    ]
    assert result.theme("app").spike_dates == ["2026-12-17"]
    assert "spike:2026-12-17" in result.flags


def test_a_busy_day_under_the_minimum_is_not_a_spike(settings):
    rows = many(2, "support", weeks_back=1, day=0) + many(20, "app", day=1)
    assert run(rows, settings).spikes == []


def test_short_reviews_count_in_the_headline_but_not_in_themes(settings):
    rows = many(20, "kyc")
    short = [make(None, text="Good")[0] for _ in range(5)]
    result = run(rows, settings, extra=short)
    assert result.headline.reviews == 25 and result.themed_reviews == 20


def test_emojis_for_the_week_and_each_theme(settings):
    rows = many(20, "kyc", text="Love it 👍") + many(3, "app", text="Crashes 😡")
    short = [make(None, text="👍")[0] for _ in range(4)]
    result = run(rows, settings, extra=short)
    assert result.emotions["reviews"] == 27 and result.emotions["reviews_with_emoji"] == 27
    assert result.theme("app").emotions["top"][0]["emoji"] == "😡"
    assert result.theme("support").emotions is None


def test_same_input_same_output(settings):
    rows = baseline({"kyc": 4, "app": 6, "support": 3})
    rows += many(7, "kyc") + many(7, "app") + many(7, "support", sentiment="mixed")
    first = run(rows, settings).to_dict()
    shuffled = rows[:]
    random.Random(3).shuffle(shuffled)  # noqa: S311
    assert run(shuffled, settings).to_dict() == first


def test_the_ranking_holds_no_review_text(settings):
    rows = many(25, "kyc", text="my secret complaint text")
    assert "secret complaint" not in json.dumps(run(rows, settings).to_dict())


def test_cli_rank_needs_themes_first(tmp_path, monkeypatch, capsys):
    from pulse.__main__ import main
    from pulse.store import ReviewStore

    url = f"sqlite:///{tmp_path / 'cli.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    with ReviewStore.open(url) as store:
        store.upsert([r for r, _ in many(3, "kyc")])
    assert main(["rank"]) == 1
    assert "run `python -m pulse themes` first" in capsys.readouterr().err


def test_cli_rank_prints_the_ranking(tmp_path, monkeypatch, capsys):
    from pulse.__main__ import main
    from pulse.store import ReviewStore

    url = f"sqlite:///{tmp_path / 'cli.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    rows = many(25, "kyc")
    with ReviewStore.open(url) as store:
        store.upsert([r for r, _ in rows])
        store.save_taxonomy(TAXONOMY)
        store.save_assignments([{"review_id": r.review_id, **a} for r, a in rows], 1, "assign@1")
    assert main(["rank", "--week", "2026-W51"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["top"] == ["kyc"] and out["taxonomy_version"] == 1
