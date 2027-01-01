"""IST dates and ISO 8601 weeks (EC-OPS-05, EC-RN-04).

Every week boundary in the project uses India Standard Time, whatever timezone
the machine or scheduler runs in. A week runs from Monday 00:00 IST to the next
Monday 00:00 IST (end exclusive) and is labelled ``YYYY-Www``, where the year
is the ISO week-numbering year: 31 December 2026 belongs to ``2026-W53`` and
4 January 2027 starts ``2027-W01``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_LABEL_RE = re.compile(r"^(\d{4})-W(\d{2})$")


class WeekError(ValueError):
    """An invalid week label or a datetime without a timezone."""


def to_ist(moment: datetime) -> datetime:
    """Convert an aware datetime to IST. Naive datetimes are refused: their zone is unknown."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise WeekError("datetime has no timezone; attach one before converting to IST")
    return moment.astimezone(IST)


def weeks_in_year(iso_year: int) -> int:
    """52 or 53: the ISO week of 28 December is always the year's last week."""
    return date(iso_year, 12, 28).isocalendar().week


@dataclass(frozen=True, order=True)
class Week:
    """One ISO week in IST."""

    year: int
    number: int

    def __post_init__(self) -> None:
        if not 1 <= self.number <= weeks_in_year(self.year):
            raise WeekError(
                f"{self.year} has {weeks_in_year(self.year)} ISO weeks, not {self.number}"
            )

    @classmethod
    def parse(cls, label: str) -> Week:
        match = _LABEL_RE.match(label.strip())
        if not match:
            raise WeekError(f"not a week label like 2027-W01: {label!r}")
        return cls(int(match.group(1)), int(match.group(2)))

    @classmethod
    def containing(cls, moment: datetime) -> Week:
        """The IST week that contains ``moment`` (an aware datetime)."""
        iso = to_ist(moment).date().isocalendar()
        return cls(iso.year, iso.week)

    @classmethod
    def last_complete(cls, now: datetime) -> Week:
        """The most recent Monday–Sunday IST week that has fully ended at ``now``."""
        return cls.containing(now).previous()

    @property
    def label(self) -> str:
        return f"{self.year}-W{self.number:02d}"

    @property
    def monday(self) -> date:
        return date.fromisocalendar(self.year, self.number, 1)

    @property
    def sunday(self) -> date:
        return self.monday + timedelta(days=6)

    @property
    def start(self) -> datetime:
        """Monday 00:00 IST, inclusive."""
        return datetime.combine(self.monday, time.min, tzinfo=IST)

    @property
    def end(self) -> datetime:
        """The next Monday 00:00 IST, exclusive."""
        return self.start + timedelta(days=7)

    def contains(self, moment: datetime) -> bool:
        return self.start <= to_ist(moment) < self.end

    def previous(self, count: int = 1) -> Week:
        target = self.monday - timedelta(weeks=count)
        iso = target.isocalendar()
        return Week(iso.year, iso.week)

    def next(self, count: int = 1) -> Week:
        return self.previous(-count)

    def back(self, count: int) -> list[Week]:
        """This week and the ``count - 1`` weeks before it, oldest first."""
        if count < 1:
            raise WeekError("count must be at least 1")
        return [self.previous(i) for i in range(count - 1, -1, -1)]

    def __str__(self) -> str:
        return self.label
