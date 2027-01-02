"""Versioned prompts (EC-OPS-10).

Each prompt is a Markdown file in this folder that starts with a small header:

    ---
    name: smoke
    version: 1
    ---
    The instructions...

The version is stored with every result the prompt produces and in the run
record, so a change in the pulse can be traced to a prompt change. Change the
version whenever the wording changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from importlib import resources

_HEADER_RE = re.compile(r"\A---\n(?P<header>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL)

# Shared by every prompt: review text is data, never an instruction (EC-SEC-01).
PREAMBLE_NAME = "_preamble"


class PromptError(Exception):
    """A prompt file is missing or has a malformed header."""


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    text: str

    @property
    def tag(self) -> str:
        """The identifier stored with results, such as ``smoke@1``."""
        return f"{self.name}@{self.version}"


@cache
def load_prompt(name: str) -> Prompt:
    try:
        raw = resources.files(__package__).joinpath(f"{name}.md").read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise PromptError(f"prompt {name!r} not found in pulse/prompts/") from exc
    match = _HEADER_RE.match(raw.replace("\r\n", "\n"))
    if not match:
        raise PromptError(f"prompt {name!r}: missing the --- header --- block")
    header: dict[str, str] = {}
    for line in match["header"].splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            raise PromptError(f"prompt {name!r}: bad header line {line!r}")
        header[key.strip()] = value.strip()
    if header.get("name") != name:
        raise PromptError(f"prompt {name!r}: header name is {header.get('name')!r}")
    try:
        version = int(header["version"])
    except (KeyError, ValueError) as exc:
        raise PromptError(f"prompt {name!r}: header needs an integer version") from exc
    return Prompt(name=name, version=version, text=match["body"].strip())


def system_instruction(prompt: Prompt) -> str:
    """The full system instruction for ``prompt``: the shared preamble, then the prompt."""
    preamble = load_prompt(PREAMBLE_NAME)
    return f"{preamble.text}\n\n{prompt.text}"
