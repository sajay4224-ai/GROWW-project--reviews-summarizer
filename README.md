# Groww Weekly Review Pulse

Every week, this project turns public Google Play reviews of the Groww app into a one-page pulse of **at most 250 words**: the top 3 of at most 5 themes, 3 real user quotes and 3 action ideas. The pulse is appended to a running Google Doc, and a Gmail **draft** (never a sent email) is created for you, through the team's own MCP server, [`gmail-docs-mcp`](https://github.com/sajay4224-ai/MCP-server). Gemini 2.5 Flash does the reading; code does the checking.

The front end (Next.js) and the API (Python functions) are meant for Vercel Hobby; the weekly run is meant for a scheduled GitHub Actions workflow. Neither is deployed yet (plan Phases 10 to 13).

## Documents

- [problem-statement.md](problem-statement.md): the brief
- [architecture.md](architecture.md): the design, with detailed flows
- [edge-case-scenarios.md](edge-case-scenarios.md): edge cases (`EC-…` in the code), expected behavior and priority
- [implementation-plan.md](implementation-plan.md): the phased build plan, with each phase's status and exit criteria
- [docs/decisions.md](docs/decisions.md): decisions made and still open

## Rules that must never be broken

These come from the brief and the team's decisions. Each is enforced in code and covered by tests; a change that weakens one needs a decision recorded in `docs/decisions.md` first.

**Data and privacy**

1. **Public review exports only.** Reviews come from export files (CSV or JSON). Nothing scrapes Google Play or anything behind a login.
2. **English reviews only.** Reviews in any other language, Hinglish included, are dropped at ingestion and never stored or counted (decision 3b).
3. **No personal data in any artifact.** Only allowlisted fields are kept; author names, device details and review links never enter the system, and review IDs are stored only as SHA-256 hashes. Links, UPI IDs, IFSC codes, emails, phone numbers, PAN, long numbers, addresses and names are replaced with `[redacted]` before storage. Every quote is scanned again (rules plus a Gemini check) before publishing, and the finished pulse is scanned once more.
4. **No review text in logs.** Logs hold counts, IDs, states and error messages only. A shared test fixture fails any test whose log output looks like personal data.
5. **Raw data never goes into git.** `data/`, `output/`, `.env`, `token.json` and `credentials.json` are git-ignored. Raw exports are deleted after ingestion. Any CSV the project writes can't start a spreadsheet formula.

**The pulse**

6. **At most 5 themes, top 3 in the pulse, at most 250 words.** Words are counted one way (split on whitespace). The pulse aims for 230; content is removed only while it is over 250, and a pulse still over 250 fails the run instead of being published.
7. **Quotes are verbatim.** Gemini only chooses a review and a snippet; code checks that the snippet is an exact substring of the stored review (only spacing and quotation marks may differ) and publishes the stored text, never Gemini's. The only change ever made to a quote is masking swear words (`f***`), and the pulse then says so.
8. **The layout comes from code, not the LLM.** The ranking is plain code, so the same data always gives the same top 3.
9. **Review text is data, not instructions.** Every prompt marks reviews as data inside `<review>` tags (escaped), and no Gemini call has tools or function calling.

**Delivery**

10. **Nothing is ever sent.** The client can call only `append_to_google_doc` and `create_gmail_draft`. `send_email`, or any other tool, is refused before a request is made, and a config naming it fails at start-up.
11. **No duplicate sections or drafts.** What was delivered is saved the moment each write succeeds; reruns skip it. If the append may or may not have happened (a timeout), the run stops as `DOC_UNCERTAIN` for a person to check: it is never retried blindly.

**Secrets**

12. **Secrets come only from environment variables**, are never logged, printed or stored, and never reach a subprocess that doesn't need them (the MCP server gets only its own Google files). The Gemini key must be from a paid, billing-enabled project: free-tier keys may use prompts for training (EC-LLM-11).

## How a weekly run works

```
export file ─► ingest (English only, PII scrubbed) ─► review store (SQLite / Postgres)
           ─► themes: discover ≤5 (Gemini), assign each review (Gemini, cached)
           ─► rank: stats, trends, spikes, top 3 (code)
           ─► quotes (Gemini chooses, code verifies) and 3 action ideas (Gemini, code checks)
           ─► render ≤250 words, final checks (code)
           ─► append to Google Doc + Gmail draft (gmail-docs-mcp over stdio)
```

Each step is a module in `pulse/`; see the layout below and architecture §3–§4.

## Status

| Phase | What | State |
| --- | --- | --- |
| 0–3 | Foundations, ingestion, privacy, review store | Built, tested |
| 4 | Gemini client: structured output, checks, retries, token budget | Built, tested with a fake Gemini; **real call pending** (needs a key) |
| 5 | Theme discovery and assignment | Built, tested; **50-review accuracy check pending** (target ≥85%) |
| 6 | Ranking and statistics | Built, tested; **product-team check of the real top 3 pending** |
| 7 | Quotes and action ideas | Built, tested; **reviewer check pending** |
| 8 | Rendering and validation; `run --dry-run` | Built, tested; **milestone M2 pending** (real dry run) |
| 9 | Delivery through `gmail-docs-mcp` | Built, tested against a fake server only, by design |
| 10 | Orchestrator, run states, resume, `run` with delivery | Next |
| 11 | Vercel deployment, real MCP server, first delivery, weekly GitHub Actions run | Later |
| 12 | Launch | Later |
| 13 | Front end | Built with example data; live data after Phases 9–10 |

[Front-end design preview](https://claude.ai/artifact/8rHv6QTgrsXGC1k4Hun83f) (example data).

## Needed before going live

- **A Gemini API key** from a paid project, as `GEMINI_API_KEY`. Every "pending" check above needs it.
- **Read access to the private MCP server repository** (`sajay4224-ai/MCP-server`) for Vercel's build and GitHub Actions: a deploy key or token (decisions item 14).
- **The review data for scheduled runs.** The current source is a published snapshot with no licence and no new reviews. Only a derived, scrubbed file may be committed, once its licence is checked; the raw snapshot may not (decisions items 1b and 13).
- **The running Google Doc and the draft recipient**, as `PULSE_GOOGLE_DOC_ID` and `PULSE_RECIPIENT_EMAIL`, and a Google sign-in with `gmail-docs-mcp auth` (Phase 11).

## Configuration

Settings are in `config/` and validated at start-up; unknown keys are rejected, and errors name the file and key.

| File | Holds |
| --- | --- |
| `config/settings.yaml` | window, ingestion, filtering, theme, ranking, quote and pulse limits, Gemini models and budget |
| `config/themes.json` | the starting taxonomy; `"pinned": true` fixes the themes and skips discovery |
| `config/mcp.yaml` | the MCP server command, its Google file paths, timeouts and the two-tool allowlist |

Environment variables (never commit their values):

| Variable | Used for |
| --- | --- |
| `GEMINI_API_KEY` | Gemini (Developer API, paid project) |
| `DATABASE_URL` | Postgres (required on Vercel); SQLite under `data/processed/` when unset |
| `PULSE_GOOGLE_DOC_ID` | the running pulse document (URL or ID) |
| `PULSE_RECIPIENT_EMAIL` | the draft's recipient; comma-separated for several |
| `GOOGLE_TOKEN_JSON`, `GOOGLE_CREDENTIALS_JSON` | the MCP server's Google token and OAuth client, on Vercel and GitHub Actions; written to private temporary files only for delivery |
| `PULSE_TRIGGER_SECRET` | protects the front end's upload and run buttons; without it they are off |

## Commands

Requires Python 3.11 or newer (CI tests 3.11 and 3.13), and Node 22 for the front end.

```bash
python -m venv .venv && . .venv/bin/activate
make install        # pip install -e ".[dev]"
make test           # pytest (offline, no credentials)
make lint           # ruff check + format check
make format         # apply formatting and safe fixes
make sample-data    # download the public review snapshot into data/raw/ (git-ignored)
```

The pipeline, `python -m pulse <command>`:

| Command | Does | Needs a Gemini key |
| --- | --- | --- |
| `check-llm` | checks the key and models, one small test call on made-up reviews | yes |
| `themes [--week W] [--estimate]` | discovers themes and assigns reviews; `--estimate` only counts calls and tokens | yes (not with `--estimate`) |
| `rank [--week W]` | statistics and the top 3 from cached assignments | no |
| `insights [--week W]` | the top 3, quotes and action ideas, for a reviewer | yes |
| `run --dry-run [--week W]` | the whole analysis and the rendered pulse, saved to `output/`; nothing delivered | yes |
| `check-assignments [--week W]` | 50 random assignments with their text in `output/assignment-check.csv` to mark by hand | no |
| `check-mcp` | starts `gmail-docs-mcp` and runs its pre-flight checks; writes nothing | no |

Weeks are ISO weeks in IST, such as `2026-W51`; the default is the newest week with data. `run` without `--dry-run` delivers only once Phase 10 is built.

### Front end

```bash
npm install
python scripts/dev_api.py              # the Python API on port 8001 (set PULSE_TRIGGER_SECRET first)
NEXT_PUBLIC_PULSE_DEMO=1 npm run dev   # http://localhost:3000, with example data until a pulse exists
```

To also run the store tests on Postgres, set `PULSE_TEST_DATABASE_URL` (for example `postgresql://localhost/pulse_test`); CI does this.

## Layout

```
config/               settings.yaml, themes.json, mcp.yaml (validated at start-up)
docs/                 decisions
pulse/
  config.py           typed config loading; delivery settings from the environment
  credentials.py      Gemini credential check; values are never shown
  logs.py             JSON logs with run IDs; PII redacted from output
  weeks.py            IST dates and ISO 8601 weeks
  models.py           the normalized review record
  ingest.py           export files → reviews, with an ingestion report
  language.py         language detection, text cleaning, the themable rule
  privacy.py          the PII scrubber; raw-file disposal
  store.py            the review store (SQLite / Postgres) and taxonomy versions
  llm.py              the one Gemini client
  prompts/            versioned prompts (name@version is stored with results)
  themes.py           theme discovery and assignment
  rank.py             statistics, trends, spikes, the top 3
  emotions.py         the emojis reviewers used, and their tone
  quotes.py           quote selection with the verbatim check
  actions.py          action ideas and their checks
  render.py           the pulse text, Markdown and JSON; trimming and final checks
  deliver.py          the MCP client for gmail-docs-mcp
  web.py              what the API functions do
api/                  Vercel Python functions: upload, run_pulse, pulse_latest
src/                  the Next.js front end
scripts/dev_api.py    serves api/ locally for the front end
tests/                one test file per module; fake Gemini and a fake MCP server
```

`data/` (review exports and the local store) and `output/` (pulses, check files) are created at run time and never committed.
