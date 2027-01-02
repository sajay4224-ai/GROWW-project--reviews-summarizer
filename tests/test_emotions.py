"""Emoji counts for the "How users felt" strip."""

from __future__ import annotations

from pulse.emotions import emojis_in, summarize_emojis, tone_of


def test_finds_emojis_and_merges_skin_tones() -> None:
    assert emojis_in("great 👍🏽 app 👍 ❤️ 🇮🇳") == ["👍", "👍", "❤", "🇮🇳"]
    assert emojis_in("👨‍👩‍👧 family") == ["👨‍👩‍👧"]
    assert emojis_in("no emoji here, just text 123 ™ ©") == []


def test_counts_each_emoji_once_per_review() -> None:
    summary = summarize_emojis(["😡😡😡 worst", "😡 again", "nice 👍", "plain text"])
    assert summary.reviews == 4
    assert summary.reviews_with_emoji == 3
    assert [(c.emoji, c.reviews) for c in summary.top] == [("😡", 2), ("👍", 1)]


def test_tone_shares() -> None:
    summary = summarize_emojis(["😡", "👍", "👍 but 😭", "🤔"])
    assert summary.tone == {"positive": 0.25, "negative": 0.25, "mixed": 0.25, "neutral": 0.25}
    assert tone_of("👍🏿") == "positive" and tone_of("🤔") == "neutral"


def test_top_is_limited_and_ordered() -> None:
    texts = ["😀"] * 3 + ["😡"] * 5 + ["🔥"] * 1
    summary = summarize_emojis(texts, top=2)
    assert [c.emoji for c in summary.top] == ["😡", "😀"]
    assert summary.to_dict()["top"][0] == {"emoji": "😡", "reviews": 5, "tone": "negative"}


def test_no_reviews() -> None:
    summary = summarize_emojis([])
    assert summary.reviews_with_emoji == 0 and summary.top == []
