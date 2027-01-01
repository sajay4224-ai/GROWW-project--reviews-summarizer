"""Review store and filtering (Phase 3): EC-DATA-01, 03, 05, 07, 08, EC-IN-11/12, EC-OPS-09."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from pulse.ingest import hash_review_id
from pulse.models import Review
from pulse.store import (
    ReviewStore,
    StoreCorruptError,
    database_url,
    for_assignment,
    metadata,
    normalize_text,
)
from pulse.weeks import IST, Week

WEEK = Week.parse("2026-W53")


def review(
    n: int,
    *,
    when: datetime | None = None,
    text: str = "Withdrawal is stuck for three days",
    rating: int = 2,
    updated: datetime | None = None,
    themable: bool = True,
) -> Review:
    when = when or datetime(2026, 12, 30, 12, tzinfo=IST)
    return Review(
        review_id=hash_review_id(f"gp:{n}", when, text),
        rating=rating,
        text=text,
        review_date=when,
        last_updated=updated or when,
        language="en",
        themable=themable,
    )


POSTGRES_URL = os.environ.get("PULSE_TEST_DATABASE_URL", "")


@pytest.fixture(params=["sqlite", "postgres"])
def store(request: pytest.FixtureRequest, tmp_path: Path):
    """Every store test runs on SQLite, and on Postgres when PULSE_TEST_DATABASE_URL is set."""
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'reviews.sqlite'}"
    elif POSTGRES_URL:
        url = database_url({"DATABASE_URL": POSTGRES_URL})
    else:
        pytest.skip("set PULSE_TEST_DATABASE_URL to also test on Postgres")
    with ReviewStore.open(url) as s:
        if request.param == "postgres":
            metadata.drop_all(s.engine)
            metadata.create_all(s.engine)
        yield s


def test_round_trip_keeps_every_field_and_ist(store: ReviewStore) -> None:
    original = review(1).model_copy(update={"title": "Bad", "app_version": "7.45.2"})
    store.upsert([original])
    [loaded] = store.reviews_between(WEEK.start, WEEK.end)
    assert loaded == original
    assert loaded.review_date.utcoffset() == timedelta(hours=5, minutes=30)


def test_ec_in_12_upsert_keeps_newest_and_clears_stale_assignments(store: ReviewStore) -> None:
    first = review(1, text="Great app for investing", rating=5)
    store.upsert([first])
    store.save_assignments([{"review_id": first.review_id, "theme_id": "ux"}], 1, "p1")
    edited = first.model_copy(
        update={
            "text": "Withdrawals failing since update",
            "rating": 1,
            "last_updated": first.last_updated + timedelta(days=2),
        }
    )
    report = store.upsert([edited])
    assert (report.updated, report.assignments_cleared) == (1, 1)
    assert store.assignments(1) == {}
    [loaded] = store.reviews_between(WEEK.start, WEEK.end)
    assert loaded.rating == 1


def test_ec_in_12_older_version_never_replaces_newer(store: ReviewStore) -> None:
    newer = review(1, updated=datetime(2027, 1, 2, tzinfo=IST), rating=1)
    store.upsert([newer])
    report = store.upsert(
        [newer.model_copy(update={"rating": 5, "last_updated": newer.review_date})]
    )
    assert report.older_ignored == 1
    assert store.reviews_between(WEEK.start, WEEK.end)[0].rating == 1


def test_ec_in_11_same_reviews_again_change_nothing(store: ReviewStore) -> None:
    batch = [review(i) for i in range(5)]
    store.upsert(batch)
    report = store.upsert(batch)
    assert (report.inserted, report.updated, report.unchanged) == (0, 0, 5)
    assert store.count() == 5


def test_same_text_edit_keeps_assignments(store: ReviewStore) -> None:
    first = review(1, rating=2)
    store.upsert([first])
    store.save_assignments([{"review_id": first.review_id, "theme_id": "ux"}], 1, "p1")
    store.upsert([first.model_copy(update={"rating": 3, "last_updated": first.last_updated
                                           + timedelta(hours=1)})])  # fmt: skip
    assert set(store.assignments(1)) == {first.review_id}


def test_ec_data_05_near_duplicates_count_once_for_theming(store: ReviewStore) -> None:
    spam = [
        "Best app EVER!!! Download now",
        "best app ever download now",
        "Best  app, ever. Download now",
    ]
    store.upsert([review(i, text=t) for i, t in enumerate(spam)] + [review(9)])
    window = store.window(WEEK, 12)
    assert len(window.reviews) == 4  # statistics still see every review
    assert len(window.for_theming) == 2
    assert window.near_duplicates_removed == 2


def test_normalize_text() -> None:
    assert normalize_text("  Best app, EVER!!\n") == "best app ever"


def test_ec_data_07_non_themable_reviews_kept_for_statistics_only(store: ReviewStore) -> None:
    store.upsert([review(1, text="good", themable=False), review(2)])
    window = store.window(WEEK, 12)
    assert len(window.reviews) == 2
    assert [r.review_id for r in window.for_theming] == [review(2).review_id]


def test_ec_data_03_short_history_is_recorded(store: ReviewStore) -> None:
    weeks = WEEK.back(5)
    store.upsert([review(i, when=w.start + timedelta(days=2)) for i, w in enumerate(weeks)])
    window = store.window(WEEK, 12)
    assert window.weeks_of_history == 5
    assert "short_history" in window.flags
    assert len(window.weeks) == 12


def test_full_history_not_flagged(store: ReviewStore) -> None:
    weeks = WEEK.back(12)
    store.upsert([review(i, when=w.start + timedelta(days=1)) for i, w in enumerate(weeks)])
    window = store.window(WEEK, 12)
    assert window.weeks_of_history == 12
    assert window.flags == []


def test_window_excludes_reviews_outside_it(store: ReviewStore) -> None:
    inside = review(1)
    before = review(2, when=WEEK.back(13)[0].start)
    after = review(3, when=WEEK.end + timedelta(hours=1))
    store.upsert([inside, before, after])
    assert [r.review_id for r in store.window(WEEK, 12).reviews] == [inside.review_id]


def test_ec_data_01_empty_pulse_week(store: ReviewStore) -> None:
    store.upsert([review(1, when=WEEK.previous().start + timedelta(days=1))])
    assert store.reviews_in_week(WEEK) == 0
    assert store.reviews_in_week(WEEK.previous()) == 1


def test_week_boundaries_in_ist(store: ReviewStore) -> None:
    # Monday 00:10 IST belongs to the new week, though it is still Sunday in UTC.
    store.upsert([review(1, when=Week.parse("2027-W01").start + timedelta(minutes=10))])
    assert store.reviews_in_week(WEEK) == 0
    assert store.reviews_in_week(Week.parse("2027-W01")) == 1


def test_counts_by_week_and_rating(store: ReviewStore) -> None:
    store.upsert([review(1, rating=1), review(2, rating=1), review(3, rating=5)])
    counts = store.counts_by_week([WEEK])
    assert counts["2026-W53"] == {1: 2, 2: 0, 3: 0, 4: 0, 5: 1}


def test_ec_data_08_long_reviews_cut_for_assignment_only(store: ReviewStore) -> None:
    long_text = "word " * 1000
    store.upsert([review(1, text=long_text.strip())])
    stored = store.reviews_between(WEEK.start, WEEK.end)[0].text
    assert len(stored) == len(long_text.strip())
    cut = for_assignment(stored, 2000)
    assert len(cut) <= 2000 and not cut.endswith(" ") and stored.startswith(cut)


def test_retention_deletes_reviews_older_than_16_weeks(store: ReviewStore) -> None:
    old = review(1, when=WEEK.back(17)[0].start)
    recent = review(2)
    store.upsert([old, recent])
    store.save_assignments([{"review_id": old.review_id, "theme_id": "ux"}], 1, "p1")
    assert store.apply_retention(WEEK, 16) == 1
    assert store.count() == 1
    assert store.assignments(1) == {}  # assignments go with their review


def test_ec_ops_09_corrupt_database_detected_and_backed_up(tmp_path: Path) -> None:
    path = tmp_path / "reviews.sqlite"
    with ReviewStore.open(f"sqlite:///{path}") as s:
        s.upsert([review(1)])
    data = bytearray(path.read_bytes())
    data[100:4000] = b"\x00" * 3900  # wreck the header and first page
    path.write_bytes(bytes(data))
    with pytest.raises(StoreCorruptError) as info:
        ReviewStore.open(f"sqlite:///{path}")
    assert "data/raw" in str(info.value)
    assert not path.exists()
    assert list(tmp_path.glob("reviews.sqlite.corrupt-*"))


def test_database_url_from_environment(tmp_path: Path) -> None:
    assert database_url({}, tmp_path / "r.sqlite") == f"sqlite:///{tmp_path / 'r.sqlite'}"
    assert (
        database_url({"DATABASE_URL": "postgres://db.example.com/pulse?sslmode=require"})
        == "postgresql+psycopg://db.example.com/pulse?sslmode=require"
    )
    assert database_url({"DATABASE_URL": "postgresql://h/db"}) == "postgresql+psycopg://h/db"
