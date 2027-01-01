# GROWW-project--reviews-summarizer

Summarize Google Play Store reviews of the Groww app weekly and deliver a one-page pulse: top themes, real user quotes and three action ideas. The pulse is added to a Google Doc and sent to you as a Gmail draft, through the team's [`gmail-docs-mcp`](https://github.com/sajay4224-ai/MCP-server) server.

## Documents

- [problem-statement.md](problem-statement.md): the brief
- [architecture.md](architecture.md): the design, with detailed flows
- [edge-case-scenarios.md](edge-case-scenarios.md): edge cases, expected behavior and priority
- [implementation-plan.md](implementation-plan.md): the phased build plan
- [docs/decisions.md](docs/decisions.md): decisions made and still open

## Status

- **Phase 0 (foundations):** project setup, config loading and validation, the Gemini credential check, PII-safe logging, and IST / ISO week handling.
- **Phase 1 (ingestion):** reads CSV and JSON review exports from `data/raw/` into normalized records. It detects the encoding (including UTF-16), maps column names through aliases, keeps only allowlisted fields, validates ratings and dates, and keeps the latest version of edited or duplicated reviews.

The remaining phases (privacy scrubbing, the review store, Gemini analysis and delivery) come next.

## Development

Requires Python 3.11 or newer.

```bash
python -m venv .venv && . .venv/bin/activate
make install    # pip install -e ".[dev]"
make test       # pytest
make lint       # ruff check + format check
make format     # apply formatting and safe fixes
```

Tests run offline and need no credentials.

## Layout

```
config/            settings.yaml, themes.json, mcp.yaml (validated at start-up)
docs/              decisions
pulse/
  config.py        typed config loading; errors name the file and key
  credentials.py   Gemini credential check; values are never shown
  logs.py          JSON logs with run IDs; PII redacted from output
  weeks.py         IST dates and ISO 8601 weeks
  models.py        the normalized review record
  ingest.py        export files → reviews, with an ingestion report
  language.py      language detection and the themable rule
tests/             one test file per module; a shared check fails any test that logs PII
```

`data/` (review exports and the review store) and `output/` (pulses and run records) are created at run time and are never committed.
