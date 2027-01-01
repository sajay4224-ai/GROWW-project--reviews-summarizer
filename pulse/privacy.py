"""Remove personal data from review titles and text (architecture §3.2).

``scrub(text)`` runs the patterns below in a fixed order, because some
overlap, and replaces each match with ``[redacted]``:

1. URLs, including shortened and bare-domain links (EC-SEC-02)
2. UPI IDs and IFSC codes, before emails because both contain ``@`` (EC-PII-04)
3. Email addresses (EC-PII-01)
4. Phone numbers, Indian and international (EC-PII-02)
5. PAN, and any run of 9 or more digits, spaced or not: Aadhaar, account,
   client and ticket numbers (EC-PII-03, EC-DATA-10)
6. Spelled-out numbers and "at / dot" email forms (EC-PII-07)
7. Personal names (EC-PII-05): after self-introductions and sign-offs, after
   role words ("agent Priya"), before "from support", and common Indian first
   names and surnames written with a capital letter

Strings that look like numbers but aren't personal (dates, times, amounts,
app versions, percentages) are protected before the number patterns run, so
they survive (EC-PII-08). Where a pattern is ambiguous, it redacts: leaking is
worse than an over-cautious quote.

The result carries the scrubbed text and how many items were removed, never
the removed values (EC-PII-09). Whatever this misses is caught later by the
quote rescan and the final scan of the pulse.
"""

from __future__ import annotations

import re
import shutil
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path

from pulse.logs import get_logger

log = get_logger(__name__)

REDACTED = "[redacted]"

_I = re.IGNORECASE


@dataclass(frozen=True)
class ScrubResult:
    """Scrubbed text and counts by kind. Never holds a removed value."""

    text: str
    redaction_count: int
    kinds: Counter[str] = field(default_factory=Counter, compare=False)


# ---------------------------------------------------------------- protected strings

# Matched first and hidden from the number patterns, then put back unchanged.
_PROTECTED = re.compile(
    r"""
      (?:₹|\brs\.?|\binr)\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:k|l|lakhs?|cr|crores?)\b)?  # amounts
    | \b\d[\d,]*(?:\.\d+)?\s?(?:rs|rupees|inr)\b                             # 500 rs
    | \b\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\b                                     # 1,00,000
    | \b\d{4}-\d{1,2}-\d{1,2}(?:[ t]\d{1,2}:\d{2}(?::\d{2})?)?\b             # 2026-12-30 10:15
    | \b\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}\b                                  # 30/12/2026
    | \b\d{1,2}:\d{2}(?::\d{2})?\s?(?:am|pm)?\b                              # 10:15 pm
    | \bv?\d+(?:\.\d+){2,}\b                                                 # 7.45.2
    | \b\d+(?:\.\d+)?\s?%                                                    # 12.5%
    """,
    re.VERBOSE | _I,
)

# Private-use characters: they contain no digits or letters, so no pattern matches them.
_SLOT_OPEN, _SLOT_CLOSE, _SLOT_BASE = "\ue000", "\ue001", 0xE100


def _protect(text: str) -> tuple[str, list[str]]:
    kept: list[str] = []

    def hide(match: re.Match[str]) -> str:
        kept.append(match.group(0))
        return f"{_SLOT_OPEN}{chr(_SLOT_BASE + len(kept) - 1)}{_SLOT_CLOSE}"

    return _PROTECTED.sub(hide, text), kept


def _restore(text: str, kept: list[str]) -> str:
    slot = re.compile(f"{_SLOT_OPEN}(.){_SLOT_CLOSE}")
    return slot.sub(lambda m: kept[ord(m.group(1)) - _SLOT_BASE], text)


# ---------------------------------------------------------------- patterns

_TLDS = (
    r"com|in|co\.in|net|org|io|co|me|ly|app|xyz|link|info|biz|site|online|shop|club|top|"
    r"live|page|to|gl|gg|cc|tk|ml|ga|cf|ru|cn|uk|us"
)

_URL = re.compile(
    rf"""
      \b(?:https?://|hxxps?://|www\.)\S+
    | (?<![@\w.])[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?(?:\.[a-z0-9\-]+)*\.(?:{_TLDS})\b(?:/\S*)?
    """,
    re.VERBOSE | _I,
)

# UPI handles have no dot after the @-part: name@okhdfcbank, 98765@ybl.
_UPI = re.compile(r"\b[\w.\-]{2,}@[a-z][a-z0-9]{1,}\b(?![.\-@]?\w)", _I)
_IFSC = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", _I)
_EMAIL = re.compile(r"\b[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+\b")

_PHONE = re.compile(
    r"""
      (?<![\w+])(?:\+|00)\d{1,3}[\s\-.]?\(?\d{2,5}\)?(?:[\s\-.]?\d{2,5}){1,4}(?!\w)  # +91 98765..
    | (?<![\w])(?:\+?91[\s\-]?|0)?[6-9]\d{2}[\s\-]?\d{2}[\s\-]?\d{2}[\s\-]?\d{3}(?!\d)  # 98765-..
    | (?<![\w])0\d{2,4}[\s\-]\d{6,8}(?!\d)                                            # 022-12345678
    | (?<![\w])1800[\s\-]?\d{3}[\s\-]?\d{3,4}(?!\d)                                   # toll-free
    """,
    re.VERBOSE,
)

_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", _I)
# 9+ digits, with single spaces, dashes or dots between them; also masked forms like 98XXXX1234.
_LONG_NUMBER = re.compile(
    r"""
      (?<![\w])\d(?:[\s\-.]?[\dxX*]){8,}(?![\w])   # 9+ digits, spaced or masked
    | (?<![\w.,])\d{8}(?![\w.,])                    # 8 digits: ticket numbers (28105753)
    """,
    re.VERBOSE,
)

_STATES = (
    r"andhra\s+pradesh|arunachal\s+pradesh|assam|bihar|chhattisgarh|goa|gujarat|haryana|"
    r"himachal\s+pradesh|jharkhand|karnataka|kerala|madhya\s+pradesh|maharashtra|manipur|"
    r"meghalaya|mizoram|nagaland|odisha|orissa|punjab|rajasthan|sikkim|tamil\s*nadu|telangana|"
    r"tripura|uttar\s+pradesh|uttarakhand|west\s+bengal|delhi|new\s+delhi|jammu|kashmir|"
    r"ladakh|puducherry|pondicherry|chandigarh|mumbai|bengaluru|bangalore|chennai|kolkata|"
    r"hyderabad|pune|ahmedabad|jaipur|lucknow"
)
# A postal address: up to five comma-separated parts ending in a state or city and a PIN code.
_ADDRESS = re.compile(
    rf"(?:[^\n,.;:!?]+,\s*){{0,5}}[^\n,.;:!?]*?\b(?:{_STATES})\b\s*[-,]?\s*\d{{3}}\s?\d{{3}}\b"
    r"(?:\s*(?:ind|india)\b)?",
    _I,
)
_PIN_CODE = re.compile(
    r"\b(?:pin\s*(?:code)?|pincode)\s*(?:no\.?|number)?\s*[:\-]?\s*\d{3}\s?\d{3}\b", _I
)

_NUMBER_WORDS = (
    r"zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple|"
    r"ek|do|teen|char|paanch|panch|chhe|che|saat|aath|nau|shunya"
)
_SPELLED_NUMBER = re.compile(
    rf"\b(?:(?:{_NUMBER_WORDS}|\d)[\s,\-]+){{5,}}(?:{_NUMBER_WORDS}|\d)\b", _I
)
_AT_DOT_EMAIL = re.compile(
    r"""
    \b[\w.\-]+(?:\s+dot\s+[\w\-]+)*\s*(?:\(at\)|\[at\]|\{at\}|\bat\b)\s*[\w\-]+
    (?:\s*(?:\(dot\)|\[dot\]|\{dot\}|\bdot\b)\s*[\w\-]+)+
    """,
    re.VERBOSE | _I,
)

# ---------------------------------------------------------------- names

# Words that follow "I am", "agent", etc. without being names.
_NOT_NAMES = frozenset(
    """
    a an the this that these those is was are were be been being am not no never very so too
    really just also still only already always now then here there and or but if because as
    of in on at to for from with by about into over under after before up down out off again
    i me my mine we us our you your he him his she her they them their it its who whom which
    what when where why how all any some every each both few more most much many other such
    same own can could will would shall should may might must do does did done having has had
    get got getting give gave given go going gone come came make made take took say said
    tell told call called calls calling ask asked asking help helped helping reply replied
    replies response responded respond answer answered contact contacted talk talked speak
    spoke sent send sends sending mail email emails message messages chat chats ticket tickets
    person people guy guys lady man woman someone somebody anyone anybody nobody everyone one
    team support service customer customers care executive executives agent agents staff
    representative representatives associate associates advisor adviser manager employee
    employees officer sir madam mam maam ji bhai bhaiya didi dear friend friends user users
    using use used unable able happy sad angry upset disappointed satisfied unsatisfied glad
    sure sorry sick tired frustrated fed scared worried confused stuck facing trying waiting
    new old good bad worst best great nice poor fine okay ok fake fraud rude polite helpful
    useless worst horrible terrible excellent amazing awesome pathetic
    groww app application platform account kyc demat upi bank money fund funds stock stocks
    share shares trading trader investor investing investment mutual sip ipo fno
    hai hain nahi nhi ka ki ke ko se ne bhi aur ya par mein main hum aap yeh ye woh wo
    today yesterday tomorrow week month year day days hours minutes time times
    back again later twice once mr mrs ms miss shri smt dr rm myself regards thanks thank dear
    hi hello hey please pls plz kindly says tells keeps gives gave picks picked hangs hung
    disconnects disconnected cut cuts wont dont didnt doesnt cant couldnt will would
    """.split()  # noqa: SIM905
)

_ROLE_WORDS = (
    r"agent|executive|representative|rep|associate|advisor|adviser|rm|relationship\s+manager|"
    r"employee|officer|staff(?:\s+member)?|supervisor|manager|caller|named|"
    r"mr|mrs|ms|miss|shri|smt|dr"
)
_SELF_INTRO = r"i\s+am|i'm|im|this\s+is|my\s+name\s+is|my\s+name's|myself|mera\s+naam|main"
_SIGN_OFF = r"regards|thanks|thank\s+you|thanking\s+you|thx|cheers|sincerely|yours\s+truly"
_SUPPORT = (
    r"support|customer\s+(?:care|support|service)|the\s+support\s+team|groww(?:\s+team)?|"
    r"your\s+team|the\s+team|helpdesk|help\s+desk|call\s+cent(?:er|re)"
)

# Case matters for names, so only the keyword parts are case-insensitive.
_WORD = r"(?:[A-Z]{2,}|[A-Za-z][a-z]+)"
_CAP_WORD = r"(?:[A-Z]{2,}|[A-Z][a-z]+)"

_AFTER_ROLE = re.compile(
    rf"\b(?i:{_ROLE_WORDS})\.?\s+(?i:named\s+)?(?P<name>{_WORD}(?:\s+{_CAP_WORD})?)"
)
_AFTER_INTRO = re.compile(rf"\b(?i:{_SELF_INTRO})\s+(?P<name>{_WORD}(?:\s+{_CAP_WORD})?)")
_AFTER_SIGN_OFF = re.compile(
    rf"\b(?i:{_SIGN_OFF})\s*[,.!\-–—:]*\s*(?P<name>{_CAP_WORD}(?:\s+{_CAP_WORD})?)\s*[.!]*\s*$"
)
_BEFORE_SUPPORT = re.compile(
    rf"(?P<name>\b{_WORD}(?:\s+{_CAP_WORD})?)\s+(?i:from|of|at)\s+(?i:{_SUPPORT})\b"
)
_CAPITALIZED = re.compile(rf"\b{_CAP_WORD}(?:\s+{_CAP_WORD})*\b")
_SENTENCE_START = re.compile(r"(?:^|[.!?\n]\s*|[\"'(]\s*)$")


@cache
def _name_lists() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """First names, surnames, and first names not matched in lowercase (``data/names.txt``)."""
    sections: dict[str, set[str]] = {"first names": set(), "surnames": set(), "exceptions": set()}
    target = sections["first names"]
    text = resources.files("pulse").joinpath("data/names.txt").read_text(encoding="utf-8")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            name = line.strip("[]")
            target = sections["exceptions" if name == "lowercase exceptions" else name]
        elif line and not line.startswith("#"):
            target.update(w.lower() for w in line.split())
    return (
        frozenset(sections["first names"]),
        frozenset(sections["surnames"]),
        frozenset(sections["exceptions"]),
    )


def _is_name_word(word: str) -> bool:
    first, last, _ = _name_lists()
    return word.lower() in first or word.lower() in last


_LOWER_WORD = re.compile(r"\b[a-z]{3,}\b")


def _name_span(candidate: str, require_known: bool) -> str | None:
    """The part of ``candidate`` to redact, or ``None`` if it isn't a name."""
    words = candidate.split()
    if not words or words[0].lower() in _NOT_NAMES:
        return None
    if require_known and not _is_name_word(words[0]):
        return None
    # Keep a second word only if it also looks like part of a name.
    if len(words) > 1 and (words[1].lower() in _NOT_NAMES or not words[1][0].isupper()):
        words = words[:1]
    return " ".join(words)


def _redact_names(text: str, counter: Counter[str]) -> str:
    spans: list[tuple[int, int]] = []

    def add(match: re.Match[str], group: str, require_known: bool) -> None:
        span = _name_span(match.group(group), require_known)
        if span:
            start = match.start(group)
            spans.append((start, start + len(span)))

    for match in _AFTER_ROLE.finditer(text):
        add(match, "name", require_known=False)
    for match in _AFTER_SIGN_OFF.finditer(text):
        add(match, "name", require_known=False)
    for match in _AFTER_INTRO.finditer(text):
        # "I am Rahul" vs "I am Disappointed": a capital letter alone isn't enough.
        name = match.group("name")
        known = _is_name_word(name.split()[0])
        explicit = re.match(r"my\s+name|mera\s+naam|myself", match.group(0), _I)
        if known or explicit:
            add(match, "name", require_known=False)
    for match in _BEFORE_SUPPORT.finditer(text):
        name = match.group("name")
        # "Stay away from Groww": a capital at the start of a sentence proves nothing.
        at_start = bool(_SENTENCE_START.search(text[: match.start("name")]))
        add(match, "name", require_known=not name[0].isupper() or at_start)
    # Known first names and surnames anywhere, when capitalized ("Rahul was rude"),
    # with the capitalized word right next to one ("ALAMGIR KABIR").
    for match in _CAPITALIZED.finditer(text):
        words = match.group(0).split()
        positions = []
        offset = match.start()
        for word in words:
            positions.append((offset, offset + len(word)))
            offset += len(word) + 1
        known = [_is_name_word(w) and w.lower() not in _NOT_NAMES for w in words]
        for i, word in enumerate(words):
            neighbour = (i > 0 and known[i - 1]) or (i + 1 < len(words) and known[i + 1])
            if known[i] or (neighbour and word.lower() not in _NOT_NAMES):
                spans.append(positions[i])

    # Known first names in lowercase, unless they are also everyday words.
    first, _, exceptions = _name_lists()
    for match in _LOWER_WORD.finditer(text):
        word = match.group(0)
        if word in first and word not in exceptions and word not in _NOT_NAMES:
            spans.append(match.span())

    if not spans:
        return text
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1 and text[merged[-1][1] : start].strip() == "":
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out, last = [], 0
    for start, end in merged:
        out.append(text[last:start])
        out.append(REDACTED)
        last = end
        counter["name"] += 1
    out.append(text[last:])
    return "".join(out)


# ---------------------------------------------------------------- entry point

_ORDERED = (
    ("url", _URL),
    ("address", _ADDRESS),
    ("address", _PIN_CODE),
    ("upi_id", _UPI),
    ("ifsc", _IFSC),
    ("email", _EMAIL),
    ("phone", _PHONE),
    ("pan", _PAN),
    ("long_number", _LONG_NUMBER),
    ("spelled_number", _SPELLED_NUMBER),
    ("at_dot_email", _AT_DOT_EMAIL),
)

_ADJACENT = re.compile(rf"{re.escape(REDACTED)}(?:[\s,\-/]*{re.escape(REDACTED)})+")


def scrub(text: str | None) -> ScrubResult:
    """Remove personal data from ``text``. Works the same on titles and review text."""
    if not text:
        return ScrubResult(text or "", 0)
    counter: Counter[str] = Counter()

    def replace(kind: str, pattern: re.Pattern[str], value: str) -> str:
        def sub(_: re.Match[str]) -> str:
            counter[kind] += 1
            return REDACTED

        return pattern.sub(sub, value)

    # URLs first, on the raw text, so a link's digits aren't split by protection.
    value = replace("url", _URL, text)
    for kind, pattern in _ORDERED[1:3]:
        value = replace(kind, pattern, value)
    value, kept = _protect(value)
    for kind, pattern in _ORDERED[3:]:
        value = replace(kind, pattern, value)
    value = _restore(value, kept)
    value = _redact_names(value, counter)

    # "[redacted] [redacted]" (a name and a surname, a number split in two) is one item.
    merges = 0

    def merge(match: re.Match[str]) -> str:
        nonlocal merges
        merges += match.group(0).count(REDACTED) - 1
        return REDACTED

    value = _ADJACENT.sub(merge, value)
    total = max(sum(counter.values()) - merges, 0)
    return ScrubResult(value, total, counter)


def scrub_fields(title: str | None, text: str) -> tuple[str | None, str, int]:
    """Scrub a review's title and text with the same rules (EC-PII-06)."""
    scrubbed_title = scrub(title) if title else None
    scrubbed_text = scrub(text)
    count = scrubbed_text.redaction_count + (
        scrubbed_title.redaction_count if scrubbed_title else 0
    )
    return (scrubbed_title.text or None) if scrubbed_title else None, scrubbed_text.text, count


# ---------------------------------------------------------------- raw files


def dispose_raw_files(
    raw_dir: Path,
    file_names: Iterable[str],
    *,
    delete: bool,
    archive_dir: Path | None,
) -> list[str]:
    """Delete (default) or archive raw exports after a successful ingestion (EC-PII-12).

    Only the files that were read are touched; rejected files stay for a person to look at.
    Returns the names handled.
    """
    handled = []
    for name in file_names:
        path = raw_dir / name
        if not path.is_file():
            continue
        if delete:
            path.unlink()
        else:
            if archive_dir is None:
                raise ValueError("archive_dir is required when raw files are kept")
            archive_dir.mkdir(parents=True, exist_ok=True)
            target = archive_dir / name
            if target.exists():
                target = archive_dir / f"{path.stem}.{_timestamp()}{path.suffix}"
            shutil.move(str(path), target)
        handled.append(name)
    if handled:
        log.info(
            "raw exports removed" if delete else "raw exports archived",
            extra={"fields": {"files": len(handled)}},
        )
    return handled


def _timestamp() -> str:
    from datetime import UTC, datetime

    return datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%S")
