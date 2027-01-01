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

# Common Hindi words written in Latin script. Three or more of them, or one in
# five words, mark a review as romanized Hindi or Bengali rather than English.
_HINGLISH_WORDS = frozenset(
    """
    hai hain nahi nhi nahin bahut bhut bohot accha acha achha bekar bakwas paisa paise
    kya kyu kyun kyon mera meri mere mujhe hum humko apka apna yeh ye woh wo kar
    karo karna kiya kiye raha rahi rahe tha thi bhi aur lekin sirf abhi kab kaise
    kuch koi gaya gayi diya liya mila nikal nikalna bilkul bekaar ghatiya jaldi dikkat
    ho rha rhi rhe kabhi hota hoti hote jata jati jate jaye jayega karte karta karti kare
    kariye kijiye kijie dijiye dena dedo lena chahiye sakta sakte sakti wala wali wale
    logo yaar bhai bhaiya isme usme iska uska inka unka tum tumhara apni apne hamara
    hamare hamari sabse aaj kal fir phir bas matlab samajh pata tak dono ekdum kaafi
    thoda jyada zyada bohut bahot lagta lagi laga hua hue hui kaam kam baat sahi galat
    chal chala khul khulta rupaye ka ki ko se ke kro krne krna krte kr jada hona achcha
    achchha acchha leta leti kitna kitne jankari sab kharidne bechne aapka aapko aapki
    karwate dekhne liye liya kaha kahi sirf kyunki isliye nahi
    """.split()  # noqa: SIM905
)

# Common Bengali words written in Latin script ("app kaj korche na").
_BANGLISH_WORDS = frozenset(
    """
    ami amar amake tumi tomar apni apnar ora oder ota kichu kichui kono keno kemon
    korche korchi korar korle korbo koreche korte kore hocche hoyeche hoy hobe hoini
    dekhacche dekhache dekhi bolche bole boli khub onek bhalo valo kharap baje sob shob
    poreo por porjonto theke jonno diye dicche deoya chilo nei na ar abar aro ekhon
    """.split()  # noqa: SIM905
)
_INDIC_ROMAN = _HINGLISH_WORDS | _BANGLISH_WORDS
_VOWELS = re.compile(r"[aeiouy]", re.IGNORECASE)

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
    # Keyboard mashing ("csbaacc za d cs c"): mostly words with no vowels.
    if tokens and sum(1 for w in tokens if not _VOWELS.search(w)) / len(tokens) > 0.5:
        return "und"
    hits = sum(1 for w in tokens if w in _INDIC_ROMAN)
    # Romanized Hindi or Bengali: several such words, or a good share of a short review.
    if hits >= 3 or (tokens and hits / len(tokens) >= 0.2 and hits >= 1):
        return "hinglish"
    return "en"


def _script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for char in text:
        if char.isalpha() and (script := _script_of(char)):
            counts[script] = counts.get(script, 0) + 1
    return counts


_CONTROL = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u200b-\u200d\u2060\ufeff]")
_SPACE_RUN = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def clean_text(text: str) -> str:
    """Tidy review text without changing its words: Unicode NFC, no control or
    zero-width characters, single spaces, no runs of blank lines."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    text = _SPACE_RUN.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def is_themable(text: str, language: str, min_words: int, languages: list[str]) -> bool:
    """English or Hinglish (by default) with at least ``min_words`` words (EC-DATA-06/07)."""
    return language in languages and len(words(text)) >= min_words
