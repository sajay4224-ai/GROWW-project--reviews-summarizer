"""Light language detection and the ``themable`` rule (architecture §3.3).

Reviews are English, Hinglish (Hindi written in Latin script), Hindi in
Devanagari, or occasionally other Indian scripts. Telling them apart by script
plus a short list of common Hinglish words is enough to decide what can be
themed, without another dependency. Phase 3 may refine this.
"""

from __future__ import annotations

import re
import unicodedata

_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)

# Common Hindi words written in Latin script. Two or more of them (or one in a
# very short review) mark a review as Hinglish rather than English.
_HINGLISH_WORDS = frozenset(
    """
    hai hain nahi nhi nahin bahut bhut bohot accha acha achha bekar bakwas paisa paise
    kya kyu kyun kyon mera meri mere mujhe hum humko aap apka apna yeh ye woh wo kar
    karo karna kiya kiye raha rahi rahe tha thi the bhi aur lekin sirf abhi kab kaise
    kuch koi gaya gayi diya liya mila nikal nikalna bilkul bekaar ghatiya jaldi dikkat
    """.split()  # noqa: SIM905
)

_SCRIPTS = (
    ("DEVANAGARI", "hi"),
    ("BENGALI", "bn"),
    ("GURMUKHI", "pa"),
    ("GUJARATI", "gu"),
    ("ORIYA", "or"),
    ("TAMIL", "ta"),
    ("TELUGU", "te"),
    ("KANNADA", "kn"),
    ("MALAYALAM", "ml"),
    ("ARABIC", "ur"),
)


def words(text: str) -> list[str]:
    """Words made of letters; emoji, digits and punctuation don't count."""
    return _WORD_RE.findall(text)


def _script_of(char: str) -> str | None:
    try:
        name = unicodedata.name(char)
    except ValueError:
        return None
    for script, code in _SCRIPTS:
        if name.startswith(script):
            return code
    if name.startswith("LATIN"):
        return "latin"
    return None


def detect_language(text: str) -> str:
    """``en``, ``hinglish``, an Indian-language code such as ``hi``, or ``und``."""
    if text.isascii():
        counts = {"latin": 1} if any(c.isalpha() for c in text) else {}
    else:
        counts = _script_counts(text)
    if not counts:
        return "und"  # empty, emoji-only or digits only
    script = max(counts, key=lambda s: counts[s])
    if script != "latin":
        return script
    tokens = [w.lower() for w in words(text)]
    hinglish = sum(1 for w in tokens if w in _HINGLISH_WORDS)
    if hinglish >= 2 or (hinglish == 1 and len(tokens) <= 4):
        return "hinglish"
    return "en"


def _script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for char in text:
        if char.isalpha() and (script := _script_of(char)):
            counts[script] = counts.get(script, 0) + 1
    return counts


def is_themable(text: str, language: str, min_words: int, languages: list[str]) -> bool:
    """English or Hinglish (by default) with at least ``min_words`` words (EC-DATA-06/07)."""
    return language in languages and len(words(text)) >= min_words
