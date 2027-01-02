"""The review store: scrubbed reviews, cached theme assignments and run metadata (§3.3).

Written with SQLAlchemy Core, so the same code runs on:

- **SQLite** locally and in tests (``sqlite:///data/processed/reviews.sqlite``);
- **Postgres** when deployed on Vercel, where the file system doesn't persist
  between invocations. The URL comes from ``DATABASE_URL``.

Dates are stored as epoch milliseconds (UTC), which compare the same way on
both databases, and are returned as IST datetimes.

Only scrubbed data is ever written here: ``Review`` records from ingestion.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    event,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.exc import DatabaseError

from pulse.config import Taxonomy
from pulse.logs import get_logger
from pulse.models import Review
from pulse.weeks import IST, Week

log = get_logger(__name__)

DEFAULT_SQLITE_PATH = Path("data/processed/reviews.sqlite")
MIN_WINDOW_WEEKS = 8

metadata = MetaData()

reviews_table = Table(
    "reviews",
    metadata,
    Column("review_id", String(64), primary_key=True),
    Column("rating", Integer, nullable=False),
    Column("title", Text),
    Column("text", Text, nullable=False),
    Column("review_date_ms", BigInteger, nullable=False, index=True),
    Column("last_updated_ms", BigInteger, nullable=False),
    Column("app_version", String(64)),
    Column("language", String(16), nullable=False),
    Column("themable", Boolean, nullable=False),
    Column("redaction_count", Integer, nullable=False, default=0),
    Column("text_hash", String(64), nullable=False, index=True),
)

assignments_table = Table(
    "assignments",
    metadata,
    Column(
        "review_id",
        String(64),
        ForeignKey("reviews.review_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("taxonomy_version", Integer, primary_key=True),
    Column("theme_id", String(64)),  # null: unassigned
    Column("sentiment", String(16)),
    Column("prompt_version", String(32), nullable=False),
)

taxonomies_table = Table(
    "taxonomies",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("record", Text, nullable=False),  # the Taxonomy as JSON
    Column("created_ms", BigInteger, nullable=False),
    # Set when a run finds too many unassigned reviews (EC-TH-06): the next run rediscovers.
    Column("needs_rediscovery", Boolean, nullable=False, default=False),
)

runs_table = Table(
    "runs",
    metadata,
    Column("run_id", String(64), primary_key=True),
    Column("week", String(8), nullable=False, index=True),
    Column("state", String(32), nullable=False),
    Column("started_ms", BigInteger, nullable=False),
    Column("updated_ms", BigInteger, nullable=False),
    Column("record", Text, nullable=False),  # the run record as JSON (Phase 10)
)


class StoreError(Exception):
    """The store can't be opened or used."""


class StoreCorruptError(StoreError):
    """The database failed its integrity check (EC-OPS-09)."""


# ---------------------------------------------------------------- helpers


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).astimezone(IST)


_NON_WORD = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+")


def normalize_text(value: str) -> str:
    """Lowercase, no punctuation, single spaces: how near-duplicates are found (EC-DATA-05)."""
    return _SPACES.sub(" ", _NON_WORD.sub(" ", value.lower())).strip()


def text_hash(value: str) -> str:
    return hashlib.sha256(normalize_text(value).encode("utf-8")).hexdigest()


def for_assignment(value: str, max_chars: int) -> str:
    """The start of a long review, cut at a word boundary, for theme assignment (EC-DATA-08)."""
    if len(value) <= max_chars:
        return value
    cut = value[:max_chars]
    space = cut.rfind(" ")
    return cut[:space] if space > max_chars * 0.8 else cut


def database_url(env: dict[str, str] | None = None, sqlite_path: Path | None = None) -> str:
    """``DATABASE_URL`` if set (Postgres on Vercel), otherwise the local SQLite file."""
    env = dict(os.environ) if env is None else env
    url = env.get("DATABASE_URL", "").strip()
    if url:
        # Neon and Vercel give postgres:// or postgresql:// URLs; use the psycopg 3 driver.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url
    path = sqlite_path or DEFAULT_SQLITE_PATH
    return f"sqlite:///{path}"


def _row_to_review(row: Any) -> Review:
    return Review(
        review_id=row.review_id,
        rating=row.rating,
        title=row.title,
        text=row.text,
        review_date=_from_ms(row.review_date_ms),
        last_updated=_from_ms(row.last_updated_ms),
        app_version=row.app_version,
        language=row.language,
        themable=row.themable,
        redaction_count=row.redaction_count,
    )


def _values(review: Review) -> dict[str, Any]:
    return {
        "review_id": review.review_id,
        "rating": review.rating,
        "title": review.title,
        "text": review.text,
        "review_date_ms": _ms(review.review_date),
        "last_updated_ms": _ms(review.last_updated),
        "app_version": review.app_version,
        "language": review.language,
        "themable": review.themable,
        "redaction_count": review.redaction_count,
        "text_hash": text_hash(review.text),
    }


def _chunks(items: Sequence[Any], size: int = 500) -> Iterator[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


# ---------------------------------------------------------------- results


@dataclass
class UpsertReport:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    older_ignored: int = 0
    assignments_cleared: int = 0

    def to_dict(self) -> dict[str, int]:
        return dict(vars(self))


@dataclass
class Window:
    """The reviews for one run: the analysis window ending with the pulse week."""

    week: Week
    weeks: list[Week]
    reviews: list[Review]  # every review in the window, for statistics
    for_theming: list[Review]  # themable, near-duplicates counted once (EC-DATA-05)
    near_duplicates_removed: int
    weeks_of_history: int  # weeks that actually have data (EC-DATA-03)
    flags: list[str] = field(default_factory=list)

    @property
    def start(self) -> datetime:
        return self.weeks[0].start

    @property
    def end(self) -> datetime:
        return self.week.end

    def in_week(self, week: Week | None = None) -> list[Review]:
        week = week or self.week
        return [r for r in self.reviews if week.contains(r.review_date)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "week": self.week.label,
            "window": [self.weeks[0].label, self.week.label],
            "reviews": len(self.reviews),
            "reviews_in_week": len(self.in_week()),
            "themable_unique": len(self.for_theming),
            "near_duplicates_removed": self.near_duplicates_removed,
            "weeks_of_history": self.weeks_of_history,
            "flags": self.flags,
        }


# ---------------------------------------------------------------- store


class ReviewStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    # -- opening

    @classmethod
    def open(cls, url: str | None = None) -> ReviewStore:
        """Open (and create if needed) the store. SQLite files are integrity-checked first."""
        url = url or database_url()
        if url.startswith("sqlite:///") and url != "sqlite:///:memory:":
            path = Path(url.removeprefix("sqlite:///"))
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 0:
                check_sqlite_file(path)
        engine = create_engine(url, future=True)
        if engine.dialect.name == "sqlite":
            event.listen(engine, "connect", _sqlite_pragmas)
        store = cls(engine)
        try:
            metadata.create_all(engine)
        except DatabaseError as exc:
            raise StoreError(f"could not open the review store ({engine.dialect.name})") from exc
        return store

    def close(self) -> None:
        self.engine.dispose()

    def __enter__(self) -> ReviewStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # -- writing

    def upsert(self, reviews: Iterable[Review]) -> UpsertReport:
        """Insert new reviews; replace an existing one only with a newer edit (EC-IN-11/12).

        When an edit changes the text, the review's cached assignments are deleted
        so it is classified again.
        """
        report = UpsertReport()
        incoming = {r.review_id: r for r in reviews}
        ids = list(incoming)
        with self.engine.begin() as conn:
            existing: dict[str, Any] = {}
            for chunk in _chunks(ids):
                rows = conn.execute(
                    select(
                        reviews_table.c.review_id,
                        reviews_table.c.last_updated_ms,
                        reviews_table.c.text_hash,
                    ).where(reviews_table.c.review_id.in_(chunk))
                )
                existing.update({row.review_id: row for row in rows})
            new_rows = []
            for review_id, review in incoming.items():
                values = _values(review)
                old = existing.get(review_id)
                if old is None:
                    new_rows.append(values)
                    continue
                if values["last_updated_ms"] < old.last_updated_ms:
                    report.older_ignored += 1
                    continue
                current = conn.execute(
                    select(reviews_table).where(reviews_table.c.review_id == review_id)
                ).one()
                if all(getattr(current, k) == v for k, v in values.items()):
                    report.unchanged += 1
                    continue
                conn.execute(
                    update(reviews_table)
                    .where(reviews_table.c.review_id == review_id)
                    .values(**values)
                )
                report.updated += 1
                if values["text_hash"] != old.text_hash:
                    cleared = conn.execute(
                        delete(assignments_table).where(assignments_table.c.review_id == review_id)
                    )
                    report.assignments_cleared += cleared.rowcount or 0
            for chunk in _chunks(new_rows):
                conn.execute(insert(reviews_table), list(chunk))
            report.inserted = len(new_rows)
        log.info("store upsert", extra={"fields": report.to_dict()})
        return report

    def save_assignments(
        self, rows: Iterable[dict[str, Any]], taxonomy_version: int, prompt_version: str
    ) -> int:
        """Cache theme assignments for one taxonomy version (used from Phase 5)."""
        values = [
            {
                "review_id": r["review_id"],
                "taxonomy_version": taxonomy_version,
                "theme_id": r.get("theme_id"),
                "sentiment": r.get("sentiment"),
                "prompt_version": prompt_version,
            }
            for r in rows
        ]
        if not values:
            return 0
        with self.engine.begin() as conn:
            for chunk in _chunks([v["review_id"] for v in values]):
                conn.execute(
                    delete(assignments_table).where(
                        assignments_table.c.review_id.in_(chunk),
                        assignments_table.c.taxonomy_version == taxonomy_version,
                    )
                )
            for chunk in _chunks(values):
                conn.execute(insert(assignments_table), list(chunk))
        return len(values)

    def assignments(
        self, taxonomy_version: int, review_ids: Iterable[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Cached assignments for one taxonomy version, optionally only for some reviews."""
        query = select(assignments_table).where(
            assignments_table.c.taxonomy_version == taxonomy_version
        )
        with self.engine.connect() as conn:
            if review_ids is None:
                return {r.review_id: dict(r._mapping) for r in conn.execute(query)}
            result: dict[str, dict[str, Any]] = {}
            for chunk in _chunks(list(review_ids)):
                rows = conn.execute(query.where(assignments_table.c.review_id.in_(chunk)))
                result.update({r.review_id: dict(r._mapping) for r in rows})
            return result

    def clear_old_assignments(self, review_ids: Iterable[str], keep_version: int) -> int:
        """Delete assignments made under other taxonomy versions (EC-TH-11)."""
        removed = 0
        with self.engine.begin() as conn:
            for chunk in _chunks(list(review_ids)):
                result = conn.execute(
                    delete(assignments_table).where(
                        assignments_table.c.review_id.in_(chunk),
                        assignments_table.c.taxonomy_version != keep_version,
                    )
                )
                removed += result.rowcount or 0
        return removed

    # -- taxonomy versions

    def latest_taxonomy(self) -> Taxonomy | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                select(taxonomies_table).order_by(taxonomies_table.c.version.desc()).limit(1)
            ).first()
        return Taxonomy.model_validate_json(row.record) if row else None

    def taxonomy(self, version: int) -> Taxonomy | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                select(taxonomies_table).where(taxonomies_table.c.version == version)
            ).first()
        return Taxonomy.model_validate_json(row.record) if row else None

    def save_taxonomy(self, taxonomy: Taxonomy) -> None:
        """Store a taxonomy version. An existing version is replaced (examples may change)."""
        values = {
            "version": taxonomy.version,
            "record": taxonomy.model_dump_json(),
            "created_ms": _ms(datetime.now(tz=UTC)),
            "needs_rediscovery": False,
        }
        with self.engine.begin() as conn:
            conn.execute(
                delete(taxonomies_table).where(taxonomies_table.c.version == taxonomy.version)
            )
            conn.execute(insert(taxonomies_table), [values])

    def needs_rediscovery(self, version: int) -> bool:
        with self.engine.connect() as conn:
            value = conn.execute(
                select(taxonomies_table.c.needs_rediscovery).where(
                    taxonomies_table.c.version == version
                )
            ).scalar()
        return bool(value)

    def set_needs_rediscovery(self, version: int, value: bool = True) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                update(taxonomies_table)
                .where(taxonomies_table.c.version == version)
                .values(needs_rediscovery=value)
            )

    # -- reading

    def count(self) -> int:
        with self.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(reviews_table)).scalar_one()

    def latest_review_date(self) -> datetime | None:
        with self.engine.connect() as conn:
            ms = conn.execute(select(func.max(reviews_table.c.review_date_ms))).scalar()
        return _from_ms(ms) if ms is not None else None

    def reviews_between(self, start: datetime, end: datetime) -> list[Review]:
        """Reviews with ``start <= review_date < end``, oldest first."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(reviews_table)
                .where(
                    reviews_table.c.review_date_ms >= _ms(start),
                    reviews_table.c.review_date_ms < _ms(end),
                )
                .order_by(reviews_table.c.review_date_ms, reviews_table.c.review_id)
            )
            return [_row_to_review(r) for r in rows]

    def reviews_in_week(self, week: Week) -> int:
        """How many reviews the pulse week has; zero means ``SKIPPED_NO_DATA`` (EC-DATA-01)."""
        with self.engine.connect() as conn:
            return conn.execute(
                select(func.count())
                .select_from(reviews_table)
                .where(
                    reviews_table.c.review_date_ms >= _ms(week.start),
                    reviews_table.c.review_date_ms < _ms(week.end),
                )
            ).scalar_one()

    def counts_by_week(self, weeks: Sequence[Week]) -> dict[str, dict[int, int]]:
        """Reviews per week and star rating, for checks and statistics."""
        result: dict[str, dict[int, int]] = {w.label: dict.fromkeys(range(1, 6), 0) for w in weeks}
        if not weeks:
            return result
        for review in self.reviews_between(weeks[0].start, weeks[-1].end):
            result[Week.containing(review.review_date).label][review.rating] += 1
        return result

    def window(self, week: Week, weeks: int) -> Window:
        """The ``weeks``-week window ending with ``week`` (EC-DATA-03, EC-DATA-05)."""
        span = week.back(weeks)
        reviews = self.reviews_between(span[0].start, week.end)
        with_data = {Week.containing(r.review_date) for r in reviews}
        history = 0
        if with_data:
            history = len([w for w in span if w >= min(with_data)])
        # Near-duplicates: the same normalized text counts once for theming.
        seen: set[str] = set()
        unique: list[Review] = []
        removed = 0
        for review in reviews:
            if not review.themable:
                continue
            key = text_hash(review.text)
            if key in seen:
                removed += 1
                continue
            seen.add(key)
            unique.append(review)
        flags = []
        if history < MIN_WINDOW_WEEKS:
            flags.append("short_history")
        return Window(
            week=week,
            weeks=span,
            reviews=reviews,
            for_theming=unique,
            near_duplicates_removed=removed,
            weeks_of_history=history,
            flags=flags,
        )

    # -- housekeeping

    def apply_retention(self, week: Week, retention_weeks: int) -> int:
        """Delete reviews older than ``retention_weeks`` before the pulse week ends."""
        cutoff = week.back(retention_weeks)[0].start
        with self.engine.begin() as conn:
            result = conn.execute(
                delete(reviews_table).where(reviews_table.c.review_date_ms < _ms(cutoff))
            )
        deleted = result.rowcount or 0
        if deleted:
            log.info("retention", extra={"fields": {"deleted": deleted, "before": week.label}})
        return deleted


def _sqlite_pragmas(dbapi_connection: Any, _: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


def check_sqlite_file(path: Path) -> None:
    """Integrity-check a SQLite file; back it up and fail with instructions if damaged."""
    engine = create_engine(f"sqlite:///{path}")
    ok = False
    try:
        with engine.connect() as conn:
            ok = conn.execute(text("PRAGMA integrity_check")).scalar() == "ok"
    except DatabaseError:
        ok = False
    finally:
        engine.dispose()
    if ok:
        return
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%S")
    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
    shutil.move(str(path), backup)
    log.error("review store damaged", extra={"fields": {"backup": backup.name}})
    raise StoreCorruptError(
        f"the review store failed its integrity check and was moved to {backup.name}. "
        "Put the review exports back in data/raw/ and run again to rebuild it."
    )
