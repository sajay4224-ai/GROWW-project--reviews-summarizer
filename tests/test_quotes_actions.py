"""Quotes and action ideas (plan Phase 7), with a fake Gemini."""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections.abc import Callable
from datetime import timedelta
from itertools import count
from typing import Any

import pytest
from google.genai import types

from pulse.actions import ActionError, is_generic, suggest_actions
from pulse.config import Taxonomy, Theme, load_settings
from pulse.llm import LlmClient
from pulse.models import Review
from pulse.quotes import (
    QuoteSelector,
    cut,
    mask_profanity,
    normalize,
    review_flags,
    select_quotes,
)
from pulse.rank import rank
from pulse.store import Window
from pulse.weeks import Week

WEEK = Week.parse("2026-W51")
TAXONOMY = Taxonomy(
    version=1,
    pinned=False,
    themes=[
        Theme(id="withdrawals", name="Withdrawals", description="Money out."),
        Theme(id="support", name="Support", description="Getting help."),
        Theme(id="kyc", name="KYC", description="Opening an account."),
        Theme(id="app", name="App speed", description="Crashes and lag."),
    ],
)
REVIEW_RE = re.compile(r'<review id="([^"]+)">\n(.*?)\n</review>', re.S)
_ids = count()


@pytest.fixture
def settings():
    return load_settings()


def make(theme, text, weeks_back=0, rating=1, redactions=0):
    n = next(_ids)
    when = WEEK.previous(weeks_back).start + timedelta(days=n % 7, hours=9, minutes=n % 60)
    review = Review(
        review_id=hashlib.sha256(f"q{n}".encode()).hexdigest(),
        rating=rating,
        text=text,
        review_date=when,
        last_updated=when,
        language="en",
        themable=True,
        redaction_count=redactions,
    )
    return review, {"theme_id": theme, "sentiment": "negative"}


def reply(payload: Any, finish: str = "STOP") -> Any:
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text=json.dumps(payload))]),
                finish_reason=types.FinishReason(finish),
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(total_token_count=50),
    )


def verbatim_first(reviews):
    """A good answer: the first review, its first 8 words."""
    rid, text = reviews[0]
    return reply({"review_id": rid, "snippet": " ".join(text.split()[:8])})


class FakeGemini:
    def __init__(
        self,
        quote: Callable[[list[tuple[str, str]]], Any] = verbatim_first,
        pii: Callable[[str], bool] = lambda text: False,
        actions: Callable[[str], Any] | None = None,
    ):
        self.quote, self.pii, self.actions = quote, pii, actions
        self.calls: list[tuple[str, str]] = []

    def generate_content(self, *, model, contents, config):
        system = config.system_instruction
        kind = (
            "quote"
            if "choose one quote" in system
            else "pii"
            if "personal data about anyone" in system
            else "actions"
        )
        self.calls.append((kind, contents))
        reviews = REVIEW_RE.findall(contents)
        if kind == "quote":
            return self.quote(reviews)
        if kind == "pii":
            return reply({"contains_personal_data": self.pii(reviews[0][1])})
        return self.actions(contents)

    def count_tokens(self, *, model, contents):
        return types.CountTokensResponse(total_tokens=10)

    def count(self, kind):
        return sum(1 for k, _ in self.calls if k == kind)


def setup(rows, settings):
    reviews = sorted((r for r, _ in rows), key=lambda r: r.review_date)
    window = Window(
        week=WEEK,
        weeks=WEEK.back(12),
        reviews=reviews,
        for_theming=reviews,
        near_duplicates_removed=0,
        weeks_of_history=12,
    )
    assignments = {r.review_id: a for r, a in rows}
    return window, rank(window, assignments, TAXONOMY, settings), assignments


def quotes_for(rows, settings, fake):
    window, ranking, assignments = setup(rows, settings)
    llm = LlmClient(settings.llm, fake, sleep=lambda _: None)
    return select_quotes(llm, window, ranking, assignments, TAXONOMY, settings), ranking


W = "My withdrawal has been stuck for five days and nobody tells me when it will arrive."
S = "Support closed my ticket without an answer and the chat bot keeps repeating itself."
K = "KYC verification has been pending for two weeks even after uploading documents again."


def three_themes(extra=None):
    # 2 stars, so a 1-star review a test adds comes first among the candidates.
    rows = [make("withdrawals", f"{W} Case {i}.", rating=2) for i in range(12)]
    rows += [make("support", f"{S} Case {i}.", rating=2) for i in range(8)]
    rows += [make("kyc", f"{K} Case {i}.", rating=2) for i in range(5)]
    return rows + (extra or [])


# ---------------------------------------------------------------- helpers


def test_normalize_only_whitespace_and_quote_marks():
    assert normalize("It\u2019s  \u201cstuck\u201d\n now") == 'It\'s "stuck" now'
    assert normalize("Recieve") != normalize("Receive")


def test_cut_at_a_clause_boundary():
    text = (
        "The app logs me out every single morning, and I have to enter the OTP again "
        "which takes ages because the SMS arrives late most days"
    )
    result = cut(text, 25)
    assert result == "The app logs me out every single morning…"
    assert result.removesuffix("…") in text


def test_cut_gives_up_without_a_boundary():
    assert cut(" ".join(["word"] * 40), 25) is None


def test_profanity_is_masked():
    assert mask_profanity("This is bullshit, total crap") == ("This is b***, total c***", True)
    assert mask_profanity("Good app") == ("Good app", False)


def test_review_flags():
    assert review_flags("I will complain to SEBI, this is a scam, Zerodha is better") == [
        "regulator",
        "fraud_claim",
        "competitor",
    ]
    assert review_flags("Withdrawal is slow") == []


# ---------------------------------------------------------------- quotes


def test_three_verbatim_quotes_one_per_top_theme(settings):
    fake = FakeGemini()
    report, ranking = quotes_for(three_themes(), settings, fake)
    assert [q.theme_id for q in report.quotes] == ranking.top == ["withdrawals", "support", "kyc"]
    assert report.quotes[0].text == "My withdrawal has been stuck for five days"
    assert all(q.source == "gemini" and q.period == "week" for q in report.quotes)
    assert report.flags == [] and report.missing == []
    assert fake.count("pii") == 3


def test_curly_quotes_and_spacing_still_match(settings):
    rows = three_themes(
        [make("withdrawals", 'It\'s  stuck "again" since Monday, no update at all.')]
    )

    def answer(reviews):
        rid = next((r for r, t in reviews if "again" in t), None)
        if rid is None:
            return verbatim_first(reviews)
        return reply(
            {
                "review_id": rid,
                "snippet": "\u201cIt\u2019s stuck \u201cagain\u201d since Monday\u201d",
            }
        )

    report, _ = quotes_for(rows, settings, FakeGemini(quote=answer))
    assert report.quotes[0].text == 'It\'s stuck "again" since Monday'


@pytest.mark.parametrize(
    ("snippet", "reason"),
    [
        ("My withdrawal is stuck for 5 days and no one tells me", "not_verbatim"),  # paraphrase
        ("My withdrawl has been stuck for five days", "not_verbatim"),  # spelling changed
        ("stuck", "too_short"),
    ],
)
def test_bad_snippets_fall_back_to_a_first_sentence(settings, snippet, reason):
    def answer(reviews):
        return reply({"review_id": reviews[0][0], "snippet": snippet})

    fake = FakeGemini(quote=answer)
    report, _ = quotes_for(three_themes(), settings, fake)
    assert report.rejected[reason] >= 2  # the answer and its retry
    first = report.quotes[0]
    assert first.source == "first_sentence"
    assert first.text == W  # 17 words: the whole first sentence
    assert fake.count("quote") == 6  # two tries per theme


def test_retry_fixes_a_wrong_id(settings):
    answers = iter([reply({"review_id": "c99", "snippet": W})])

    def answer(reviews):
        return next(answers, None) or verbatim_first(reviews)

    report, _ = quotes_for(three_themes(), settings, FakeGemini(quote=answer))
    assert report.rejected == {"wrong_id": 1} and report.quotes[0].source == "gemini"


def test_a_name_the_rules_catch_is_rejected(settings):
    rows = [make("withdrawals", "Rahul from support promised a callback and never called back.")]
    rows += three_themes()
    report, _ = quotes_for(rows, settings, FakeGemini())
    assert report.rejected.get("pii_rules", 0) >= 1
    assert all("Rahul" not in q.text for q in report.quotes)


def test_a_name_only_gemini_spots_is_rejected(settings):
    rows = [make("withdrawals", "Spoke to zubeida twice and she ended the chat without any help.")]
    rows += three_themes()
    fake = FakeGemini(pii=lambda text: "zubeida" in text)
    report, _ = quotes_for(rows, settings, fake)
    assert report.rejected["pii_llm"] >= 1
    assert all("zubeida" not in q.text for q in report.quotes)


def test_a_review_is_quoted_once(settings):
    rows = [make("kyc", f"{K} Case {i}.") for i in range(25)]  # one theme only
    report, _ = quotes_for(rows, settings, FakeGemini())
    assert len(report.quotes) == 3 and len({q.review_id for q in report.quotes}) == 3
    assert {q.theme_id for q in report.quotes} == {"kyc"}


def test_an_over_long_snippet_is_cut(settings):
    long = (
        "I tried to withdraw my money on Monday, the app showed success but the amount "
        "never reached my bank account and support keeps saying wait for three more days."
    )
    rows = three_themes([make("withdrawals", long)])

    def answer(reviews):
        rid = next((r for r, t in reviews if t == long), reviews[0][0])
        return reply({"review_id": rid, "snippet": long})

    report, _ = quotes_for(rows, settings, FakeGemini(quote=answer))
    quote = next(q for q in report.quotes if q.theme_id == "withdrawals")
    assert quote.text.endswith("…") and len(quote.text.split()) <= 25
    assert quote.text.removesuffix("…") in long


def test_too_many_redactions_are_rejected(settings):
    rows = [make("kyc", f"Call [redacted] or mail [redacted], {K}", redactions=2)]
    rows += [make("withdrawals", f"{W} {i}") for i in range(12)]

    def answer(reviews):
        return reply({"review_id": reviews[0][0], "snippet": reviews[0][1]})

    report, _ = quotes_for(rows, settings, FakeGemini(quote=answer))
    assert report.rejected.get("redacted", 0) >= 1
    assert all(q.text.count("[redacted]") <= 1 for q in report.quotes)


def test_a_theme_with_nothing_usable_borrows_from_the_last_four_weeks(settings):
    rows = three_themes()
    rows += [
        make("kyc", f"Older KYC complaint number {i}, still unresolved today.", weeks_back=2)
        for i in range(3)
    ]
    fake = FakeGemini(pii=lambda text: "KYC verification" in text)  # this week's kyc reviews fail
    report, _ = quotes_for(rows, settings, fake)
    kyc = next(q for q in report.quotes if q.theme_id == "kyc")
    assert kyc.period == "4_weeks" and "Older KYC" in kyc.text


def test_then_another_top_theme_then_fewer_quotes(settings):
    fake = FakeGemini(pii=lambda text: "KYC" in text or "Support" in text)
    report, _ = quotes_for(three_themes(), settings, fake)
    assert [q.theme_id for q in report.quotes] == ["withdrawals", "withdrawals", "withdrawals"]

    fake = FakeGemini(pii=lambda text: True)
    report, _ = quotes_for(three_themes(), settings, fake)
    assert report.quotes == [] and len(report.missing) == 3
    assert "only_0_quotes" in report.flags


def test_profane_candidates_come_last_and_are_masked(settings):
    rows = [make("withdrawals", "This shit app holds my money for days every single time.")]
    rows += [make("support", f"{S} {i}") for i in range(10)]

    def answer(reviews):
        return reply({"review_id": reviews[-1][0], "snippet": reviews[-1][1]})

    report, _ = quotes_for(rows, settings, FakeGemini(quote=answer))
    quote = next(q for q in report.quotes if q.theme_id == "withdrawals")
    assert quote.masked and "s***" in quote.text and "lightly_masked" in report.flags


def test_a_sebi_mention_is_flagged_not_dropped(settings):
    rows = three_themes(
        [make("withdrawals", "I will report this to SEBI, my money is stuck for days.", rating=1)]
    )

    def answer(reviews):
        rid = next((r for r, t in reviews if "SEBI" in t), reviews[0][0])
        text = dict(reviews)[rid]
        return reply({"review_id": rid, "snippet": text})

    report, _ = quotes_for(rows, settings, FakeGemini(quote=answer))
    assert "quote_review:regulator" in report.flags


def test_quote_report_for_logs_has_no_text(settings):
    report, _ = quotes_for(three_themes(), settings, FakeGemini())
    assert "withdrawal has been stuck" not in json.dumps(report.to_dict())
    assert "withdrawal has been stuck" in json.dumps(report.to_dict(with_text=True))


def test_property_accepted_quotes_are_substrings(settings):
    """1,000 random snippets, some verbatim, some not: every accepted one is in its source."""
    rng = random.Random(7)  # noqa: S311
    vocab = [
        "app",
        "money",
        "stuck",
        "withdrawal",
        "support",
        "kyc",
        "days",
        "order",
        "failed",
        "again",
        "please",
        "fix",
        "slow",
    ]
    marks = [",", ".", "!", "", "", ""]
    window, ranking, assignments = setup(three_themes(), settings)
    selector = QuoteSelector(
        LlmClient(settings.llm, FakeGemini()), window, ranking, assignments, TAXONOMY, settings
    )
    selector._llm_finds_pii = lambda text: False
    accepted = 0
    for n in range(1000):
        words = [rng.choice(vocab) + rng.choice(marks) for _ in range(rng.randint(6, 45))]
        text = " ".join(words)
        review = make("kyc", text)[0]
        start = rng.randint(0, len(words) - 1)
        snippet_words = words[start : start + rng.randint(1, 35)]
        snippet = "  ".join(snippet_words) if rng.random() < 0.3 else " ".join(snippet_words)
        if rng.random() < 0.3:  # a paraphrase-like change
            i = rng.randrange(len(snippet_words))
            snippet_words[i] = snippet_words[i].upper()
            snippet = " ".join(snippet_words)
        result = selector.verify(review, snippet)
        if result is not None:
            accepted += 1
            assert result.removesuffix("…") in normalize(text), n
            assert len(result.split()) <= settings.quotes.max_words
    assert accepted > 200  # the test exercises the accepting path too


# ---------------------------------------------------------------- actions

GOOD_IDEAS = [
    {
        "theme_id": "withdrawals",
        "title": "Show the expected settlement time and status on every pending withdrawal",
        "rationale": "Withdrawals lead this week and most are negative.",
        "owner_hint": "Product",
    },
    {
        "theme_id": "support",
        "title": "Keep support tickets open until the customer confirms the problem is solved",
        "rationale": "Many say tickets close without an answer.",
        "owner_hint": "Support",
    },
    {
        "theme_id": "kyc",
        "title": "Tell applicants which KYC document failed and how to upload it again",
        "rationale": "KYC reviews mention repeated uploads.",
        "owner_hint": "Engineering",
    },
]


def actions_for(rows, settings, *answers):
    window, ranking, assignments = setup(rows, settings)
    queue = list(answers)
    fake = FakeGemini(actions=lambda contents: queue.pop(0))
    llm = LlmClient(settings.llm, fake, sleep=lambda _: None)
    return suggest_actions(llm, window, ranking, assignments, TAXONOMY, settings), fake


def test_three_good_ideas(settings):
    shuffled = [GOOD_IDEAS[2], GOOD_IDEAS[0], GOOD_IDEAS[1]]
    report, fake = actions_for(three_themes(), settings, reply({"items": shuffled}))
    assert [i.theme_id for i in report.ideas] == ["withdrawals", "support", "kyc"]
    assert report.flags == [] and report.calls == 1 and report.prompt_version == "actions@1"
    prompt = fake.calls[0][1]
    assert (
        "<top_themes" in prompt and "rank: 1" in prompt and '<theme_reviews theme="kyc">' in prompt
    )


@pytest.mark.parametrize(
    "bad",
    [
        GOOD_IDEAS[:2],  # 2 ideas (EC-AC-01)
        GOOD_IDEAS + [GOOD_IDEAS[0]],  # 4 ideas
        [GOOD_IDEAS[0], GOOD_IDEAS[1], {**GOOD_IDEAS[2], "theme_id": "app"}],  # not top (EC-AC-03)
        [GOOD_IDEAS[0], GOOD_IDEAS[1], {**GOOD_IDEAS[2], "title": "Improve the app"}],  # generic
        [GOOD_IDEAS[0], GOOD_IDEAS[1], {**GOOD_IDEAS[2], "theme_id": "support"}],  # kyc has none
        [
            GOOD_IDEAS[0],
            {**GOOD_IDEAS[1], "theme_id": "support", "title": GOOD_IDEAS[0]["title"] + " today"},
            GOOD_IDEAS[2],
        ],  # near-duplicate (EC-AC-05)
    ],
)
def test_bad_ideas_are_resent_once(settings, bad):
    report, fake = actions_for(
        three_themes(), settings, reply({"items": bad}), reply({"items": GOOD_IDEAS})
    )
    assert fake.count("actions") == 2 and report.calls == 2


def test_bad_ideas_twice_fail_the_run(settings):
    bad = reply({"items": GOOD_IDEAS[:2]})
    with pytest.raises(ActionError):
        actions_for(three_themes(), settings, bad, bad)


def test_promises_and_regulators_are_flagged(settings):
    risky = [
        {**GOOD_IDEAS[0], "title": "Guarantee refunds within 24 hours for every failed withdrawal"},
        GOOD_IDEAS[1],
        {**GOOD_IDEAS[2], "rationale": "SEBI rules on KYC apply here."},
    ]
    report, _ = actions_for(three_themes(), settings, reply({"items": risky}))
    assert "action_review:1:guarantee" in report.flags
    assert "action_review:1:refunds within" in report.flags
    assert "action_review:3:sebi" in report.flags


def test_fewer_top_themes_still_get_three_ideas(settings):
    rows = [make("kyc", f"{K} {i}") for i in range(25)]
    ideas = [
        GOOD_IDEAS[2],
        {**GOOD_IDEAS[2], "title": "Add a progress tracker that shows each KYC verification step"},
        {
            **GOOD_IDEAS[2],
            "title": "Send an email when a KYC document is rejected, naming the reason",
        },
    ]
    report, _ = actions_for(rows, settings, reply({"items": ideas}))
    assert [i.theme_id for i in report.ideas] == ["kyc", "kyc", "kyc"]


def test_spike_days_reach_the_prompt(settings):
    rows = three_themes()
    for back in range(1, 5):
        rows += [make("support", f"{S} old {back}-{i}", weeks_back=back) for i in range(7)]
    rows += [make("withdrawals", f"{W} spike {i}.") for i in range(40)]
    # Put the spike reviews on one day.
    fixed = []
    day = WEEK.start + timedelta(days=2, hours=11)
    for review, a in rows:
        if "spike" in review.text:
            review = review.model_copy(update={"review_date": day, "last_updated": day})
        fixed.append((review, a))
    _, fake = actions_for(fixed, settings, reply({"items": GOOD_IDEAS}))
    assert "spike days: 2026-12-16" in fake.calls[0][1]


def test_is_generic():
    assert is_generic("Improve the app")
    assert is_generic("Improve the app and fix bugs for users")
    assert not is_generic("Show the expected settlement time on every pending withdrawal")


def test_cli_insights_needs_themes_first(tmp_path, monkeypatch, capsys):
    from pulse.__main__ import main
    from pulse.store import ReviewStore

    url = f"sqlite:///{tmp_path / 'cli.sqlite'}"
    monkeypatch.setenv("DATABASE_URL", url)
    with ReviewStore.open(url) as store:
        store.upsert([r for r, _ in three_themes()])
    assert main(["insights"]) == 1
    assert "run `python -m pulse themes` first" in capsys.readouterr().err
