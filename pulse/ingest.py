"""Read public review export files into normalized ``Review`` records (architecture §3.1, §4.2).

Flow for each file in ``data/raw/``:

1. Reject anything that isn't ``.csv`` or ``.json``; keep going with the rest (EC-IN-03).
2. Detect the encoding: byte-order mark, then UTF-16 without one, then UTF-8 (EC-IN-04).
3. Stream the rows, so a large export never has to fit in memory (EC-IN-13).
4. Map source columns to normalized fields through the configured aliases; stop
   with the list of columns seen if a required one is missing (EC-IN-05).
5. Keep only the allowlisted fields; every other column is dropped here (EC-IN-06, EC-PII-10).
6. Validate each row; skip and count the ones that fail, by reason (EC-IN-07 … 10).
7. Deduplicate by hashed review ID across all files, keeping the latest edit,
   whatever order the files are read in (EC-IN-11, EC-IN-12).

Nothing in this module logs review text, titles or source IDs.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pulse.config import (
    OPTIONAL_REVIEW_FIELDS,
    REQUIRED_REVIEW_FIELDS,
    FilteringSettings,
    IngestionSettings,
)
from pulse.language import clean_text, detect_language, is_themable
from pulse.logs import get_logger
from pulse.models import Review
from pulse.privacy import dispose_raw_files, scrub_fields
from pulse.weeks import IST, Week

log = get_logger(__name__)

SUPPORTED_SUFFIXES = (".csv", ".json")
EARLIEST_REVIEW = datetime(2016, 1, 1, tzinfo=IST)  # before the app existed (EC-IN-09)
FUTURE_TOLERANCE = timedelta(hours=1)  # clock skew between the export and this machine

RawRow = Mapping[str, Any]


class IngestError(Exception):
    """Ingestion can't continue. ``reason`` is recorded in the run record."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class SkipRow(Exception):
    """A row that isn't kept. ``reason`` is counted in the report."""

    def __init__(self, reason: str, review_date: datetime | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.review_date = review_date  # set for valid rows outside the window


# ---------------------------------------------------------------- report


@dataclass
class IngestionReport:
    """Counts for the run record. Holds no review content."""

    files_read: list[str] = field(default_factory=list)
    files_rejected: dict[str, str] = field(default_factory=dict)
    empty_files: list[str] = field(default_factory=list)
    encodings: dict[str, str] = field(default_factory=dict)
    rows_read: int = 0
    rows_kept: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    newest_review: datetime | None = None
    max_invalid_row_share: float = 0.05
    warnings: list[str] = field(default_factory=list)

    @property
    def invalid_rows(self) -> int:
        """Rows that couldn't be used (not duplicates or rows outside the window)."""
        kept_out = ("duplicate", "out_of_window", "other_language")
        return sum(n for r, n in self.skipped.items() if r not in kept_out)

    @property
    def invalid_share(self) -> float:
        return self.invalid_rows / self.rows_read if self.rows_read else 0.0

    @property
    def flags(self) -> list[str]:
        flags = []
        if self.invalid_share > self.max_invalid_row_share:
            flags.append("high_invalid_row_share")  # EC-IN-07
        if any(w.startswith("stale_export") for w in self.warnings):
            flags.append("stale_export")  # EC-IN-14
        return flags

    @property
    def has_new_data(self) -> bool:
        return self.rows_kept > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_read": self.files_read,
            "files_rejected": self.files_rejected,
            "empty_files": self.empty_files,
            "encodings": self.encodings,
            "rows_read": self.rows_read,
            "rows_kept": self.rows_kept,
            "skipped": dict(sorted(self.skipped.items())),
            "invalid_share": round(self.invalid_share, 4),
            "newest_review": self.newest_review.isoformat() if self.newest_review else None,
            "warnings": self.warnings,
            "flags": self.flags,
        }

    def note_date(self, review_date: datetime) -> None:
        if self.newest_review is None or review_date > self.newest_review:
            self.newest_review = review_date

    def check_freshness(self, week: Week) -> None:
        """Warn when the export ends before the pulse week does (EC-IN-14)."""
        if self.newest_review is not None and self.newest_review < week.end - timedelta(days=1):
            day = self.newest_review.date().isoformat()
            warning = f"stale_export: newest review is from {day}, before {week.label} ended"
            if warning not in self.warnings:
                self.warnings.append(warning)
                log.warning("stale export", extra={"fields": {"newest": day, "week": week.label}})


@dataclass
class IngestionResult:
    reviews: list[Review]
    report: IngestionReport


# ---------------------------------------------------------------- encoding


def detect_encoding(head: bytes) -> str:
    """The codec for a file that starts with ``head`` (EC-IN-04)."""
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"  # the codec reads the BOM to pick the byte order
    # UTF-16 without a BOM: mostly-ASCII text has a NUL in every other byte.
    sample = head[:4096]
    if len(sample) >= 4:
        even_nuls = sample[0::2].count(0)
        odd_nuls = sample[1::2].count(0)
        half = len(sample) / 2
        if odd_nuls > 0.3 * half and even_nuls < 0.05 * half:
            return "utf-16-le"
        if even_nuls > 0.3 * half and odd_nuls < 0.05 * half:
            return "utf-16-be"
    try:
        # A multi-byte character may be cut at the end of the sample.
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=False)
        return "utf-8"
    except UnicodeDecodeError:
        pass
    from charset_normalizer import from_bytes

    best = from_bytes(head).best()
    if best is None:
        raise IngestError("unreadable_encoding", "could not detect the file's text encoding")
    return best.encoding


def _open_text(path: Path) -> tuple[io.TextIOWrapper, str]:
    with path.open("rb") as raw:
        head = raw.read(65536)
    encoding = detect_encoding(head)
    return path.open("r", encoding=encoding, errors="strict", newline=""), encoding


# ---------------------------------------------------------------- sources


class ReviewSource(Protocol):
    """Reads one file type into raw rows (source column name → value)."""

    suffix: str

    def read(self, path: Path, report: IngestionReport) -> Iterator[RawRow]: ...


class CsvSource:
    """Streaming CSV reader; handles quoted newlines and embedded commas (EC-IN-07)."""

    suffix = ".csv"

    def read(self, path: Path, report: IngestionReport) -> Iterator[RawRow]:
        handle, encoding = _open_text(path)
        report.encodings[path.name] = encoding
        with handle:
            try:
                sample = handle.read(8192)
                handle.seek(0)
                # Only the delimiter is sniffed. The sniffer's other guesses are unreliable
                # (it can decide that "" isn't an escaped quote), so quoting stays standard.
                try:
                    delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
                except csv.Error:
                    delimiter = ","
                reader = csv.reader(handle, dialect=csv.excel, delimiter=delimiter)
                header = next(reader, None)
                if header is None:
                    return
                header = [h.strip().lstrip("\ufeff") for h in header]
                yield {"__header__": header}
                for line in reader:
                    if not any(cell.strip() for cell in line):
                        continue  # blank line
                    if len(line) != len(header):
                        yield {"__invalid__": "wrong_field_count"}
                        continue
                    yield dict(zip(header, line, strict=True))
            except UnicodeDecodeError as exc:
                raise IngestError(
                    "unreadable_encoding", f"{path.name}: text is not valid {encoding}"
                ) from exc
            except csv.Error as exc:
                raise IngestError(
                    "malformed_file", f"{path.name}: CSV could not be parsed"
                ) from exc


class JsonSource:
    """JSON exports: a list of review objects, or an object holding one under ``reviews``."""

    suffix = ".json"

    def read(self, path: Path, report: IngestionReport) -> Iterator[RawRow]:
        handle, encoding = _open_text(path)
        report.encodings[path.name] = encoding
        with handle:
            try:
                data = json.load(handle)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise IngestError("malformed_file", f"{path.name}: not valid JSON") from exc
        if isinstance(data, dict):
            data = data.get("reviews", data.get("data"))
        if not isinstance(data, list):
            raise IngestError("malformed_file", f"{path.name}: expected a list of reviews")
        keys: list[str] = []
        for item in data:
            if isinstance(item, dict):
                keys.extend(k for k in item if k not in keys)
        yield {"__header__": keys}
        for item in data:
            if isinstance(item, dict):
                yield item
            else:
                yield {"__invalid__": "not_an_object"}


SOURCES: dict[str, ReviewSource] = {s.suffix: s for s in (CsvSource(), JsonSource())}


# ---------------------------------------------------------------- columns


def _norm_column(name: str) -> str:
    return re.sub(r"[\s_\-]+", " ", name.strip().lower())


def map_columns(header: Iterable[str], aliases: Mapping[str, list[str]], file_name: str) -> dict:
    """Map normalized field → source column. Columns not mapped are dropped (EC-IN-06).

    When several aliases of a field are present, the first alias in the config wins.
    """
    by_norm = {}
    for column in header:
        by_norm.setdefault(_norm_column(column), column)
    mapping: dict[str, list[str]] = {}
    for fld in (*REQUIRED_REVIEW_FIELDS, *OPTIONAL_REVIEW_FIELDS):
        found = [
            by_norm[_norm_column(a)] for a in aliases.get(fld, []) if _norm_column(a) in by_norm
        ]
        if found:
            mapping[fld] = list(dict.fromkeys(found))
    missing = [f for f in REQUIRED_REVIEW_FIELDS if f not in mapping]
    if missing:
        seen = ", ".join(sorted(header)) or "(none)"
        raise IngestError(
            "missing_columns",
            f"{file_name}: required fields {missing} not found. Columns in the file: {seen}. "
            "Add the column name to ingestion.column_aliases in config/settings.yaml.",
        )
    return mapping


# ---------------------------------------------------------------- field parsing

_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)


def parse_datetime(value: Any, naive_tz: ZoneInfo) -> datetime:
    """Parse ISO 8601, common date formats and epoch seconds or milliseconds (EC-IN-08).

    Timestamps without a timezone are read in ``naive_tz``. The result is in IST.
    """
    if value is None:
        raise SkipRow("invalid_date")
    if isinstance(value, bool):
        raise SkipRow("invalid_date")
    if isinstance(value, int | float):
        return _from_epoch(float(value))
    text = str(value).strip()
    if not text:
        raise SkipRow("invalid_date")
    if re.fullmatch(r"\d{9,13}(\.\d+)?", text):
        return _from_epoch(float(text))
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in _DATE_FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)  # noqa: DTZ007 - zone attached below
                break
            except ValueError:
                continue
    if parsed is None:
        raise SkipRow("invalid_date")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=naive_tz)
    return parsed.astimezone(IST)


def _from_epoch(number: float) -> datetime:
    seconds = number / 1000 if number > 1e11 else number  # milliseconds vs seconds
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).astimezone(IST)
    except (OverflowError, OSError, ValueError) as exc:
        raise SkipRow("invalid_date") from exc


def parse_rating(value: Any) -> int:
    """An integer 1–5. Anything else is skipped, never guessed (EC-IN-10)."""
    if value is None or isinstance(value, bool):
        raise SkipRow("invalid_rating")
    text = str(value).strip()
    try:
        number = float(text)
    except ValueError as exc:
        raise SkipRow("invalid_rating") from exc
    if not number.is_integer() or not 1 <= number <= 5:
        raise SkipRow("invalid_rating")
    return int(number)


def hash_review_id(source_id: str | None, review_date: datetime, text: str) -> str:
    """SHA-256 of the source ID, or of date + text when there is none. Never the ID itself."""
    if source_id:
        material = "id:" + source_id.strip()
    else:
        material = "dt:" + review_date.isoformat() + "\n" + text
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = clean_text(str(value))
    return text or None


def _first(row: RawRow, columns: list[str]) -> Any:
    for column in columns:
        value = row.get(column)
        if value is not None and str(value).strip() != "":
            return value
    return None


def normalize_row(
    row: RawRow,
    mapping: Mapping[str, list[str]],
    naive_tz: ZoneInfo,
    filtering: FilteringSettings,
    now: datetime,
    since: datetime | None = None,
) -> Review:
    """Build a ``Review`` from allowlisted fields only, or raise ``SkipRow``."""
    rating = parse_rating(_first(row, mapping["rating"]))
    text = _clean(_first(row, mapping["text"]))
    title = _clean(_first(row, mapping.get("title", [])))
    if text is None:
        if title is None:
            raise SkipRow("empty_text")
        text, title = title, None  # some exports put short reviews in the title only
    review_date = parse_datetime(_first(row, mapping["review_date"]), naive_tz)
    if review_date > now + FUTURE_TOLERANCE or review_date < EARLIEST_REVIEW:
        raise SkipRow("invalid_date")  # EC-IN-09
    if since is not None and review_date < since:
        raise SkipRow("out_of_window", review_date)  # dropped early (EC-IN-13)
    # PII is removed before anything else sees the text (EC-PII-06).
    title, text, redactions = scrub_fields(title, text)
    updated_raw = _first(row, mapping.get("last_updated", []))
    last_updated = review_date
    if updated_raw is not None:
        try:
            last_updated = max(parse_datetime(updated_raw, naive_tz), review_date)
        except SkipRow:
            last_updated = review_date  # the review itself is fine; ignore a bad edit date
    source_id = _clean(_first(row, mapping.get("review_id", [])))
    language = detect_language(f"{title or ''} {text}")
    if language not in filtering.languages:
        raise SkipRow("other_language")  # only the configured languages are kept
    return Review(
        review_id=hash_review_id(source_id, review_date, text),
        rating=rating,
        title=title,
        text=text,
        review_date=review_date,
        last_updated=last_updated,
        app_version=_clean(_first(row, mapping.get("app_version", []))),
        language=language,
        themable=is_themable(text, language, filtering.min_words, filtering.languages),
        redaction_count=redactions,
    )


# ---------------------------------------------------------------- dedup


def _newer(a: Review, b: Review) -> Review:
    """The later edit; ties broken by content so file order never matters (EC-IN-11/12)."""
    key_a = (a.last_updated, a.rating, a.text, a.title or "", a.app_version or "")
    key_b = (b.last_updated, b.rating, b.text, b.title or "", b.app_version or "")
    return a if key_a >= key_b else b


# ---------------------------------------------------------------- entry point


def ingest(
    raw_dir: Path,
    ingestion: IngestionSettings,
    filtering: FilteringSettings,
    *,
    now: datetime | None = None,
    since: datetime | None = None,
) -> IngestionResult:
    """Read every export in ``raw_dir``.

    ``since`` drops reviews older than the window start as they are read, so a
    large export only keeps what the run needs (EC-IN-13).

    Raises ``IngestError`` with reason ``no_input`` when there are no files at
    all (EC-IN-01) and ``missing_columns`` when a file lacks a required field
    (EC-IN-05). Empty files simply add no data (EC-IN-02).
    """
    now = now or datetime.now(tz=UTC)
    naive_tz = ZoneInfo(ingestion.naive_timestamp_timezone)
    report = IngestionReport(max_invalid_row_share=ingestion.max_invalid_row_share)

    files = []
    if raw_dir.is_dir():
        files = sorted(p for p in raw_dir.iterdir() if p.is_file() and not p.name.startswith("."))
    if not files:
        raise IngestError("no_input", f"no export files found in {raw_dir}")

    latest: dict[str, Review] = {}
    for path in files:
        source = SOURCES.get(path.suffix.lower())
        if source is None:
            report.files_rejected[path.name] = (
                f"unsupported file type {path.suffix or '(none)'}; use "
                + " or ".join(SUPPORTED_SUFFIXES)
            )
            log.warning("file rejected", extra={"fields": {"file": path.name, "type": path.suffix}})
            continue
        rows_before = report.rows_read
        mapping: dict | None = None
        for row in source.read(path, report):
            if "__header__" in row:
                mapping = map_columns(row["__header__"], ingestion.column_aliases, path.name)
                continue
            report.rows_read += 1
            if "__invalid__" in row:
                report.skipped["malformed_row"] += 1
                continue
            assert mapping is not None
            try:
                review = normalize_row(row, mapping, naive_tz, filtering, now, since)
            except SkipRow as skip:
                report.skipped[skip.reason] += 1
                if skip.review_date is not None:
                    report.note_date(skip.review_date)
                continue
            report.note_date(review.review_date)
            previous = latest.get(review.review_id)
            if previous is not None:
                report.skipped["duplicate"] += 1
                review = _newer(previous, review)
            latest[review.review_id] = review
        report.files_read.append(path.name)
        if report.rows_read == rows_before:
            report.empty_files.append(path.name)

    if not report.files_read:
        raise IngestError(
            "no_input",
            f"no supported export files in {raw_dir}; rejected: {sorted(report.files_rejected)}",
        )

    reviews = sorted(latest.values(), key=lambda r: (r.review_date, r.review_id))
    report.rows_kept = len(reviews)
    log.info(
        "ingestion finished",
        extra={
            "fields": {
                "files": len(report.files_read),
                "rows_read": report.rows_read,
                "rows_kept": report.rows_kept,
                "invalid_share": round(report.invalid_share, 4),
            }
        },
    )
    return IngestionResult(reviews=reviews, report=report)


def ingest_and_dispose(
    raw_dir: Path,
    ingestion: IngestionSettings,
    filtering: FilteringSettings,
    **kwargs: Any,
) -> IngestionResult:
    """``ingest``, then delete or archive the files that were read (EC-PII-12).

    If ingestion fails, the files are left in place so the run can be retried.
    """
    result = ingest(raw_dir, ingestion, filtering, **kwargs)
    dispose_raw_files(
        raw_dir,
        result.report.files_read,
        delete=ingestion.delete_raw_after_ingest,
        archive_dir=ingestion.archive_dir,
    )
    return result
