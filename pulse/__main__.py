"""Command line: ``python -m pulse <command>``.

Commands so far:

- ``check-llm``: check the Gemini credential and models, then make one small
  structured test call on two made-up reviews (plan Phase 4 exit criterion).
"""

from __future__ import annotations

import argparse
import sys
from typing import Literal

from pydantic import BaseModel

from pulse.config import ConfigError, load_settings
from pulse.credentials import MissingSecretError, load_gemini_credentials
from pulse.llm import LlmClient, LlmError, OutputCheckError, Step, make_models_api, reviews_block
from pulse.logs import configure_logging
from pulse.prompts import load_prompt

# Made up for the test call: no real reviewer's text is sent.
SAMPLE_REVIEWS = [
    ("t1", "Love the app, buying mutual funds takes a minute."),
    ("t2", "My withdrawal has been stuck for 5 days and support doesn't reply."),
]


class _Verdict(BaseModel):
    review_id: str
    sentiment: Literal["positive", "negative", "mixed"]


class _Verdicts(BaseModel):
    items: list[_Verdict]


def _check_ids(value: _Verdicts) -> None:
    got = sorted(v.review_id for v in value.items)
    if got != sorted(rid for rid, _ in SAMPLE_REVIEWS):
        raise OutputCheckError("answer doesn't cover exactly the test reviews")


def check_llm() -> int:
    settings = load_settings()
    credentials = load_gemini_credentials(settings.llm.backend)
    print(f"Backend: {credentials}")
    llm = LlmClient(settings.llm, make_models_api(credentials, settings.llm.step_timeout_seconds))
    for model in llm.check_models():
        print(f"Model available: {model}")
    prompt = load_prompt("smoke")
    for tier in dict.fromkeys(["reasoning", "bulk"]):
        step = Step(
            name=f"smoke_{tier}", prompt=prompt, tier=tier, max_output_tokens=512, thinking_budget=0
        )
        result = llm.generate(step, reviews_block(SAMPLE_REVIEWS), _Verdicts, check=_check_ids)
        answer = ", ".join(f"{v.review_id}={v.sentiment}" for v in result.value.items)
        print(f"{tier} ({result.model}): {answer}; {result.usage.total_tokens} tokens")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pulse")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-llm", help="check the Gemini credential and make one test call")
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    try:
        if args.command == "check-llm":
            return check_llm()
    except (ConfigError, MissingSecretError, LlmError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
