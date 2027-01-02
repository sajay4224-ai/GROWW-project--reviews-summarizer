# GROWW-project--reviews-summarizer

Summarize English Google Play Store reviews of the Groww app weekly and deliver a one-page pulse: top themes, real user quotes and three action ideas. The pulse is added to a Google Doc and sent to you as a Gmail draft, through the team's [`gmail-docs-mcp`](https://github.com/sajay4224-ai/MCP-server) server. The front end and the back end will be deployed on Vercel (see [architecture.md](architecture.md) §12).

## Documents

- [problem-statement.md](problem-statement.md): the brief
- [architecture.md](architecture.md): the design, with detailed flows
- [edge-case-scenarios.md](edge-case-scenarios.md): edge cases, expected behavior and priority
- [implementation-plan.md](implementation-plan.md): the phased build plan
- [docs/decisions.md](docs/decisions.md): decisions made and still open

## Status

- **Phase 0 (foundations):** project setup, config loading and validation, the Gemini credential check, PII-safe logging, and IST / ISO week handling.
- **Phase 1 (ingestion):** reads CSV and JSON review exports into normalized records. It detects the encoding (including UTF-16), maps column names through aliases, keeps only allowlisted fields, cleans the text, validates ratings and dates, keeps the latest version of edited reviews, and **keeps English reviews only**.
- **Phase 2 (privacy):** removes links, UPI IDs, IFSC codes, emails, phone numbers, PAN, long numbers, addresses, spelled-out numbers and names from titles and text, and deletes raw exports after ingestion.
- **Phase 3 (review store):** SQLite locally, Postgres on Vercel; upserts with edit handling, the 12-week window, near-duplicate removal, retention and health checks.

- **Phase 4 (Gemini client):** one wrapper for every Gemini call (structured JSON output, checks, retries, token budget), versioned prompts, and `make check-llm` for a real test call.
- **Front end:** a one-page Next.js dashboard (overview, detailed summary per theme, how users felt from their emojis, upload and run), with the Python API in `api/`. It shows example data until the pipeline produces pulses. [Design preview](https://claude.ai/artifact/8rHv6QTgrsXGC1k4Hun83f).

- **Phase 5 (themes):** discovery of at most 5 themes with stable, versioned IDs, and cached assignment of every review in batches, with the checks for invented or missing IDs, safety blocks, and unassigned, dominant or overlapping themes. `python -m pulse themes --estimate` shows the calls and tokens a run would use; `python -m pulse themes` runs it (needs `GEMINI_API_KEY`).

- **Phase 6 (ranking):** statistics per theme, trends against a baseline, the score, the top 3, headline numbers, spike days and emojis, all in plain code (`python -m pulse rank`).

- **Phase 7 (quotes and actions):** 3 quotes that code proves are copied exactly from stored reviews and free of personal data (rules plus a Gemini check), with fallbacks, profanity masking and review flags; and 3 checked action ideas, one or more per top theme. `python -m pulse insights` shows them (needs `GEMINI_API_KEY`).

- **Phase 8 (rendering):** the pulse as plain text (for Docs and Gmail), Markdown and JSON, at most 250 words with trimming steps, header notes, a "How users felt" emoji line, and final checks (counts, shares, a PII scan). `python -m pulse run --dry-run` runs everything and saves the pulse to `output/` without delivering it (needs `GEMINI_API_KEY`).

- **Phase 9 (delivery):** an MCP client for `gmail-docs-mcp` that appends the week's section to the running Google Doc in one call and creates a Gmail draft, with pre-flight checks, a tool allowlist that refuses `send_email`, retries for Google rate limits, `DOC_UNCERTAIN` and `PARTIAL` handling, and a record that stops duplicates. Tested against a fake server; `python -m pulse check-mcp` checks the real one once it is installed (Phase 11).

Next: the orchestrator, run states and the `run` command (Phase 10), then deployment.

## Development

Requires Python 3.11 or newer.

```bash
python -m venv .venv && . .venv/bin/activate
make install    # pip install -e ".[dev]"
make test       # pytest
make lint       # ruff check + format check
make format     # apply formatting and safe fixes
make sample-data  # download the public review snapshot into data/raw/ (git-ignored)
```

### Front end

```bash
npm install
python scripts/dev_api.py          # the Python API on port 8001 (set PULSE_TRIGGER_SECRET first)
NEXT_PUBLIC_PULSE_DEMO=1 npm run dev   # http://localhost:3000, with example data until a pulse exists
```

Tests run offline and need no credentials. To also run the store tests on Postgres, set `PULSE_TEST_DATABASE_URL` (for example `postgresql://localhost/pulse_test`); CI does this.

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
  language.py      language detection, text cleaning, the themable rule
  privacy.py       the PII scrubber; raw-file disposal
  store.py         the review store (SQLite / Postgres)
  data/names.txt   names the scrubber looks for
tests/             one test file per module; a shared check fails any test that logs PII
```

`data/` (review exports and the review store) and `output/` (pulses and run records) are created at run time and are never committed.
