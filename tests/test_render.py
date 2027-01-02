"""Rendering and validation (plan Phase 8)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
from dataclasses import replace
from datetime import date, timedelta
from itertools import count
from pathlib import Path

import pytest
from google.genai import types

from pulse.actions import ActionIdea, ActionReport
from pulse.config import Taxonomy, Theme, load_settings
from pulse.models import Review
from pulse.quotes import Quote, QuoteReport
from pulse.rank import rank
from pulse.render import (
    RenderError,
    build,
    csv_safe,
    escape_markdown,
    fit,
    pulse_json,
    render_text,
    save,
    title_line,
    validate,
    word_count,
    write_csv,
)
from pulse.store import Window
from pulse.weeks import Week

SNAPSHOTS = Path(__file__).parent / "snapshots"
WEEK = Week.parse("2026-W51")
TAXONOMY = Taxonomy(
    version=2,
    pinned=False,
    themes=[
        Theme(id="withdrawals", name="Withdrawals and payments", description="Money out."),
        Theme(id="support", name="Customer support", description="Help."),
        Theme(id="kyc", name="KYC and onboarding", description="Accounts."),
        Theme(id="app", name="App speed and crashes", description="Bugs."),
    ],
)
_ids = count()


@pytest.fixture
def settings():
    return load_settings()


def make(theme, weeks_back=0, sentiment="negative", rating=2, day=None, text="Some words here"):
    n = next(_ids)
    day = n % 7 if day is None else day
    when = WEEK.previous(weeks_back).start + timedelta(days=day, hours=10, minutes=n % 60)
    review = Review(
        review_id=hashlib.sha256(f"render{n}".encode()).hexdigest(),
        rating=rating,
        text=f"{text} {n}",
        review_date=when,
        last_updated=when,
        language="en",
        themable=True,
    )
    return review, {"theme_id": theme, "sentiment": sentiment}


def many(n, theme, **kw):
    return [make(theme, **kw) for _ in range(n)]


def ranking_of(rows, settings):
    reviews = sorted((r for r, _ in rows), key=lambda r: r.review_date)
    window = Window(WEEK, WEEK.back(12), reviews, reviews, 0, 12)
    return rank(window, {r.review_id: a for r, a in rows}, TAXONOMY, settings)


QUOTE_TEXT = {
    "withdrawals": "My withdrawal has been stuck for five days and nobody tells me when",
    "support": "Support closed my ticket without an answer",
    "kyc": "KYC verification is pending for two weeks after uploading documents again",
    "app": "The app froze during market hours and I could not sell",
}
IDEAS = {
    "withdrawals": (
        "Show the expected settlement time on every pending withdrawal",
        "Most withdrawal reviews ask where their money is.",
        "Product",
    ),
    "support": (
        "Keep tickets open until the customer confirms the fix",
        "Closed-without-answer is the top support complaint.",
        "Support",
    ),
    "kyc": (
        "Name the failed KYC document and how to upload it again",
        "Repeated uploads come up in most KYC reviews.",
        "Engineering",
    ),
    "app": (
        "Add a status banner in the app during outages, with the expected recovery time",
        "The spike day was mostly crash reports.",
        "Engineering",
    ),
}


def quotes_for(top, masked=False):
    report = QuoteReport()
    slots = [top[i % len(top)] for i in range(3)]
    for n, theme in enumerate(slots):
        text = QUOTE_TEXT[theme] if n < len(top) else f"Another one about {theme} again today"
        report.quotes.append(
            Quote(theme, "a" * 63 + str(n), text, 1, "gemini", "week", masked=masked)
        )
    return report


def actions_for(top):
    slots = [top[i % len(top)] for i in range(3)]
    ideas = []
    for n, theme in enumerate(slots):
        title, why, owner = IDEAS[theme]
        if n >= len(top):
            title = f"Add a clear status page for {theme} problems in the help centre"
        ideas.append(ActionIdea(theme_id=theme, title=title, rationale=why, owner_hint=owner))
    return ActionReport(ideas=ideas, prompt_version="actions@1")


def normal_rows():
    rows = []
    for back in range(1, 5):
        rows += many(8, "withdrawals", weeks_back=back) + many(8, "support", weeks_back=back)
        rows += many(5, "kyc", weeks_back=back) + many(3, "app", weeks_back=back)
    rows += many(12, "withdrawals") + many(8, "support") + many(5, "kyc", sentiment="mixed")
    rows += many(5, "kyc") + many(2, "app") + many(3, None)
    return rows


def pulse_of(rows, settings, masked=False, history=12, data_until=None):
    ranking = ranking_of(rows, settings)
    quotes, actions = quotes_for(ranking.top, masked), actions_for(ranking.top)
    data = build(ranking, quotes, actions, TAXONOMY, history, settings, data_until)
    rendered = fit(data, settings)
    validate(rendered, ranking, settings)
    return rendered, ranking, quotes, actions


def snapshot(name, text):
    path = SNAPSHOTS / f"{name}.txt"
    if os.environ.get("UPDATE_SNAPSHOTS") == "1" or not path.exists():
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert text == path.read_text(encoding="utf-8")


# ---------------------------------------------------------------- snapshots


def test_normal_week(settings):
    rendered, *_ = pulse_of(normal_rows(), settings)
    snapshot("normal_week", rendered.text)
    assert rendered.words <= settings.pulse.target_words and rendered.trimming == []
    assert rendered.text.startswith(
        "Groww Review Pulse — Week of 14 Dec 2026 (2026-W51)\n"
        "Reviews this week: 35 (avg ★2.0, +46% vs last week)\n"
    )
    assert "1. Withdrawals and payments — 12 reviews (34%), rising +50%" in rendered.text
    assert "Notes:" not in rendered.text


def test_two_theme_week(settings):
    rows = (
        many(5, "kyc", weeks_back=1) + many(15, "kyc") + many(10, "support", sentiment="positive")
    )
    rendered, *_ = pulse_of(rows, settings)
    snapshot("two_theme_week", rendered.text)
    assert "Only 2 themes this week" in rendered.text
    assert "3. " not in rendered.text.split("What users said")[0]


def test_low_volume_week(settings):
    rows = many(6, "support", weeks_back=1) + many(5, "kyc", weeks_back=2)
    rows += many(4, "withdrawals", weeks_back=3) + many(3, "kyc") + many(2, "support")
    rendered, *_ = pulse_of(rows, settings, history=4, data_until=date(2026, 12, 18))
    snapshot("low_volume_week", rendered.text)
    assert "Low volume: 5 reviews; themes ranked over 4 weeks" in rendered.text
    assert "History: 4 weeks" in rendered.text and "Data up to 18 Dec 2026" in rendered.text


def test_spike_week(settings):
    rows = []
    for back in range(1, 5):
        for day in range(7):
            rows += many(2, "support", weeks_back=back, day=day)
    rows += many(35, "app", day=3) + many(5, "support", day=3) + many(4, "kyc", day=5)
    rendered, *_ = pulse_of(rows, settings, masked=True)
    snapshot("spike_week", rendered.text)
    assert "Spike on 17 Dec 2026" in rendered.text and "Quotes lightly masked" in rendered.text


def test_how_users_felt_line(settings):
    rows = normal_rows() + many(6, "kyc", text="Love it 👍", sentiment="positive")
    rendered, *_ = pulse_of(rows, settings)
    assert "How users felt: 👍6, 100% positive" in rendered.text


def test_week_labels_around_new_year():
    assert (
        title_line(Week.parse("2026-W53")) == "Groww Review Pulse — Week of 28 Dec 2026 (2026-W53)"
    )
    assert (
        title_line(Week.parse("2027-W01")) == "Groww Review Pulse — Week of 4 Jan 2027 (2027-W01)"
    )


# ---------------------------------------------------------------- escaping


def test_markup_in_quotes_stays_plain_text(settings):
    rendered, ranking, quotes, actions = pulse_of(normal_rows(), settings)
    nasty = "**bold** # heading <script>alert(1)</script> [link](x) `code` _i_"
    data = replace(rendered.data, quotes=(replace(rendered.data.quotes[0], text=nasty),))
    text = render_text(data)
    assert f"“{nasty}”" in text  # plain text: shown as typed, nothing interprets it
    markdown = fit(data, settings).markdown
    assert "<script>" not in markdown and "&lt;script&gt;" in markdown
    assert "\\*\\*bold\\*\\*" in markdown and "\\# heading" in markdown
    assert "\\[link\\](x)" in markdown and "\\`code\\`" in markdown


def test_escape_markdown():
    assert escape_markdown("a_b *c* <b> & |x|") == "a\\_b \\*c\\* &lt;b&gt; &amp; \\|x\\|"


def test_control_and_direction_characters_are_removed(settings):
    rendered, *_ = pulse_of(normal_rows(), settings)
    sneaky = "Fine app\u202e txet desrever\u200b\nnext line"
    data = replace(rendered.data, quotes=(replace(rendered.data.quotes[0], text=sneaky),))
    assert "“Fine app txet desrever next line”" in render_text(data)


def test_emoji_and_devanagari_survive(settings, tmp_path):
    rendered, ranking, quotes, actions = pulse_of(normal_rows(), settings)
    data = replace(
        rendered.data,
        quotes=(replace(rendered.data.quotes[0], text="पैसा अटका 😡 again and again"),),
    )
    result = fit(data, settings)
    paths = save(result, {"ok": "😡"}, tmp_path)
    assert "पैसा अटका 😡" in paths["text"].read_text(encoding="utf-8")
    assert "😡" in paths["json"].read_text(encoding="utf-8")


# ---------------------------------------------------------------- trimming


def long_data(settings, quote_words=25, rationale_words=30):
    rendered, *_ = pulse_of(normal_rows(), settings)
    data = rendered.data
    quote = " ".join(["stuck"] * quote_words)
    why = " ".join(["because"] * rationale_words)
    return replace(
        data,
        quotes=tuple(replace(q, text=quote) for q in data.quotes),
        actions=tuple(replace(a, rationale=why) for a in data.actions),
    )


def test_trimming_steps_run_in_order(settings):
    data = long_data(settings)
    assert word_count(render_text(data)) > settings.pulse.max_words
    calls = []

    def shorten(rationales, budget):
        calls.append(budget)
        return [" ".join(r.split()[:budget]) for r in rationales]

    result = fit(data, settings, shorten)
    assert calls and result.trimming == ["rationales_shortened"]
    assert result.words <= settings.pulse.max_words
    assert all(a.rationale for a in result.data.actions)  # shortened, not dropped


def test_content_is_only_removed_over_the_hard_limit(settings):
    data = long_data(settings, quote_words=25, rationale_words=20)
    words = word_count(render_text(data))
    assert settings.pulse.target_words < words <= settings.pulse.max_words
    result = fit(data, settings, shorten=lambda r, b: None)
    assert result.trimming == [] and result.words == words


def test_without_gemini_rationales_are_dropped_then_trends_then_quotes(settings):
    data = long_data(settings, quote_words=40, rationale_words=30)
    data = replace(data, notes=tuple(f"Note number {i} here" for i in range(8)))
    result = fit(data, settings, shorten=lambda r, b: None)
    assert result.trimming == ["rationales_dropped", "trends_dropped", "quotes_shortened"]
    assert result.words <= settings.pulse.max_words
    assert all(q.text.endswith("…") and word_count(q.text) == 15 for q in result.data.quotes)
    assert all(a.rationale == "" for a in result.data.actions)
    assert "rising" not in result.text


def test_an_impossible_pulse_fails(settings):
    data = long_data(settings)
    data = replace(data, notes=tuple(" ".join(["note"] * 40) for _ in range(3)))
    with pytest.raises(RenderError, match="after every trimming step"):
        fit(data, settings, shorten=lambda r, b: None)


# ---------------------------------------------------------------- checks


def test_validate_rejects_bad_counts(settings):
    rendered, ranking, *_ = pulse_of(normal_rows(), settings)
    two_actions = replace(rendered, data=replace(rendered.data, actions=rendered.data.actions[:2]))
    with pytest.raises(RenderError, match="exactly 3"):
        validate(two_actions, ranking, settings)
    no_themes = replace(rendered, data=replace(rendered.data, themes=()))
    with pytest.raises(RenderError, match="themes"):
        validate(no_themes, ranking, settings)


def test_validate_rejects_shares_over_100(settings):
    rendered, ranking, *_ = pulse_of(normal_rows(), settings)
    ranking.themes[0].share += 0.5
    with pytest.raises(RenderError, match="over 100%"):
        validate(rendered, ranking, settings)


def test_validate_runs_a_pii_scan(settings):
    rendered, ranking, *_ = pulse_of(normal_rows(), settings)
    leaked = replace(rendered, text=rendered.text + "Call 9876543210\n")
    with pytest.raises(RenderError, match="PII scan"):
        validate(leaked, ranking, settings)


# ---------------------------------------------------------------- outputs


def test_json_matches_the_front_end(settings, tmp_path):
    rendered, ranking, quotes, actions = pulse_of(normal_rows(), settings)
    data = pulse_json(rendered, ranking, quotes, actions, TAXONOMY, max_words=250)
    front_end = (Path(__file__).parents[1] / "src/lib/types.ts").read_text()
    block = re.search(r"export interface Pulse \{(.*?)\n\}", front_end, re.S).group(1)
    fields = re.findall(r"^\s+(\w+):", block, re.M)
    assert set(fields) <= set(data)
    assert data["week_start"] == "2026-12-14" and data["week_end"] == "2026-12-20"
    assert data["top_theme_ids"] == ranking.top and len(data["quotes"]) == 3
    assert {t["trend"] for t in data["themes"]} <= {"up", "down", "flat", None}
    assert data["audit"]["taxonomy_version"] == 2
    paths = save(rendered, data, tmp_path)
    assert sorted(p.name for p in paths.values()) == [
        "pulse-2026-W51.json",
        "pulse-2026-W51.md",
        "pulse-2026-W51.txt",
    ]


def test_csv_cells_cannot_be_formulas():
    assert [csv_safe(v) for v in ["=1+1", "+cmd", "-2", "@x", "ok", 5]] == [
        "'=1+1",
        "'+cmd",
        "'-2",
        "'@x",
        "ok",
        5,
    ]
    out = io.StringIO()
    write_csv([['=HYPERLINK("x")', "fine"]], out)
    assert out.getvalue().startswith("\"'=HYPERLINK")


# ---------------------------------------------------------------- the dry run, end to end


REVIEW_RE = re.compile(r'<review id="([^"]+)">\n(.*?)\n</review>', re.S)
TOPICS = {
    "withdrawals": "My withdrawal has been stuck for five days and nobody tells me when",
    "support": "Support closed my ticket without an answer and the bot repeats itself",
    "kyc": "KYC verification is pending for two weeks after uploading documents again",
}


class AllSteps:
    """A fake Gemini for every step of a dry run."""

    def generate_content(self, *, model, contents, config):
        system = config.system_instruction
        reviews = REVIEW_RE.findall(contents)
        if "find the themes" in system:
            themes = [
                {"id": t, "name": TAXONOMY.themes[i].name, "description": "About it."}
                for i, t in enumerate(TOPICS)
            ]
            return _reply({"themes": themes, "changed": True})
        if "give each review exactly one theme" in system:
            items = [
                {
                    "review_id": rid,
                    "theme_id": next((t for t, p in TOPICS.items() if p in text), "unassigned"),
                    "sentiment": "negative",
                }
                for rid, text in reviews
            ]
            return _reply({"items": items})
        if "choose one quote" in system:
            rid, text = reviews[0]
            return _reply({"review_id": rid, "snippet": " ".join(text.split()[:9])})
        if "personal data about anyone" in system:
            return _reply({"contains_personal_data": False})
        ideas = [
            {
                "theme_id": t,
                "title": IDEAS[t][0],
                "rationale": IDEAS[t][1],
                "owner_hint": IDEAS[t][2],
            }
            for t in TOPICS
        ]
        return _reply({"items": ideas})

    def count_tokens(self, *, model, contents):
        return types.CountTokensResponse(total_tokens=10)


def _reply(payload):
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text=json.dumps(payload))]),
                finish_reason=types.FinishReason("STOP"),
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(total_token_count=50),
    )


def test_dry_run_end_to_end(tmp_path, monkeypatch, capsys):
    import pulse.__main__ as cli
    from pulse.credentials import GeminiCredentials
    from pulse.store import ReviewStore

    url = f"sqlite:///{tmp_path / 'store.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(
        cli, "load_gemini_credentials", lambda backend: GeminiCredentials("developer", "test")
    )
    monkeypatch.setattr(cli, "make_models_api", lambda credentials, timeout: AllSteps())
    reviews = []
    for i in range(36):
        topic = list(TOPICS)[i % 3]
        reviews.append(make(topic, text=f"{TOPICS[topic]}.", rating=1 + i % 3)[0])
    with ReviewStore.open(url) as store:
        store.upsert(reviews)

    assert cli.main(["run", "--week", "2026-W51", "--dry-run", "--out", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Groww Review Pulse — Week of 14 Dec 2026 (2026-W51)")
    assert "What users said" in out and "Next steps" in out
    saved = json.loads((tmp_path / "out" / "pulse-2026-W51.json").read_text(encoding="utf-8"))
    assert saved["word_count"] <= 250 and len(saved["quotes"]) == 3
    assert saved["audit"]["theming"]["newly_assigned"] == 36

    assert cli.main(["run", "--week", "2026-W51"]) == 2  # delivery isn't built yet
