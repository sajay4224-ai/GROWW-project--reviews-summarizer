"""Command line: ``python -m pulse <command>``.

Commands so far:

- ``check-llm``: check the Gemini credential and models, then make one small
  structured test call on two made-up reviews (plan Phase 4 exit criterion).
- ``themes --week 2026-W51``: discover the taxonomy and assign themes to the
  window's reviews, then print the report (no review text). ``--estimate``
  prints the calls and tokens it would use, without calling Gemini.
- ``rank --week 2026-W51``: the statistics, spikes and top 3 from the cached
  assignments (run ``themes`` first). Plain code, no Gemini call.
- ``insights --week 2026-W51``: the top 3, then 3 verified quotes and 3 action
  ideas from Gemini, for a reviewer to check (plan Phase 7). Prints the quotes,
  which are what the pulse will publish.
- ``run --dry-run [--week 2026-W51]``: the whole analysis (themes, ranking,
  quotes, actions) and the rendered pulse, saved to ``output/`` and printed.
  Nothing is delivered (plan Phase 8, milestone M2).
- ``check-mcp``: start the gmail-docs-mcp server, run the pre-flight checks
  (token file, server name, tools and their inputs) and print what it found.
  Writes nothing to Docs or Gmail (plan Phase 9).
- ``check-assignments --week 2026-W51``: write 50 random assignments, with
  their review text, to ``output/assignment-check.csv`` (git-ignored) for a
  person to mark right or wrong (plan Phase 5 real-data check).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from pulse.actions import ActionError, suggest_actions
from pulse.config import ConfigError, load_mcp_config, load_settings, load_taxonomy
from pulse.credentials import MissingSecretError, load_gemini_credentials
from pulse.deliver import DeliveryError
from pulse.deliver import check as check_mcp_server
from pulse.llm import LlmClient, LlmError, OutputCheckError, Step, make_models_api, reviews_block
from pulse.logs import configure_logging
from pulse.prompts import load_prompt
from pulse.quotes import select_quotes
from pulse.rank import rank
from pulse.render import (
    RenderError,
    build,
    fit,
    llm_shortener,
    pulse_json,
    save,
    validate,
    write_csv,
)
from pulse.store import ReviewStore, StoreError
from pulse.themes import UNASSIGNED, ThemingError, estimate, theme_window
from pulse.weeks import Week, WeekError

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


def _latest_week(store: ReviewStore) -> Week:
    """The newest week with reviews: the snapshot doesn't get new ones (decisions item 1)."""
    latest = store.latest_review_date()
    if latest is None:
        raise ThemingError("the review store is empty; ingest an export first")
    return Week.containing(latest)


def themes(week_label: str | None, only_estimate: bool) -> int:
    settings = load_settings()
    with ReviewStore.open() as store:
        week = Week.parse(week_label) if week_label else _latest_week(store)
        window = store.window(week, settings.window.weeks)
        if only_estimate:
            stored = store.latest_taxonomy()
            cached = 0
            if stored is not None:
                cached = len(
                    store.assignments(stored.version, (r.review_id for r in window.for_theming))
                )
            print(json.dumps({"week": week.label, **estimate(window, settings, cached)}, indent=2))
            return 0
        credentials = load_gemini_credentials(settings.llm.backend)
        llm = LlmClient(
            settings.llm, make_models_api(credentials, settings.llm.step_timeout_seconds)
        )
        report = theme_window(store, window, llm, settings, load_taxonomy())
        print(json.dumps({"week": week.label, **report.to_dict()}, indent=2))
    return 0


def show_ranking(week_label: str | None) -> int:
    settings = load_settings()
    with ReviewStore.open() as store:
        week = Week.parse(week_label) if week_label else _latest_week(store)
        taxonomy = store.latest_taxonomy()
        if taxonomy is None or not taxonomy.themes:
            raise ThemingError("no taxonomy yet; run `python -m pulse themes` first")
        window = store.window(week, settings.window.weeks)
        assignments = store.assignments(taxonomy.version, (r.review_id for r in window.for_theming))
        result = rank(window, assignments, taxonomy, settings)
    print(json.dumps({"taxonomy_version": taxonomy.version, **result.to_dict()}, indent=2))
    return 0


def insights(week_label: str | None) -> int:
    settings = load_settings()
    with ReviewStore.open() as store:
        week = Week.parse(week_label) if week_label else _latest_week(store)
        taxonomy = store.latest_taxonomy()
        if taxonomy is None or not taxonomy.themes:
            raise ThemingError("no taxonomy yet; run `python -m pulse themes` first")
        window = store.window(week, settings.window.weeks)
        assignments = store.assignments(taxonomy.version, (r.review_id for r in window.for_theming))
    ranking = rank(window, assignments, taxonomy, settings)
    credentials = load_gemini_credentials(settings.llm.backend)
    llm = LlmClient(settings.llm, make_models_api(credentials, settings.llm.step_timeout_seconds))
    quotes = select_quotes(llm, window, ranking, assignments, taxonomy, settings)
    actions = suggest_actions(llm, window, ranking, assignments, taxonomy, settings)
    names = {t.id: t.name for t in taxonomy.themes}
    print(f"Week {week.label}: top themes " + ", ".join(names[t] for t in ranking.top))
    print("\nQuotes (verbatim from the stored reviews):")
    for q in quotes.quotes:
        print(f'- [{names[q.theme_id]}, {q.rating}★, {q.source}] "{q.text}"')
    for reason in quotes.missing:
        print(f"- missing: {reason}")
    print("\nAction ideas:")
    for idea in actions.ideas:
        print(f"- [{names[idea.theme_id]}, {idea.owner_hint}] {idea.title}\n  ({idea.rationale})")
    flags = ranking.flags + quotes.flags + actions.flags
    print("\nFlags: " + (", ".join(flags) if flags else "none"))
    return 0


def run(week_label: str | None, dry_run: bool, out_dir: Path) -> int:
    if not dry_run:
        print(
            "error: delivery to Google Docs and Gmail isn't built yet (plan Phase 9); "
            "use --dry-run",
            file=sys.stderr,
        )
        return 2
    settings = load_settings()
    credentials = load_gemini_credentials(settings.llm.backend)
    llm = LlmClient(settings.llm, make_models_api(credentials, settings.llm.step_timeout_seconds))
    with ReviewStore.open() as store:
        week = Week.parse(week_label) if week_label else _latest_week(store)
        window = store.window(week, settings.window.weeks)
        theming = theme_window(store, window, llm, settings, load_taxonomy())
        taxonomy = store.taxonomy(theming.taxonomy_version)
        assignments = store.assignments(taxonomy.version, (r.review_id for r in window.for_theming))
        latest = store.latest_review_date()
    ranking = rank(window, assignments, taxonomy, settings)
    quotes = select_quotes(llm, window, ranking, assignments, taxonomy, settings)
    actions = suggest_actions(llm, window, ranking, assignments, taxonomy, settings)
    data = build(
        ranking,
        quotes,
        actions,
        taxonomy,
        window.weeks_of_history,
        settings,
        latest.date() if latest else None,
    )
    rendered = fit(data, settings, llm_shortener(llm))
    validate(rendered, ranking, settings)
    record = pulse_json(
        rendered,
        ranking,
        quotes,
        actions,
        taxonomy,
        extra={"theming": theming.to_dict(), "window": window.to_dict(), "tokens": llm.budget.used},
        max_words=settings.pulse.max_words,
    )
    paths = save(rendered, record, out_dir)
    print(rendered.text)
    print(f"({rendered.words} words; saved {', '.join(str(p) for p in paths.values())})")
    flags = record["audit"]["flags"]
    if flags:
        print("Check before sending: " + ", ".join(flags))
    return 0


def check_mcp() -> int:
    config = load_mcp_config()
    found = check_mcp_server(config)
    print(f"Server: {found.server_name}")
    print(f"Tools: {', '.join(found.tools)}")
    print(f"Allowlisted: {config.tools.docs_append}, {config.tools.create_draft} (inputs checked)")
    print("Token file: present (not opened)")
    print(f"Document: {config.docs.document_id}")
    print(f"Drafts to: {', '.join(config.gmail.to)}")
    print("Nothing was written.")
    return 0


def check_assignments(week_label: str | None, count: int, out: Path) -> int:
    settings = load_settings()
    with ReviewStore.open() as store:
        week = Week.parse(week_label) if week_label else _latest_week(store)
        taxonomy = store.latest_taxonomy()
        if taxonomy is None or not taxonomy.themes:
            raise ThemingError("no taxonomy yet; run `python -m pulse themes` first")
        window = store.window(week, settings.window.weeks)
        by_id = {r.review_id: r for r in window.for_theming}
        rows = store.assignments(taxonomy.version, by_id)
        picked = random.Random(week.label).sample(sorted(rows), min(count, len(rows)))  # noqa: S311
        names = {t.id: t.name for t in taxonomy.themes}
        out.parent.mkdir(parents=True, exist_ok=True)
        table = [["n", "stars", "review", "theme", "sentiment", "correct (y/n)"]]
        for n, review_id in enumerate(picked, start=1):
            row, review = rows[review_id], by_id[review_id]
            theme = names.get(row["theme_id"], UNASSIGNED)
            table.append([n, review.rating, review.text, theme, row["sentiment"] or "", ""])
        with out.open("w", newline="", encoding="utf-8") as handle:
            write_csv(table, handle)  # cells can't run as formulas (EC-SEC-06)
    print(f"Wrote {len(picked)} assignments (taxonomy v{taxonomy.version}) to {out}.")
    print("Mark each row y or n; the target is at least 85% y. The file holds review text:")
    print("it is git-ignored; delete it when you're done.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pulse")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-llm", help="check the Gemini credential and make one test call")
    themes_cmd = sub.add_parser("themes", help="discover themes and assign them to the window")
    themes_cmd.add_argument(
        "--week", help="pulse week, such as 2026-W51 (default: newest with data)"
    )
    themes_cmd.add_argument(
        "--estimate", action="store_true", help="only estimate calls and tokens"
    )
    rank_cmd = sub.add_parser("rank", help="statistics and top 3 from the cached assignments")
    rank_cmd.add_argument("--week", help="pulse week (default: newest with data)")
    insights_cmd = sub.add_parser("insights", help="top 3, quotes and action ideas for a week")
    insights_cmd.add_argument("--week", help="pulse week (default: newest with data)")
    run_cmd = sub.add_parser("run", help="the weekly pulse (only --dry-run for now)")
    run_cmd.add_argument("--week", help="pulse week (default: newest with data)")
    run_cmd.add_argument("--dry-run", action="store_true", help="analyse and render, no delivery")
    run_cmd.add_argument("--out", type=Path, default=Path("output"))
    sub.add_parser("check-mcp", help="check the gmail-docs-mcp server without writing anything")
    check_cmd = sub.add_parser("check-assignments", help="write assignments for a person to check")
    check_cmd.add_argument("--week", help="pulse week (default: newest with data)")
    check_cmd.add_argument("--count", type=int, default=50)
    check_cmd.add_argument("--out", type=Path, default=Path("output/assignment-check.csv"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    try:
        if args.command == "check-llm":
            return check_llm()
        if args.command == "themes":
            return themes(args.week, args.estimate)
        if args.command == "rank":
            return show_ranking(args.week)
        if args.command == "insights":
            return insights(args.week)
        if args.command == "run":
            return run(args.week, args.dry_run, args.out)
        if args.command == "check-mcp":
            return check_mcp()
        if args.command == "check-assignments":
            return check_assignments(args.week, args.count, args.out)
    except (
        ActionError,
        ConfigError,
        DeliveryError,
        LlmError,
        MissingSecretError,
        RenderError,
        StoreError,
        ThemingError,
        WeekError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
