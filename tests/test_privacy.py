"""PII scrubber (Phase 2): EC-PII-01 … 09, EC-PII-12, EC-SEC-02, EC-DATA-10."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from pulse.config import load_settings
from pulse.ingest import IngestError
from pulse.privacy import REDACTED, dispose_raw_files, scrub, scrub_fields
from pulse.weeks import IST

CASES = yaml.safe_load(
    (Path(__file__).parent / "fixtures" / "pii_cases.yaml").read_text(encoding="utf-8")
)


def test_case_set_is_large_enough() -> None:
    assert len(CASES["pii"]) >= 90
    assert len(CASES["not_pii"]) >= 50


@pytest.mark.parametrize(("raw", "expected"), CASES["pii"], ids=lambda v: v[:40])
def test_pii_is_redacted(raw: str, expected: str) -> None:
    result = scrub(raw)
    assert result.text == expected
    assert result.redaction_count == expected.count(REDACTED)


@pytest.mark.parametrize("text", CASES["not_pii"], ids=lambda v: v[:40])
def test_non_pii_survives_unchanged(text: str) -> None:
    result = scrub(text)
    assert result.text == text
    assert result.redaction_count == 0


def test_hindi_and_emoji_untouched() -> None:
    text = "ऐप बहुत अच्छा है 😊 but KYC slow"
    assert scrub(text).text == text


def test_empty_values() -> None:
    assert scrub("").text == ""
    assert scrub(None).redaction_count == 0


def test_ec_pii_06_title_scrubbed_like_text() -> None:
    title, text, count = scrub_fields("Call 9876543210", "Rahul from support was rude")
    assert title == "Call [redacted]"
    assert text == "[redacted] from support was rude"
    assert count == 2


def test_ec_pii_09_result_never_holds_the_removed_value() -> None:
    result = scrub("mail someone@gmail.com or call 9876543210")
    dumped = repr(result) + str(vars(result))
    assert "someone@gmail.com" not in dumped
    assert "9876543210" not in dumped
    assert result.kinds == {"email": 1, "phone": 1}


def test_adjacent_redactions_count_once() -> None:
    result = scrub("Rahul Sharma")
    assert result.text == REDACTED
    assert result.redaction_count == 1


# ---------------------------------------------------------------- ingestion applies it


def test_ingestion_scrubs_title_and_text(tmp_path: Path, config_dir: Path) -> None:
    from datetime import datetime

    from pulse.ingest import ingest

    settings = load_settings(config_dir / "settings.yaml")
    raw = tmp_path / "raw"
    raw.mkdir()
    with (raw / "r.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["reviewId", "title", "content", "score", "at"])
        writer.writerow(["1", "Mail priya@gmail.com", "Agent Rohit never called 9876543210", 1,
                         "2026-12-30 10:00:00"])  # fmt: skip
    review = ingest(
        raw, settings.ingestion, settings.filtering, now=datetime(2027, 1, 4, tzinfo=IST)
    ).reviews[0]
    assert review.title == "Mail [redacted]"
    assert review.text == "Agent [redacted] never called [redacted]"
    assert review.redaction_count == 3


# ---------------------------------------------------------------- raw files (EC-PII-12)


def _raw_files(tmp_path: Path) -> Path:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "a.csv").write_text("x", encoding="utf-8")
    (raw / "b.json").write_text("[]", encoding="utf-8")
    (raw / "notes.xlsx").write_text("x", encoding="utf-8")
    return raw


def test_ec_pii_12_raw_files_deleted_after_success(tmp_path: Path) -> None:
    raw = _raw_files(tmp_path)
    handled = dispose_raw_files(raw, ["a.csv", "b.json"], delete=True, archive_dir=None)
    assert handled == ["a.csv", "b.json"]
    assert sorted(p.name for p in raw.iterdir()) == ["notes.xlsx"]  # rejected file stays


def test_ec_pii_12_raw_files_archived_when_configured(tmp_path: Path) -> None:
    raw = _raw_files(tmp_path)
    archive = tmp_path / "archive"
    dispose_raw_files(raw, ["a.csv"], delete=False, archive_dir=archive)
    (raw / "a.csv").write_text("again", encoding="utf-8")
    dispose_raw_files(raw, ["a.csv"], delete=False, archive_dir=archive)
    assert not (raw / "a.csv").exists()
    assert len(list(archive.iterdir())) == 2  # a second copy never overwrites the first


def test_ec_pii_12_raw_files_kept_after_failed_ingestion(tmp_path: Path, config_dir) -> None:
    from pulse.ingest import ingest_and_dispose

    settings = load_settings(config_dir / "settings.yaml")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "r.csv").write_text("Review Text,When\nhello there friend,2026-12-30\n", "utf-8")
    with pytest.raises(IngestError):
        ingest_and_dispose(raw, settings.ingestion, settings.filtering)
    assert (raw / "r.csv").exists()


def test_ec_pii_12_ingest_and_dispose_removes_files_on_success(tmp_path: Path, config_dir) -> None:
    from pulse.ingest import ingest_and_dispose

    settings = load_settings(config_dir / "settings.yaml")
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "r.csv").write_text("score,content,at\n4,fine app overall,2026-12-30\n", "utf-8")
    result = ingest_and_dispose(raw, settings.ingestion, settings.filtering)
    assert len(result.reviews) == 1
    assert not (raw / "r.csv").exists()


def test_archive_dir_inside_repository_rejected(config_dir: Path, tmp_path: Path) -> None:
    from pulse.config import ConfigError

    data = yaml.safe_load((config_dir / "settings.yaml").read_text(encoding="utf-8"))
    data["ingestion"]["delete_raw_after_ingest"] = False
    data["ingestion"]["archive_dir"] = "data/archive"
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError) as info:
        load_settings(path)
    assert "outside the repository" in str(info.value)
