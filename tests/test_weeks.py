"""IST and ISO week handling (EC-OPS-05, EC-RN-04)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from pulse.weeks import IST, Week, WeekError, to_ist, weeks_in_year


def test_ec_rn_04_2026_has_53_weeks() -> None:
    assert weeks_in_year(2026) == 53
    assert weeks_in_year(2025) == 52


def test_ec_rn_04_week_53_of_2026_spans_new_year() -> None:
    week = Week.parse("2026-W53")
    assert week.monday == date(2026, 12, 28)
    assert week.sunday == date(2027, 1, 3)
    assert week.start == datetime(2026, 12, 28, tzinfo=IST)
    assert week.end == datetime(2027, 1, 4, tzinfo=IST)


def test_ec_rn_04_new_year_days_belong_to_2026_w53() -> None:
    assert Week.containing(datetime(2026, 12, 31, 12, tzinfo=IST)).label == "2026-W53"
    assert Week.containing(datetime(2027, 1, 1, 12, tzinfo=IST)).label == "2026-W53"
    assert Week.containing(datetime(2027, 1, 3, 23, 59, tzinfo=IST)).label == "2026-W53"


def test_ec_rn_04_2027_w01_starts_on_4_january() -> None:
    week = Week.parse("2027-W01")
    assert week.monday == date(2027, 1, 4)
    assert week.previous().label == "2026-W53"
    assert Week.parse("2026-W53").next().label == "2027-W01"


def test_ec_ops_05_late_sunday_utc_is_monday_in_ist() -> None:
    # Sunday 3 Jan 2027, 20:00 UTC is Monday 4 Jan, 01:30 IST.
    moment = datetime(2027, 1, 3, 20, 0, tzinfo=UTC)
    assert Week.containing(moment).label == "2027-W01"
    # 18:00 UTC is still Sunday 23:30 IST.
    assert Week.containing(datetime(2027, 1, 3, 18, 0, tzinfo=UTC)).label == "2026-W53"


def test_week_boundaries_are_start_inclusive_end_exclusive() -> None:
    week = Week.parse("2027-W01")
    assert week.contains(week.start)
    assert not week.contains(week.end)
    assert week.contains(week.end - timedelta(microseconds=1))


def test_ec_ops_05_last_complete_week() -> None:
    # Monday 09:00 IST, when the schedule runs: the week that just ended.
    monday_run = datetime(2027, 1, 4, 9, 0, tzinfo=IST)
    assert Week.last_complete(monday_run).label == "2026-W53"
    # The scheduler in UTC: 03:30 UTC on Monday is 09:00 IST.
    assert Week.last_complete(datetime(2027, 1, 4, 3, 30, tzinfo=UTC)).label == "2026-W53"
    # Midweek, it's still the previous week.
    assert Week.last_complete(datetime(2027, 1, 7, 12, tzinfo=IST)).label == "2026-W53"


def test_other_timezones_convert_correctly() -> None:
    new_york = timezone(timedelta(hours=-5))
    # Sunday 3 Jan 2027 15:00 in New York = Monday 01:30 IST.
    assert Week.containing(datetime(2027, 1, 3, 15, 0, tzinfo=new_york)).label == "2027-W01"


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(WeekError):
        Week.containing(datetime(2027, 1, 4, 9, 0))
    with pytest.raises(WeekError):
        to_ist(datetime(2027, 1, 4))


@pytest.mark.parametrize("label", ["2027-W54", "2025-W53", "2027-W00", "2027-1", "W01-2027", ""])
def test_invalid_week_labels(label: str) -> None:
    with pytest.raises(WeekError):
        Week.parse(label)


def test_back_lists_weeks_oldest_first_across_years() -> None:
    labels = [w.label for w in Week.parse("2027-W02").back(4)]
    assert labels == ["2026-W52", "2026-W53", "2027-W01", "2027-W02"]


def test_weeks_sort_in_time_order() -> None:
    weeks = [Week.parse("2027-W01"), Week.parse("2026-W53"), Week.parse("2026-W10")]
    assert [w.label for w in sorted(weeks)] == ["2026-W10", "2026-W53", "2027-W01"]
