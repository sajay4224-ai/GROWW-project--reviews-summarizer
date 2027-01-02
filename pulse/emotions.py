"""The emojis reviewers used: a quick read of how users felt.

For the pulse's "How users felt" strip: the emojis used in a set of reviews,
counted once per review (so "😡😡😡" counts as one review using 😡), with skin
tones merged (👍🏽 counts as 👍), and the share of those reviews whose emojis are
positive, negative or neutral.

Emojis are not personal data, and no review text leaves this module: only the
emojis and counts.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

_MODIFIERS = "\ufe0f\U0001f3fb-\U0001f3ff"  # variation selector 16, skin tones
_PICTO = (
    "\U0001f000-\U0001faff"  # symbols, pictographs, emoticons, transport, supplemental
    "\u2600-\u27bf"  # miscellaneous symbols and dingbats
    "\u2300-\u23ff"  # ⌚ ⏰ ⏳
    "\u2b50\u2b55\u2b1b\u2b1c\u2934\u2935\u3030\u303d\u3297\u3299"
)
EMOJI_RE = re.compile(
    "[\U0001f1e6-\U0001f1ff]{2}"  # flags
    f"|[0-9#*]\ufe0f?\u20e3"  # keycaps
    f"|[{_PICTO}][{_MODIFIERS}]*(?:\u200d[{_PICTO}][{_MODIFIERS}]*)*"  # with ZWJ sequences
)
_STRIP = re.compile(f"[{_MODIFIERS}]")
# Shapes that are emoji-range characters but aren't emotions.
_IGNORE = frozenset("\u2122\u00a9\u00ae")

POSITIVE = frozenset(
    "😀😃😄😁😆😊🙂😉😍🥰😘😗😙😚😋😎🤩🥳😇🤗👍👌👏🙌🙏💪🤝✌✨⭐🌟🔥💯🎉🎊🏆🥇💖💗💓💞💕❤🧡💛💚💙💜🤍💝😻🚀✅👑💐🌹"
)
NEGATIVE = frozenset(
    "😞😔😟😕🙁☹😣😖😫😩🥺😢😭😤😠😡🤬😒🙄😑😐😶😬😨😰😱😥😓🤢🤮🤡💩👎💔❌🚫⚠🖕😵🤯😪🥱😫🤦😾"
)


@dataclass(frozen=True)
class EmojiCount:
    emoji: str
    reviews: int  # reviews that used it at least once

    @property
    def tone(self) -> str:
        return tone_of(self.emoji)


def tone_of(emoji: str) -> str:
    base = _STRIP.sub("", emoji).split("\u200d")[0]
    if base in POSITIVE:
        return "positive"
    if base in NEGATIVE:
        return "negative"
    return "neutral"


def emojis_in(text: str) -> list[str]:
    """Each emoji in ``text``, in order, with skin tones and variation selectors removed."""
    found = []
    for match in EMOJI_RE.finditer(text or ""):
        emoji = _STRIP.sub("", match.group())
        if emoji and emoji not in _IGNORE:
            found.append(emoji)
    return found


@dataclass(frozen=True)
class EmojiSummary:
    reviews: int  # reviews looked at
    reviews_with_emoji: int
    top: list[EmojiCount]
    tone: dict[str, float]  # share of reviews with emojis: positive, negative, mixed, neutral

    def to_dict(self) -> dict[str, Any]:
        return {
            "reviews": self.reviews,
            "reviews_with_emoji": self.reviews_with_emoji,
            "top": [{"emoji": c.emoji, "reviews": c.reviews, "tone": c.tone} for c in self.top],
            "tone": self.tone,
        }


def summarize_emojis(texts: Iterable[str], top: int = 8) -> EmojiSummary:
    per_emoji: Counter[str] = Counter()
    tones: Counter[str] = Counter()
    total = with_emoji = 0
    for text in texts:
        total += 1
        used = set(emojis_in(text))
        if not used:
            continue
        with_emoji += 1
        per_emoji.update(used)
        kinds = {tone_of(e) for e in used} - {"neutral"}
        tones["mixed" if len(kinds) > 1 else (kinds.pop() if kinds else "neutral")] += 1
    share = {
        kind: round(tones[kind] / with_emoji, 3) if with_emoji else 0.0
        for kind in ("positive", "negative", "mixed", "neutral")
    }
    ranked = sorted(per_emoji.items(), key=lambda item: (-item[1], item[0]))[:top]
    return EmojiSummary(
        reviews=total,
        reviews_with_emoji=with_emoji,
        top=[EmojiCount(emoji, n) for emoji, n in ranked],
        tone=share,
    )
