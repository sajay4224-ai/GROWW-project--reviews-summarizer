"""Ingestion (Phase 1): one test per edge case EC-IN-01 … 14 and EC-PII-10."""

from __future__ import annotations

import csv
import io
import json
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pulse.config import load_settings
from pulse.ingest import (
    IngestError,
    SkipRow,
    detect_encoding,
    hash_review_id,
    ingest,
    parse_datetime,
    parse_rating,
)
from pulse.language import detect_language
from pulse.weeks import IST, Week

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=IST)  # Monday 09:00 IST, the scheduled run

PLAY_CONSOLE_HEADER = [
    "Package Name",
    "App Version Code",
    "App Version Name",
    "Reviewer Language",
    "Device",
    "Review Submit Date and Time",
    "Review Submit Millis Since Epoch",
    "Review Last Update Date and Time",
    "Review Last Update Millis Since Epoch",
    "Star Rating",
    "Review Title",
    "Review Text",
    "Developer Reply Date and Time",
    "Developer Reply Millis Since Epoch",
    "Developer Reply Text",
    "Review Link",
]


@pytest.fixture
def settings(config_dir: Path):
    return load_settings(config_dir / "settings.yaml")


@pytest.fixture
def raw(tmp_path: Path) -> Path:
    path = tmp_path / "raw"
    path.mkdir()
    return path


def run(raw: Path, settings, **kwargs):
    return ingest(raw, settings.ingestion, settings.filtering, now=NOW, **kwargs)


def write_csv(path: Path, header: list[str], rows: list[list], encoding: str = "utf-8") -> Path:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(rows)
    path.write_bytes(buffer.getvalue().encode(encoding))
    return path


def console_row(
    *,
    text: str = "KYC is stuck for three days now",
    rating: object = 2,
    submitted: str = "2026-12-30T10:15:00Z",
    updated: str = "",
    title: str = "",
    device: str = "Pixel 7",
    link: str = "https://play.google.com/apps/publish?review=gp:AOqpTOE1",
) -> list:
    return [
        "com.nextbillion.groww",
        "745",
        "7.45.2",
        "en",
        device,
        submitted,
        "",
        updated,
        "",
        rating,
        title,
        text,
        "",
        "",
        "",
        link,
    ]


SIMPLE_HEADER = ["reviewId", "userName", "content", "score", "at", "reviewCreatedVersion"]


def simple_row(review_id: str, text: str, score: object = 4, at: str = "2026-12-30 10:00:00"):
    return [review_id, "Rahul Sharma", text, score, at, "7.45.2"]


# ---------------------------------------------------------------- run-level input checks


def test_ec_in_01_no_files_fails_with_no_input(raw: Path, settings) -> None:
    with pytest.raises(IngestError) as info:
        run(raw, settings)
    assert info.value.reason == "no_input"


def test_ec_in_01_missing_folder_fails_with_no_input(tmp_path: Path, settings) -> None:
    with pytest.raises(IngestError) as info:
        run(tmp_path / "does-not-exist", settings)
    assert info.value.reason == "no_input"


def test_ec_in_02_header_only_file_means_no_new_data(raw: Path, settings) -> None:
    write_csv(raw / "reviews.csv", PLAY_CONSOLE_HEADER, [])
    result = run(raw, settings)
    assert result.reviews == []
    assert not result.report.has_new_data
    assert result.report.empty_files == ["reviews.csv"]


def test_ec_in_02_zero_byte_file_means_no_new_data(raw: Path, settings) -> None:
    (raw / "reviews.csv").write_bytes(b"")
    result = run(raw, settings)
    assert result.reviews == []
    assert result.report.empty_files == ["reviews.csv"]


def test_ec_in_03_unsupported_file_rejected_others_processed(raw: Path, settings) -> None:
    (raw / "reviews.xlsx").write_bytes(b"PK\x03\x04")
    write_csv(raw / "reviews.csv", PLAY_CONSOLE_HEADER, [console_row()])
    result = run(raw, settings)
    assert len(result.reviews) == 1
    assert "reviews.xlsx" in result.report.files_rejected
    assert ".csv or .json" in result.report.files_rejected["reviews.xlsx"]


def test_ec_in_03_only_unsupported_files_is_no_input(raw: Path, settings) -> None:
    (raw / "reviews.zip").write_bytes(b"PK\x03\x04")
    with pytest.raises(IngestError) as info:
        run(raw, settings)
    assert info.value.reason == "no_input"


def test_ec_in_14_stale_export_warns(raw: Path, settings) -> None:
    write_csv(raw / "r.csv", PLAY_CONSOLE_HEADER, [console_row(submitted="2026-12-20T10:00:00Z")])
    result = run(raw, settings)
    result.report.check_freshness(Week.parse("2026-W53"))
    assert "stale_export" in result.report.flags
    assert "2026-12-20" in result.report.warnings[0]


def test_ec_in_14_fresh_export_no_warning(raw: Path, settings) -> None:
    write_csv(raw / "r.csv", PLAY_CONSOLE_HEADER, [console_row(submitted="2027-01-03T12:00:00Z")])
    result = run(raw, settings)
    result.report.check_freshness(Week.parse("2026-W53"))
    assert result.report.flags == []


# ---------------------------------------------------------------- encoding


HINDI = "ऐप बहुत अच्छा है लेकिन KYC में देरी 😡"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"])
def test_ec_in_04_encodings_keep_hindi_and_emoji(raw: Path, settings, encoding: str) -> None:
    # Hindi is decoded correctly (checked with Hindi allowed), even though the
    # default settings then drop it as a non-English review.
    allow_hindi = settings.filtering.model_copy(update={"languages": ["en", "hi"]})
    english = "Great app 😊 but KYC “delays” are long"
    second = console_row(text=english, submitted="2026-12-31T10:00:00Z", link="gp:2")
    rows = [console_row(text=HINDI), second]
    write_csv(raw / "r.csv", PLAY_CONSOLE_HEADER, rows, encoding=encoding)
    result = ingest(raw, settings.ingestion, allow_hindi, now=NOW)
    assert [r.text for r in result.reviews] == [HINDI, english]
    assert result.reviews[0].language == "hi"


def test_ec_in_04_detect_encoding() -> None:
    assert detect_encoding("Review Text\n".encode("utf-16")) == "utf-16"
    assert detect_encoding("Review Text\n".encode("utf-16-le")) == "utf-16-le"
    assert detect_encoding("Review Text\n".encode("utf-16-be")) == "utf-16-be"
    assert detect_encoding("\ufeffReview".encode()) == "utf-8-sig"
    assert detect_encoding(HINDI.encode()) == "utf-8"


# ---------------------------------------------------------------- columns and allowlist


def test_ec_in_05_renamed_columns_map_through_aliases(raw: Path, settings) -> None:
    write_csv(raw / "r.csv", SIMPLE_HEADER, [simple_row("gp:1", "Withdrawal takes too long")])
    review = run(raw, settings).reviews[0]
    assert review.rating == 4
    assert review.text == "Withdrawal takes too long"
    assert review.app_version == "7.45.2"


def test_ec_in_05_column_names_match_case_and_spacing(raw: Path, settings) -> None:
    write_csv(
        raw / "r.csv",
        ["STAR RATING", "review_text", "Review-Submit-Date-and-Time"],
        [[5, "Great app for mutual funds", "2026-12-30T10:00:00Z"]],
    )
    assert run(raw, settings).reviews[0].rating == 5


def test_ec_in_05_missing_required_column_lists_columns(raw: Path, settings) -> None:
    write_csv(raw / "r.csv", ["Review Text", "When"], [["hello there friends", "2026-12-30"]])
    with pytest.raises(IngestError) as info:
        run(raw, settings)
    assert info.value.reason == "missing_columns"
    message = str(info.value)
    assert "rating" in message and "review_date" in message
    assert "Review Text, When" in message


def test_ec_in_06_ec_pii_10_identity_columns_never_kept(raw: Path, settings) -> None:
    header = [*SIMPLE_HEADER, "userImage", "Reviewer Email", "Some Future Column"]
    row = [
        *simple_row("gp:AOqpTOE1", "Good app overall for SIP"),
        "https://play-lh.googleusercontent.com/a/xyz",
        "someone@gmail.com",
        "secret",
    ]
    write_csv(raw / "r.csv", header, [row])
    write_csv(raw / "c.csv", PLAY_CONSOLE_HEADER, [console_row()])
    reviews = run(raw, settings).reviews
    assert len(reviews) == 2
    dumped = json.dumps([r.model_dump(mode="json") for r in reviews])
    for identity in (
        "Rahul Sharma",
        "play-lh.googleusercontent",
        "someone@gmail.com",
        "secret",
        "Pixel 7",
        "AOqpTOE1",
        "play.google.com",
    ):
        assert identity not in dumped
    assert set(reviews[0].model_dump()) == {
        "review_id",
        "rating",
        "title",
        "text",
        "review_date",
        "last_updated",
        "app_version",
        "language",
        "themable",
        "redaction_count",
    }


def test_review_id_is_a_hash_never_the_source_id() -> None:
    hashed = hash_review_id("gp:AOqpTOE1", NOW, "text")
    assert len(hashed) == 64
    assert "AOqpTOE1" not in hashed
    assert hashed == hash_review_id(" gp:AOqpTOE1 ", NOW, "other text")


def test_review_id_without_source_id_uses_date_and_text() -> None:
    assert hash_review_id(None, NOW, "a") != hash_review_id(None, NOW, "b")
    assert hash_review_id(None, NOW, "a") == hash_review_id("", NOW, "a")


# ---------------------------------------------------------------- malformed rows


def test_ec_in_07_quoted_newlines_and_commas_survive(raw: Path, settings) -> None:
    text = 'Line one, with a comma\nLine two "quoted"'
    write_csv(raw / "r.csv", PLAY_CONSOLE_HEADER, [console_row(text=text)])
    assert run(raw, settings).reviews[0].text == text


def test_ec_in_07_doubled_quotes_are_escapes_not_errors(raw: Path, settings) -> None:
    # A file where a few reviews contain "" escapes used to make the sniffer
    # turn off double quoting and reject those rows.
    texts = [f"review number {i} is fine" for i in range(30)]
    texts[5] = 'the "groww"" itself earns money'
    texts[9] = 'they said ""wait"" again'
    write_csv(raw / "r.csv", SIMPLE_HEADER, [simple_row(str(i), t) for i, t in enumerate(texts)])
    result = run(raw, settings)
    assert result.report.skipped["malformed_row"] == 0
    assert 'the "groww"" itself earns money' in {r.text for r in result.reviews}


def test_ec_in_07_wrong_field_count_skipped_and_counted(raw: Path, settings) -> None:
    path = write_csv(raw / "r.csv", SIMPLE_HEADER, [simple_row("1", "fine review text here")])
    with path.open("a", encoding="utf-8") as handle:
        handle.write("2,only,three\n")
    result = run(raw, settings)
    assert len(result.reviews) == 1
    assert result.report.skipped["malformed_row"] == 1


def test_ec_in_07_more_than_5_percent_invalid_flags_run(raw: Path, settings) -> None:
    rows = [simple_row(str(i), "fine review text here") for i in range(18)]
    rows += [simple_row("bad1", "x", score="ten"), simple_row("bad2", "y", score="")]
    write_csv(raw / "r.csv", SIMPLE_HEADER, rows)
    report = run(raw, settings).report
    assert report.invalid_share == pytest.approx(0.10)
    assert "high_invalid_row_share" in report.flags


def test_ec_in_07_under_threshold_not_flagged(raw: Path, settings) -> None:
    rows = [simple_row(str(i), "fine review text here") for i in range(40)]
    rows.append(simple_row("bad", "x", score="ten"))
    write_csv(raw / "r.csv", SIMPLE_HEADER, rows)
    assert run(raw, settings).report.flags == []


# ---------------------------------------------------------------- dates and ratings


@pytest.mark.parametrize(
    ("value", "expected_ist"),
    [
        ("2026-12-30T10:15:00Z", datetime(2026, 12, 30, 15, 45, tzinfo=IST)),
        ("2026-12-30T10:15:00+05:30", datetime(2026, 12, 30, 10, 15, tzinfo=IST)),
        ("2026-12-30 10:15:00", datetime(2026, 12, 30, 15, 45, tzinfo=IST)),  # naive → UTC
        ("2026-12-30", datetime(2026, 12, 30, 5, 30, tzinfo=IST)),
        ("30/12/2026 10:15", datetime(2026, 12, 30, 15, 45, tzinfo=IST)),
        ("Dec 30, 2026", datetime(2026, 12, 30, 5, 30, tzinfo=IST)),
        ("1798625700000", datetime(2026, 12, 30, 15, 45, tzinfo=IST)),  # epoch ms
        ("1798625700", datetime(2026, 12, 30, 15, 45, tzinfo=IST)),  # epoch s
        (1798625700000, datetime(2026, 12, 30, 15, 45, tzinfo=IST)),
    ],
)
def test_ec_in_08_date_formats_converted_to_ist(value, expected_ist) -> None:
    parsed = parse_datetime(value, UTC)  # type: ignore[arg-type]
    assert parsed == expected_ist
    assert parsed.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("value", ["", "yesterday", "2026-13-45", None, True])
def test_ec_in_08_unparseable_dates_skipped(value) -> None:
    with pytest.raises(SkipRow):
        parse_datetime(value, UTC)  # type: ignore[arg-type]


def test_ec_in_08_bad_dates_counted(raw: Path, settings) -> None:
    write_csv(
        raw / "r.csv",
        SIMPLE_HEADER,
        [simple_row("1", "fine review text", at="soon"), simple_row("2", "ok review text")],
    )
    result = run(raw, settings)
    assert len(result.reviews) == 1
    assert result.report.skipped["invalid_date"] == 1


def test_ec_in_09_future_and_pre_2016_dates_skipped(raw: Path, settings) -> None:
    rows = [
        simple_row("1", "from the future", at="2027-02-01 00:00:00"),
        simple_row("2", "from long ago", at="2014-05-01 00:00:00"),
        simple_row("3", "a normal review", at="2026-12-31 00:00:00"),
    ]
    write_csv(raw / "r.csv", SIMPLE_HEADER, rows)
    result = run(raw, settings)
    assert [r.text for r in result.reviews] == ["a normal review"]
    assert result.report.skipped["invalid_date"] == 2


@pytest.mark.parametrize("value", ["0", "6", "-1", "3.5", "", "five", None, "nan"])
def test_ec_in_10_invalid_ratings_skipped_not_guessed(value) -> None:
    with pytest.raises(SkipRow) as info:
        parse_rating(value)
    assert info.value.reason == "invalid_rating"


@pytest.mark.parametrize(
    ("value", "expected"), [("1", 1), ("5", 5), (" 4 ", 4), ("3.0", 3), (2, 2)]
)
def test_ec_in_10_valid_ratings(value, expected) -> None:
    assert parse_rating(value) == expected


# ---------------------------------------------------------------- duplicates and edits


def test_ec_in_11_overlapping_files_deduplicated_order_independent(
    tmp_path: Path, settings
) -> None:
    rows_a = [simple_row(str(i), f"review number {i} text") for i in range(5)]
    rows_b = [simple_row(str(i), f"review number {i} text") for i in range(3, 8)]
    results = []
    for order in (("a.csv", "b.csv"), ("z.csv", "b.csv")):
        raw = tmp_path / "-".join(order)
        raw.mkdir()
        write_csv(raw / order[0], SIMPLE_HEADER, rows_a)
        write_csv(raw / order[1], SIMPLE_HEADER, rows_b)
        results.append(run(raw, settings))
    assert len(results[0].reviews) == 8
    assert results[0].report.skipped["duplicate"] == 2
    assert results[0].reviews == results[1].reviews


def test_ec_in_12_edited_review_keeps_latest_version(tmp_path: Path, settings) -> None:
    # Play Console: same review link, new text, rating and last-updated time.
    old = console_row(text="Great app for investing", rating=5, updated="2026-12-30T11:00:00Z")
    new = console_row(
        text="Withdrawals failing since update", rating=1, updated="2027-01-02T10:00:00Z"
    )
    outcomes = []
    for name, first, second in (("ab", old, new), ("ba", new, old)):
        raw = tmp_path / name
        raw.mkdir()
        write_csv(raw / "1.csv", PLAY_CONSOLE_HEADER, [first])
        write_csv(raw / "2.csv", PLAY_CONSOLE_HEADER, [second])
        outcomes.append(run(raw, settings).reviews)
    for reviews in outcomes:
        assert len(reviews) == 1
        assert reviews[0].rating == 1
        assert reviews[0].text == "Withdrawals failing since update"
    assert outcomes[0] == outcomes[1]


def test_ec_in_12_edit_in_the_same_file(raw: Path, settings) -> None:
    header = [*SIMPLE_HEADER, "updated_at"]
    rows = [
        [*simple_row("gp:9", "Withdrawals failing since update", score=1), "2027-01-02 10:00:00"],
        [*simple_row("gp:9", "Great app for investing", score=5), "2026-12-30 11:00:00"],
    ]
    write_csv(raw / "r.csv", header, rows)
    reviews = run(raw, settings).reviews
    assert [(r.rating, r.text) for r in reviews] == [(1, "Withdrawals failing since update")]


# ---------------------------------------------------------------- JSON and language


def test_json_export_is_read(raw: Path, settings) -> None:
    data = [
        {
            "reviewId": "gp:1",
            "userName": "A Person",
            "content": "Orders fail at market open",
            "score": 1,
            "at": "2026-12-30T04:00:00Z",
        },
        {
            "reviewId": "gp:2",
            "content": "Bahut accha app hai yaar",
            "score": 5,
            "at": 1798625700000,
        },
        "not an object",
    ]
    (raw / "reviews.json").write_text(json.dumps({"reviews": data}), encoding="utf-8")
    result = run(raw, settings)
    assert [r.rating for r in result.reviews] == [1]  # the Hinglish review is dropped
    assert result.report.skipped["other_language"] == 1
    assert result.report.skipped["malformed_row"] == 1
    assert "A Person" not in json.dumps([r.model_dump(mode="json") for r in result.reviews])


def test_invalid_json_file_fails_clearly(raw: Path, settings) -> None:
    (raw / "reviews.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(IngestError) as info:
        run(raw, settings)
    assert info.value.reason == "malformed_file"


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("KYC verification is stuck for a week", "en"),
        ("good", "en"),
        ("paise nikal nahi rahe hai", "hinglish"),
        ("sir mera groww ka account open nahi ho raha pls kuch kijiye", "hinglish"),
        ("e vaai app work korche na update korar poreo sob data vul", "hinglish"),
        ("ऐप बहुत अच्छा है", "hi"),
        ("অ্যাপ ভালো না", "bn"),
        ("😡😡😡", "und"),
        ("12345", "und"),
        ("very nice aap", "en"),  # "aap" is usually a misspelling of "app"
        ("India ka best", "hinglish"),
        ("grow chart ko or achcha kro", "hinglish"),
        ("csbaacc za d cs c dsebzas cs d xx", "und"),
        ("My SIP was debited twice this month", "en"),
        ("the app is ok but charts lag", "en"),
    ],
)
def test_language_detection(text: str, language: str) -> None:
    assert detect_language(text) == language


def test_only_english_reviews_are_kept(raw: Path, settings) -> None:
    texts = [
        "KYC verification is stuck for a week",
        "worst app",
        "paise nikal nahi rahe hai",
        "ऐप बहुत अच्छा है",
        "😡😡😡",
        "The app is very slow during market hours",
    ]
    write_csv(raw / "r.csv", SIMPLE_HEADER, [simple_row(str(i), t) for i, t in enumerate(texts)])
    result = run(raw, settings)
    kept = {r.text: r.themable for r in result.reviews}
    assert kept == {
        "KYC verification is stuck for a week": True,
        "worst app": False,  # English, but too short to theme (EC-DATA-07)
        "The app is very slow during market hours": True,
    }
    assert {r.language for r in result.reviews} == {"en"}
    assert result.report.skipped["other_language"] == 3
    assert result.report.invalid_rows == 0  # dropping other languages isn't an error


def test_text_is_cleaned(raw: Path, settings) -> None:
    messy = "  Orders\u200b  keep   failing\r\n\r\n\r\n\r\nplease\tfix  "
    write_csv(raw / "r.csv", SIMPLE_HEADER, [simple_row("1", messy)])
    assert run(raw, settings).reviews[0].text == "Orders keep failing\n\nplease fix"


def test_title_only_review_uses_title_as_text(raw: Path, settings) -> None:
    write_csv(
        raw / "r.csv", PLAY_CONSOLE_HEADER, [console_row(text="", title="Charges are hidden")]
    )
    review = run(raw, settings).reviews[0]
    assert review.text == "Charges are hidden"
    assert review.title is None


def test_empty_review_skipped(raw: Path, settings) -> None:
    write_csv(raw / "r.csv", PLAY_CONSOLE_HEADER, [console_row(text="")])
    assert run(raw, settings).report.skipped["empty_text"] == 1


def test_report_has_no_review_content(raw: Path, settings) -> None:
    write_csv(raw / "r.csv", SIMPLE_HEADER, [simple_row("gp:1", "Secret complaint text")])
    report = json.dumps(run(raw, settings).report.to_dict())
    assert "Secret complaint" not in report
    assert "Rahul" not in report


# ---------------------------------------------------------------- large files


def test_ec_in_13_large_export_streams_within_memory_limit(raw: Path, settings) -> None:
    # 100k rows, all but the last 1,000 older than the window: only those are kept.
    header = ["reviewId", "content", "score", "at"]
    with (raw / "big.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for i in range(100_000):
            day = "2026-06-01" if i < 99_000 else "2026-12-30"
            writer.writerow(
                [f"gp:{i}", f"review {i} about withdrawals and kyc delays " * 3, 3, day]
            )
    since = Week.parse("2026-W53").back(12)[0].start
    tracemalloc.start()
    result = run(raw, settings, since=since)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert result.report.rows_read == 100_000
    assert len(result.reviews) == 1_000
    assert result.report.skipped["out_of_window"] == 99_000
    assert result.report.flags == []
    assert peak < 40 * 1024 * 1024, f"peak memory {peak / 1e6:.1f} MB"
