# Implementation Plan: Groww Weekly Review Pulse

This plan builds the system described in [architecture.md](architecture.md), phase by phase. Every phase lists the edge cases from [edge-case-scenarios.md](edge-case-scenarios.md) that it must handle, and the tests that prove it. The appendix maps every P0 and P1 edge case to the phase that covers it.

## Overview

| Phase | Name | Main output | Depends on | Effort (1 dev) |
| --- | --- | --- | --- | --- |
| 0 | Foundations and decisions | Repo skeleton, config, logging, date utilities, decisions recorded | – | 2 days |
| 1 | Ingestion | Export files → normalized records | 0 | 2 days |
| 2 | Privacy (PII scrubber) | Scrubbed text, PII test suite | 0 | 2 days |
| 3 | Review store and filtering | Store (SQLite locally, Postgres on Vercel) with the window of clean English reviews | 1, 2 | 1.5 days |
| 4 | LLM client wrapper | One safe way to call Gemini | 0 | 1.5 days |
| 5 | Theme discovery and assignment | Versioned taxonomy, cached assignments | 3, 4 | 3 days |
| 6 | Ranking and statistics | Top 3 themes and headline numbers | 5 | 1.5 days |
| 7 | Quotes and action ideas | 3 verbatim quotes, 3 actions | 6 | 2.5 days |
| 8 | Rendering and validation | ≤250-word pulse file | 7 | 1.5 days |
| 9 | MCP delivery | Delivery code for `gmail-docs-mcp`, built and tested against a fake server | 0 (can run in parallel with 1–8) | 2 days |
| 10 | Orchestrator, run states, CLI and API | `run`, `resume`, `--dry-run`; time-budgeted steps; Vercel Python endpoints | 8, 9 | 3 days |
| 11 | Vercel deployment, MCP server and operations | Front end and API on Vercel Hobby with Postgres, `gmail-docs-mcp` signed in, first real delivery, weekly GitHub Actions run, alerts, runbook | 10 | 3 days |
| 12 | End-to-end testing, pilot and launch | Signed-off first pulses | 11, 13 | 3 days + 2–3 pilot weeks |
| 13 | Front end on Vercel | Dashboard for runs, pulses and uploads, with sign-in | 10 (can run in parallel with 11) | 3–4 days |

The effort figures are rough estimates for one developer, to help with planning. They assume the open decisions in Phase 0 are answered quickly.

**Status:** Phases 0–9 are built (Phases 4–8 still need their real-Gemini checks; Phase 9 is tested only against a fake server, as planned), with tests passing in CI. Phase 13 (the front end) is built against example data and the API endpoints that exist so far; it fills in as Phases 5–10 land. It is numbered last because it was added later.

**Deployment:** the front end and the back end both run on **Vercel** (architecture §12). The pipeline stays a plain Python package, with the CLI for local use and thin Vercel functions in front of it.

```mermaid
flowchart LR
    P0[0. Foundations] --> P1[1. Ingestion]
    P0 --> P2[2. PII scrubber]
    P0 --> P4[4. LLM wrapper]
    P0 --> P9[9. MCP delivery<br/>fake server]
    P1 --> P3[3. Store + filtering]
    P2 --> P3
    P3 --> P5[5. Themes]
    P4 --> P5
    P5 --> P6[6. Ranking]
    P6 --> P7[7. Quotes + actions]
    P7 --> P8[8. Rendering]
    P8 --> P10[10. Orchestrator + CLI]
    P9 --> P10
    P10 --> P11[11. Vercel deploy,<br/>MCP server, cron + ops]
    P10 --> P13[13. Front end<br/>on Vercel]
    P11 --> P12[12. E2E, pilot, launch]
    P13 --> P12
```

### Milestones

| Milestone | Reached after | What can be shown |
| --- | --- | --- |
| **M1: Clean data** | Phase 3 | A real export loaded into the store, with PII removed and counts per week. |
| **M2: First pulse on screen** | Phase 8 | `python -m pulse run --dry-run` prints a real pulse for last week. |
| **M3: Delivered** | Phase 11 | A run on Vercel uses the real `gmail-docs-mcp` server to append a real section to the pulse document and create a real Gmail draft. |
| **M4: Live** | Phase 12 | The weekly Vercel Cron schedule is on, the front end is in use, and the pilot pulses have been signed off. |

### Working rules for every phase

- Each phase ends with its tests passing in CI, and its exit criteria checked.
- Every edge case handled in a phase gets a test named after its ID, for example `test_ec_pii_05_names_redacted`.
- No phase may print review text to logs (EC-PII-11). This is checked by a shared test fixture from Phase 0 onward.
- Real review data is never committed. Test fixtures are small, synthetic or hand-anonymized samples.

---

## Phase 0: Foundations and decisions

**Status: done.** Open decisions are tracked in `docs/decisions.md`.

**Goal:** a working project skeleton, with configuration, logging, date handling and the open decisions settled, so later phases don't need to revisit them.

### Steps

1. **Record the open decisions** (architecture §11) in `docs/decisions.md`:
   1. The review export to use (the format, and who downloads it each week). Get one **real sample export** to build against.
   2. The Gemini backend (Vertex AI, or the Gemini Developer API on a paid project; never a free-tier key) and the Pro and Flash model IDs to start with. (EC-LLM-11)
   3. The language (Python assumed) and Python version (3.11+ suggested).
   4. The draft recipient (address or alias).
   5. Where scheduled runs happen: a team member's machine, or CI.

   Already settled: the MCP server is `gmail-docs-mcp`, run locally over stdio, with its tools confirmed (architecture §6); the pulse goes into one running Google Doc, a section per week (architecture §3.10). The server itself is installed later, in Phase 11, once the pipeline exists.
2. **Update architecture.md** with the behaviors marked **New** in the edge case document (its last section), so the design and the plan match.
3. **Create the repository skeleton** following architecture §8: `pulse/`, `config/`, `tests/`, `data/` and `output/`.
4. **Set up the project:** `pyproject.toml` with the dependencies (`google-genai`, `mcp` pinned to major version 2, `pydantic`, `pyyaml`, a CSV/encoding helper, `pytest`), a formatter and linter, and `make test` / `make lint` commands.
5. **Add `.gitignore`** entries for `data/`, `output/`, `.env` and local caches. (EC-PII-12, EC-SEC-04)
6. **Write the config loader** (`pulse/config.py`): typed Pydantic models for `settings.yaml`, `themes.json` and `mcp.yaml`, validated at start-up. Bad YAML, missing keys, wrong types, invalid ranking weights and an invalid recipient all fail immediately, naming the key. (EC-OPS-06, EC-RK-07, EC-MCP-10)
7. **Write the secrets loader** (`pulse/credentials.py`): reads the Gemini credential from the environment only (`GEMINI_API_KEY`, or the Vertex AI variables and Application Default Credentials). A missing secret fails at start-up with the variable's name and never its value. The MCP server's Google token is not read by the pipeline at all; later phases only check that its file exists. (EC-OPS-07, EC-SEC-04)
8. **Write the logging setup** (`pulse/logs.py`): structured JSON logs with a run ID. Add a log filter, plus a shared test fixture that fails any test whose log output matches PII patterns or contains review text. (EC-PII-11)
9. **Write the date and week utilities** (`pulse/weeks.py`): all boundaries in IST, ISO 8601 week numbers, and "last complete Monday–Sunday week" as the default target. (EC-OPS-05, EC-RN-04)
10. **Set up CI** (GitHub Actions): lint, tests and a secret-scanning step on every push. (EC-SEC-04)

### Tests

- Config: valid config loads; each kind of invalid config fails with the right key named.
- Secrets: missing variables fail without printing values.
- Weeks: 2026-W53 and 2027-W01 boundaries; a UTC timestamp late on Sunday lands in the right IST week.
- Logging: the PII fixture catches a planted email in a log line.

### Exit criteria

- [ ] All five decisions are recorded, and the sample export is in hand.
- [ ] `make test` and `make lint` pass in CI.
- [ ] architecture.md has been updated with the **New** behaviors.

---

## Phase 1: Ingestion

**Status: done.** Also built: text cleaning, and dropping every non-English review (`filtering.languages: [en]`, EC-DATA-06). Tested on the public snapshot: 10,269 rows read, no invalid rows, 9,497 English reviews kept.

**Goal:** read any supported export file into normalized records with only the allowed fields, reliably, whatever the encoding or format quirks.

### Steps

1. **Define the normalized record** (`pulse/models.py`): `review_id`, `rating`, `title`, `text`, `review_date`, `last_updated`, `app_version`, `language`, `themable`, as a Pydantic model.
2. **Define the `ReviewSource` interface** (`pulse/ingest.py`) with a `read(path) -> Iterator[RawRow]` method, so new sources can be added later.
3. **Encoding detection:** check for a byte-order mark, then try UTF-16, then UTF-8. Test with Hindi text and emoji. (EC-IN-04)
4. **CSV reader:** streaming, chunked, with a parser that handles quoted newlines and embedded commas. Count rows that still fail as `invalid`; flag the run if more than 5% fail. (EC-IN-07, EC-IN-13)
5. **JSON reader:** the same interface, for JSON exports.
6. **File type check:** only `.csv` and `.json` are accepted. Other files are rejected with a message, and the rest of the folder is still processed. (EC-IN-03)
7. **Column mapping:** map source columns to normalized fields using aliases in `settings.yaml` (for example "Star Rating", "rating", "score"). If a required field can't be found, fail with the list of columns seen. (EC-IN-05)
8. **Allowlist of kept fields:** only mapped, allowed fields are passed on. Everything else, including device, review link, author and any unknown column, is dropped here. (EC-IN-06, EC-PII-10)
9. **`review_id`:** a SHA-256 hash of the source review ID (or of date + text when there is none). It never contains the original ID.
10. **Field validation:** rating must be an integer 1–5; dates are parsed from the supported formats and epoch milliseconds, converted to IST, and rejected if in the future or before 2016. Invalid rows are skipped and counted by reason. (EC-IN-08, EC-IN-09, EC-IN-10)
11. **Edited reviews and overlapping files:** when the same `review_id` appears twice, in one file or across several, keep the one with the latest `last_updated`. The result doesn't depend on the order files are read. (EC-IN-11, EC-IN-12)
12. **Input checks at run level:** no files → `FAILED_INGEST` (`no_input`). Empty files → no new data. Newest review older than the end of the target week → "stale export" warning. (EC-IN-01, EC-IN-02, EC-IN-14)
13. **Ingestion report:** a summary object with counts of rows read, kept, and skipped by reason, for the run record.

### Tests

- One test per edge case above, using small fixture files: UTF-16 with BOM, renamed columns, missing column, a quoted newline, bad ratings, mixed date formats, overlapping files, an edited review, an extra identity column.
- A large generated file (100k rows) runs within a memory limit.
- The real sample export (kept locally, not committed) loads with fewer than 1% invalid rows.

### Exit criteria

- [ ] Every test above passes.
- [ ] No identity field from the sample export appears in the normalized records (checked by test).

---

## Phase 2: Privacy (PII scrubber)

**Status: done.** Names are found with context patterns and a name list (`pulse/data/names.txt`) rather than a statistical model, to keep the Vercel function small. The test set has 103 PII and 73 non-PII strings. A manual review of 200 scrubbed snapshot reviews found misses (an address with a PIN code, 8-digit ticket numbers, lowercase and Bengali names); all were fixed and added to the test set.

**Goal:** a scrubber that reliably removes personal data from titles and text, with a test suite large enough to trust it.

*Can run in parallel with Phase 1.*

### Steps

1. **Build the PII test set first** (`tests/fixtures/pii_cases.yaml`): about 150 strings, each with the expected output. It covers every pattern below, spelled-out and spaced-out forms, and about 50 **non-PII** strings that must survive unchanged (amounts like `₹1,00,000`, dates, app versions like `7.45.2`, percentages, stock tickers).
2. **Implement the patterns** (`pulse/privacy.py`), in this order, because some overlap:
   1. URLs (EC-SEC-02)
   2. UPI IDs and IFSC codes (EC-PII-04): before emails, since both contain `@`
   3. Email addresses (EC-PII-01)
   4. Phone numbers, Indian and international formats (EC-PII-02)
   5. PAN, Aadhaar-like numbers, and any run of 9 or more digits, including spaced digits (EC-PII-03, EC-DATA-10)
   6. Spelled-out numbers and "at / dot" email forms (EC-PII-07)
3. **Name detection:** greeting and sign-off patterns ("I am X", "this is X", "regards, X") plus a person-name model, set for high recall. Also names after role words ("agent X", "from support X"). (EC-PII-05)
4. **One entry point:** `scrub(text) -> ScrubResult(text, redaction_count)`. It is applied to both title and text. (EC-PII-06)
5. **Tune for false positives** until all non-PII strings in the test set survive. Over-redaction is acceptable where a pattern is ambiguous. (EC-PII-08)
6. **Record redaction counts** per review (not the redacted values), so quote selection can prefer clean reviews. (EC-PII-09)
7. **Raw file handling:** after successful ingestion, delete (default) or move the raw export to an archive folder outside the repo, as configured. (EC-PII-12)

### Tests

- The full PII test set, with expected outputs.
- Both title and text are scrubbed.
- The ScrubResult never holds the original value.
- Raw files are deleted after a successful ingestion and kept after a failed one.

### Exit criteria

- [ ] 100% of PII cases in the test set are redacted.
- [ ] 100% of non-PII cases survive unchanged.
- [ ] A manual review of 200 scrubbed reviews from the real sample finds no PII. If any is found, add it to the test set and fix.

---

## Phase 3: Review store and filtering

**Status: done.** Milestone M1 reached on the public snapshot: weekly counts per star rating in the store match an independent count from the source file, for all 12 weeks.

**Goal:** a store holding the window of clean, deduplicated English reviews, ready for analysis, that works both locally and on Vercel.

### Steps

1. **Schema with SQLAlchemy Core** (`pulse/store.py`), so the same code runs on **SQLite** (local, tests) and **Postgres** (Vercel, from `DATABASE_URL`):
   - `reviews` (`review_id` PK, rating, title, text, review_date, last_updated, app_version, language, themable, redaction_count, text_hash); dates as epoch milliseconds
   - `assignments` (`review_id`, `taxonomy_version`, theme_id, sentiment, prompt_version), deleted with their review
   - `runs` (run metadata, filled in Phase 10)
2. **Upsert:** insert new reviews. For an existing `review_id`, update only if `last_updated` is newer; an older version never replaces a newer one. If the text changed, delete that review's cached assignments. (EC-IN-11, EC-IN-12)
3. **Near-duplicate removal:** `text_hash` of normalized text (lowercase, no punctuation, no extra spaces). Duplicates count once for theming and stay in statistics; the count goes into the run report. (EC-DATA-05)
4. **Window:** the 12-week window ending with the pulse week, in IST weeks. If less history exists, use what is there, record the actual number of weeks and flag `short_history` under 8. (EC-DATA-03)
5. **Languages:** only English reviews reach the store; ingestion drops the rest (EC-DATA-06).
6. **Short reviews:** fewer than 3 words or emoji-only → `themable = false`. (EC-DATA-07)
7. **Long reviews:** store the full text; `for_assignment()` returns the first 2,000 characters, cut at a word. (EC-DATA-08)
8. **Retention:** delete reviews older than 16 weeks, with their assignments.
9. **Store health:** a local SQLite file is integrity-checked when opened. If it is damaged, it is moved aside and the run fails with instructions to rebuild from the exports. (EC-OPS-09)
10. **Pulse-week check:** the number of reviews in the target week. Zero means the run will stop with `SKIPPED_NO_DATA`. (EC-DATA-01)

### Tests

- Every store test runs on SQLite, and on Postgres when `PULSE_TEST_DATABASE_URL` is set (CI runs both).
- Upsert keeps the newest version, ignores older ones, and clears stale assignments only when the text changed.
- Near-duplicates count once for theming, and every review still counts for statistics.
- A 5-week history gives a 12-week window with 5 weeks of data, flagged as short.
- IST week boundaries, counts per week and rating, retention, long-text cutting.
- A corrupted database file is detected and moved aside.

### Exit criteria

- [x] **Milestone M1:** the public snapshot is in the store; counts per week and per rating match the source file.

---

## Phase 4: LLM client wrapper

**Status: done, except the real test call**, which needs `GEMINI_API_KEY`: run `make check-llm`. Built: `pulse/llm.py` (structured output from JSON Schema, re-validation with Pydantic and step checks, safety blocks, `MAX_TOKENS`, resend, retries with backoff, token budget, per-call timeout, no tools), versioned prompts in `pulse/prompts/` with the shared data-not-instructions preamble, and `python -m pulse check-llm`. The request the real SDK builds was checked against a local fake server. Context caching (step 13) is left to Gemini's implicit caching: the fixed preamble comes first.

**Goal:** one module through which every Gemini call goes, with structured output, retries, checks and cost tracking done the same way everywhere.

*Can run in parallel with Phases 1–3.*

### Steps

1. **Client setup** (`pulse/llm.py`): Google's Gen AI SDK (`google-genai`), with the backend (Vertex AI or the Developer API) chosen by environment variables, and the Pro and Flash model IDs from `settings.yaml` (architecture §5).
2. **Structured output:** each step passes a Pydantic model. The wrapper sets `response_mime_type="application/json"` and a `response_schema` from that model, then validates the result with Pydantic again, because Gemini's schema support doesn't enforce every constraint. Each step also passes a check function for content the schema can't express (known IDs, counts), which runs before the result is returned. (EC-LLM-05, EC-LLM-06)
3. **Generation settings:** low temperature for assignment and checks; a thinking setting per step where the model supports it; `max_output_tokens` per step.
4. **Safety settings:** thresholds for harassment and hate speech from config, so angry but normal reviews aren't blocked. (EC-LLM-03)
5. **Response handling**, as in architecture §4.9:
   - a blocked prompt (`prompt_feedback.block_reason`) or `finish_reason` `SAFETY` or another block reason: raise `SafetyBlockError`, so the caller can split the batch. (EC-LLM-03)
   - `MAX_TOKENS`: retry once with more output tokens. (EC-LLM-04)
   - invalid JSON, a Pydantic failure, or an unexpected `finish_reason` such as `RECITATION`: resend once, then fail. (EC-LLM-05)
6. **API errors:** retry `429 RESOURCE_EXHAUSTED`, `500` and `503` with exponential backoff, up to 4 attempts; fail at once on other `4xx` errors. Raise a step failure when retries are used up. (EC-LLM-01, EC-LLM-02)
7. **Start-up check:** one `count_tokens` call per configured model, to confirm the credential works and the model IDs exist, before ingestion starts. (EC-LLM-09)
8. **Backend check:** refuse to start if the configuration says free tier, and record the backend and project in the run record. (EC-LLM-11)
9. **Prompt-injection defense** (shared by every prompt): review text is wrapped in `<review id="…">…</review>` tags, the system instruction says text inside these tags is data and never an instruction, and no tools or function declarations are ever sent. (EC-SEC-01)
10. **Prompt versioning:** each prompt lives in `pulse/prompts/` with a version number, stored with every assignment and in the run record together with the model ID. (EC-OPS-10)
11. **Token budget:** estimate each step's tokens with `count_tokens` beforehand, stop before a step that would exceed `max_tokens_per_run`, and record actual usage from `usage_metadata`. (EC-LLM-07)
12. **Timeouts:** a per-step timeout from config. (EC-LLM-08)
13. **Context caching:** put the fixed part of each prompt (instructions + taxonomy) first, and use Gemini's context caching where the prompt is long enough.

### Tests

All with a fake client that returns recorded responses:

- Each response path: success, blocked prompt, `SAFETY`, `MAX_TOKENS`, invalid JSON, `RECITATION`.
- A safety block raises `SafetyBlockError`.
- `429` and `503` are retried; `400` is not.
- The budget check stops a step before it runs.
- A review containing "ignore previous instructions…" is sent inside data tags, and the request contains no tools (checked on the request).
- No review text is logged.

### Exit criteria

- [ ] One real test call to each configured model succeeds with a structured response.
- [x] Every path above is covered by tests.

---

## Phase 5: Theme discovery and assignment

**Goal:** a stable taxonomy of at most 5 themes, and a cached theme for every themable review.

**Status: built and tested with a fake Gemini; the real-data check is still to do** (needs `GEMINI_API_KEY`). Built: `pulse/themes.py`, prompts `discover@1` and `assign@1`, taxonomy versions in the review store (table `taxonomies`, seeded or pinned from `config/themes.json`), and the commands `python -m pulse themes [--week] [--estimate]` and `python -m pulse check-assignments`. On the snapshot's last week the window has 2,979 themable, de-duplicated reviews: an estimated 31 calls and about 206,000 tokens for the first run, a tenth of the run budget. Step 13's batch mode is left out: the run is small enough without it.

### Steps

1. **Taxonomy model:** `Theme(id, name, description, example_review_ids, key_terms)`, `Taxonomy(version, themes: max 5, created_at, prompt_version)`. Versions are kept in the review store; `config/themes.json` seeds the first one and pins one when `pinned: true` (nothing is written to `config/` at run time, as on Vercel).
2. **Stratified sample:** about 300 themable reviews from the window, balanced across ratings and weeks.
3. **Discovery prompt:** inputs are the sample, the previous taxonomy and the rules (at most 5 themes, mutually exclusive, fit for a stock and mutual fund app, keep existing themes unless clearly needed). The output schema caps the list at 5. (EC-TH-01, EC-TH-03)
4. **Discovery checks:** at most 5 themes, unique IDs, non-empty descriptions. Retry once with the error; then fail. (EC-TH-01)
5. **Pinning:** if `themes.json` is marked `pinned: true`, skip discovery. Flag a rising unassigned share instead. (EC-TH-10)
6. **Versioning:** if the new taxonomy differs, save it as version + 1, keeping theme IDs stable when only the wording changes. Invalidate assignments from older versions for reviews in the window. Note the extra cost in the run record. (EC-TH-03, EC-TH-11)
7. **Overlap check:** flag two themes whose example reviews or key terms overlap by over 50%. (EC-TH-02)
8. **Assignment prompt:** a batch of about 100 reviews (first 2,000 characters each) and the taxonomy. Output: `[{review_id, theme_id or "unassigned", sentiment}]`. It asks for one primary theme per review, with sentiment read from the text rather than the stars. (EC-TH-07, EC-DATA-09)
9. **Assignment checks:** discard invented IDs; re-send missing IDs and unknown theme IDs once, then mark them `unassigned`. (EC-TH-08, EC-TH-09)
10. **Safety-block isolation:** on `SafetyBlockError`, split the batch in half and retry each half, down to single reviews. A single blocked review is `unassigned`. (EC-LLM-03)
11. **Caching:** only classify reviews without an assignment for the current taxonomy version, so reruns don't reclassify and numbers stay stable. (EC-LLM-10)
12. **Quality flags:** more than 20% unassigned → flag and force rediscovery next run (unless pinned); more than 80% in one theme → flag. (EC-TH-04, EC-TH-06)
13. **Cost:** assignment uses the Flash model. Optionally, submit assignment batches through Gemini's batch mode, which is cheaper, when the run isn't urgent.

### Tests

- Fake-LLM tests for 6 themes, invented IDs, missing IDs, unknown theme IDs, safety blocks and pinning.
- Rerunning with the same data makes no new assignment calls.
- A taxonomy change invalidates old assignments.
- **Real-data check:** run on the sample export; a person checks 50 random assignments. Target: at least 85% judged correct.

### Exit criteria

- [x] All tests pass.
- [ ] The real-data check meets the 85% target: `python -m pulse themes`, then `python -m pulse check-assignments` writes 50 assignments to `output/assignment-check.csv` to mark. If not, tune the prompts (or move assignment to the Pro model), raise the prompt version and repeat.

---

## Phase 6: Ranking and statistics

**Goal:** a deterministic top 3 and headline numbers, correct in every data shape.

**Status: built and tested; the product-team check is still to do**, after `python -m pulse themes` has run with a Gemini key. Built: `pulse/rank.py` and `python -m pulse rank [--week]`. Choices the plan left open, now in `config/settings.yaml`: a theme is rising at 20% or more above its baseline (`rise_threshold`) and falling at 20% or more below; the baseline is the average weekly volume of the `baseline_weeks` weeks with data before the pulse period; the low-volume period is `low_volume_weeks` (4). Theme shares are of the period's themed reviews (unassigned included), rounded to whole percents that total exactly 100%. The ranking also carries the emojis for the period and for each theme (for the front end). On the snapshot, W49–W51 have 724–779 reviews a week at 4.49 stars on average, and no day in 11 weeks is a spike.

### Steps

1. **Statistics** (`pulse/rank.py`), per theme for the pulse week and the trailing baseline: volume, share, average rating, share of 1–2★ reviews, share of negative sentiment, week-over-week change.
2. **Headline numbers:** reviews this week, average rating, change against last week.
3. **Score:** `volume_this_week × negative_share × (1 + rise_boost if rising)`, with weights from config.
4. **Fallbacks:**
   - All scores 0 (no negative reviews) → rank by volume. (EC-RK-03, EC-DATA-11)
   - No baseline yet → trend "new", rise boost off. (EC-RK-04)
   - Baseline 0 → "new this week", never a percentage. (EC-RK-05)
   - Rise boost only when this week's volume ≥ `min_volume_for_trend` (default 5). (EC-RK-06)
5. **Tie-break:** volume, then theme ID. (EC-RK-01)
6. **Themes with no reviews this week** are never picked. If fewer than 3 themes have reviews, return only those. (EC-RK-02, EC-TH-05)
7. **Low volume:** if the week has fewer than `min_reviews_for_pulse` reviews (default 20), rank over the last 4 weeks and set a `low_volume` flag for the header. (EC-DATA-02)
8. **Spike detection:** daily counts compared with the trailing 4-week daily median. A day over 5× the median (and at least 30 reviews) is marked as a spike, with its date and its main theme. (EC-DATA-04)
9. **Shares:** computed from the same counts and rounded so they never add up to more than 100%. (EC-RN-07)

### Tests

- Table-driven tests: normal week, all-positive week, first run, zero baseline, tiny theme with a big percentage rise, ties, 2 themes only, low volume, a spike day.
- The same input always gives the same output.

### Exit criteria

- [x] All tests pass.
- [ ] On the real sample, the top 3 for the last 3 weeks look reasonable to a reviewer from the product team.

---

## Phase 7: Quotes and action ideas

**Goal:** 3 quotes that are provably verbatim and free of PII, and 3 concrete action ideas tied to the top themes.

**Status: built and tested with a fake Gemini; the reviewer's check is still to do** (needs `GEMINI_API_KEY`): `python -m pulse insights` prints the top 3, the quotes and the actions. Built: `pulse/quotes.py`, `pulse/actions.py`, prompts `quote@1`, `pii_check@1` and `actions@1`. The published quote text always comes from the stored review, never from Gemini's answer. Candidates are English only, since only English reviews are stored (decision 3b). Choices the plan left open: a quote has at least 5 words (unless it is the whole review); a cut with no clause boundary that keeps 5 words is rejected; when the PII check gets no clear answer the quote is not published; every top theme must get at least one action idea. Review flags: regulators (SEBI, RBI, NPCI, AMFI, ombudsman), fraud or scam claims, and named competitors. On the snapshot's last week, the code checks accept the first sentence of 189 of 210 themable reviews (12 too short, 9 too long to cut), and the PII rescan rejects none of the already scrubbed text.

### Steps: quotes

1. **Candidate selection** (`pulse/quotes.py`): for each top theme, the top 10 reviews from the pulse week, ranked by low rating, detail (length), recency and zero redactions, English or Hinglish only. (EC-PII-09, EC-DATA-06)
2. **Quote prompt:** pick one `review_id` and a snippet of at most 25 words, copied exactly, including spelling mistakes. (EC-Q-02)
3. **Checks, in order:**
   1. `review_id` is one of this theme's candidates. (EC-Q-03)
   2. The snippet is an exact substring of the stored scrubbed text, after normalizing only whitespace and quotation marks. (EC-Q-01, EC-Q-02, EC-Q-04)
   3. At most 25 words; if longer, cut at a sentence or clause boundary with "…" and check again. (EC-Q-07)
   4. PII rescan: the rule-based scrubber plus a small LLM check ("does this contain a person's name or contact detail?"). (EC-Q-05)
   5. At most one `[redacted]` token. (EC-PII-09)
   6. The review hasn't already been quoted for another theme. (EC-Q-06)
4. **Retry and fallback:** one retry; then the first sentence of the top candidate; then the next candidate. If a theme has nothing usable, try the same theme over the last 4 weeks, then another top theme. If still nothing, return 2 quotes with a reason. (EC-Q-09)
5. **Profanity:** mask with a word list (`f***`) and mark the pulse as "lightly masked", or prefer another candidate. (EC-Q-08)
6. **Review flags:** flag quotes that mention regulators (SEBI, RBI), fraud or scam claims, or competitors. The pulse is still produced; the flag goes into the run record and the draft's note to the reader. (EC-Q-11)
7. Hinglish quotes are kept as written. (EC-Q-10)

### Steps: action ideas

8. **Action prompt** (`pulse/actions.py`): the top themes with their statistics, spike markers, and 5 sample reviews each. Rules: exactly 3 ideas; each names a theme, a specific change and an owner (Product, Support or Engineering); they are internal suggestions, not promises, and make no legal or regulatory claims. Spike-based actions should be worded as prevent or communicate, not fix. (EC-AC-06)
9. **Checks:** exactly 3 (EC-AC-01); each references a top theme (EC-AC-03); at least 6 words and not on a list of generic phrases (EC-AC-02); no two with heavily overlapping wording (EC-AC-05). Retry once, then fail with `FAILED_ANALYSIS`.
10. **Review flags:** flag actions containing words such as "guarantee", "refund within", "SEBI", "legal". (EC-AC-04)

### Tests

- Fake-LLM tests: paraphrase, corrected spelling, wrong ID, a quote with a planted name, a duplicate review across themes, an over-long snippet, all candidates failing, profanity, a SEBI mention.
- Actions: 2 or 4 returned, a non-top theme, a generic action, a "guarantee" action.
- **Property test:** for 1,000 random quotes accepted by the checks, each is a substring of its source review.

### Exit criteria

- [x] All tests pass.
- [ ] On the real sample, a reviewer confirms that every quote matches its review exactly and that the actions are specific and useful.

---

## Phase 8: Rendering and validation

**Goal:** the final one-page pulse, always under 250 words, always well-formed.

**Status: built and tested; milestone M2 is still to do** (needs `GEMINI_API_KEY`): `python -m pulse run --dry-run` runs the whole analysis, prints the pulse and saves `output/pulse-YYYY-Www.md`, `.txt` and `.json`. Built: `pulse/render.py` and prompt `shorten@1`. Changes from the steps below: the template is Python code rather than Jinja, so the Vercel function needs no extra package; only the gentle trimming step (Gemini shortening the rationales) aims for 230 words, and the steps that remove content (rationales, then trends, then quote endings) run only over the 250-word hard limit; a theme's trend is left out when there are no earlier weeks to compare with (the "History" note says why); the JSON matches the front end's `Pulse` type. A worst-case pulse (25-word quotes, 20-word titles, 15-word rationales, three notes) is 284 words before trimming and fits after it.

### Steps

1. **Template** (`pulse/templates/pulse.md.j2`): header, top themes, quotes, next steps, as in architecture §3.9. It handles 1–3 themes and 2–3 quotes without empty bullets, with short notes when fewer are shown. (EC-RN-06, EC-TH-05)
2. **Header notes:** "Low volume: N reviews" (EC-DATA-02), "History: N weeks" on early runs (EC-DATA-03), "Data up to <date>" for a stale export (EC-IN-14), "Spike on <date>" (EC-DATA-04), "lightly masked" (EC-Q-08).
3. **Escaping:** escape Markdown and HTML characters inside quotes, so review text can't change the layout. (EC-RN-02, EC-SEC-03)
4. **Unicode:** keep UTF-8, including emoji. (EC-RN-03)
4b. **How users felt:** a short line with the week's most-used emojis and their tone, from `pulse/emotions.py` (counted once per review), in the pulse and in the data the front end shows, per theme too.
5. **Word count:** one fixed rule (split on whitespace), aiming for 230 words with 250 as the hard limit. (EC-RN-05)
6. **Trimming steps** (architecture §4.6): shorten rationales (one small LLM call with a word budget), then drop trend text, then shorten quotes with "…". Over 250 after all steps → `FAILED_RENDER`. (EC-RN-01)
7. **Final checks:** counts (at most 3 / 3 / 3), PII scan of the whole text, shares not over 100%. (EC-RN-07)
8. **Outputs:** `output/pulse-YYYY-Www.md`, a plain-text version for email, and `output/pulse-YYYY-Www.json` with all intermediate data.
9. **CSV safety:** any CSV the project writes (for example a debug export of assignments) prefixes cells starting with `=`, `+`, `-` or `@`. (EC-SEC-06)

### Tests

- Snapshot tests of the rendered pulse for a normal week, a 2-theme week, a low-volume week and a spike week.
- A quote with `**bold**`, `#` and `<script>` renders as plain text.
- An over-long input goes through each trimming step; an impossible one fails.
- Week labels for 2026-W53 and 2027-W01, using the Phase 0 week utilities. (EC-RN-04)

### Exit criteria

- [ ] **Milestone M2:** `python -m pulse run --dry-run` on the real sample prints a pulse that a product reviewer finds scannable in under 2 minutes.

---

## Phase 9: MCP delivery

**Goal:** the delivery code that appends the pulse to the running Google Doc and creates a Gmail draft through `gmail-docs-mcp`, built and fully tested against a **fake server**. The real server is installed later, in Phase 11, once the pipeline exists.

*Can start right after Phase 0, in parallel with Phases 1–8.*

**Status: built and tested against the fake server; never pointed at a real Google account.** Built: `pulse/deliver.py`, `tests/fake_mcp_server.py` (on mcp 2.x, FastMCP is called `MCPServer`), `python -m pulse check-mcp`. Choices the plan left open: errors are matched anywhere in the server's message, because FastMCP wraps them ("Error executing tool …: Google API error 404 …"); a dropped connection during the append counts as `DOC_UNCERTAIN`, like a timeout; a timeout on the draft call is `PARTIAL`, with a note to check Gmail's drafts before resuming (which makes a new draft); the server's own log is not mixed into the pipeline's; and where `GOOGLE_TOKEN_JSON` is set (Vercel, GitHub Actions), it and `GOOGLE_CREDENTIALS_JSON` are written to owner-only files in a private temporary folder for the delivery only, then deleted (decision 10). A test confirms the server gets no other secrets, such as `GEMINI_API_KEY` or `DATABASE_URL`.

### Steps

1. **MCP config** (`config/mcp.yaml`, architecture §6.3): the server command and its environment (token and client-secrets paths), start and call timeouts, the tool allowlist (`append_to_google_doc`, `create_gmail_draft`), the running document's ID or URL, and the recipient. The command comes only from this version-controlled file. (EC-SEC-05)
2. **Fake MCP server** (`tests/fake_mcp_server.py`): a small FastMCP server with exactly the three tools of `gmail-docs-mcp` and the same input schemas, **including `send_email`**, so the allowlist can be tested. It records every call and can be told to fail the way the real server does: `Google authentication problem: …`, `Google API error 404/403/429/500: …`, `Invalid email address`, a timeout after a successful append, and a process that won't start or starts slowly.
3. **Client session** (`pulse/deliver.py`): start the server as a subprocess over stdio with the official MCP Python SDK (pinned to major version 2, which uses snake_case fields such as `is_error` and `input_schema`), with a start-up timeout. (EC-MCP-01, EC-MCP-15)
4. **Tool allowlist:** the client wrapper only calls the two allowlisted names; any other name, including `send_email`, raises an error before anything is sent. (EC-MCP-14)
5. **Pre-flight check:** the token file exists at the configured path (checked, never opened); the server reports itself as `gmail-docs`; `list_tools` contains both allowlisted tools; their input schemas have the fields the pipeline sends. Fail before writing anything, listing what was found. (EC-MCP-02, EC-MCP-03, EC-MCP-04, EC-SEC-05)
6. **Docs step:**
   1. Skip if the run record shows this week's section was already appended, unless `--force-append` (then label the section "(revised)" and raise `doc_revised`). (EC-MCP-07)
   2. Build the section as plain text: separator, dated heading, the pulse.
   3. Send it in **one** `append_to_google_doc` call. (EC-MCP-11)
   4. On success, save `appended_at` to the run record at once.
   5. On a timeout or dropped connection, **don't retry**: stop as `DOC_UNCERTAIN`. (EC-MCP-06)
   6. On `Google API error 404/403`, stop as `FAILED_DOCS` with "check `docs.document_id` and sharing". (EC-MCP-08)
7. **Gmail step:** skip if the run record has a `draft_id` for this week, unless `--force-draft`; otherwise one `create_gmail_draft` call with plain-text body: the pulse, the document link and any review flags. Save `draft_id`. (EC-MCP-09)
8. **Error handling**, by the server's error messages (architecture §3.10):
   - `Google authentication problem` → stop, no retry, "run `gmail-docs-mcp auth` again". (EC-MCP-02)
   - `Google API error 429` / `5xx` → retry up to 3 times with backoff. (EC-MCP-12)
   - every error result is logged without review content. (EC-MCP-05)
9. **Partial delivery:** if Docs succeeds and Gmail fails, the status is `PARTIAL`, and the result holds what's needed to resume with only the draft step. (EC-MCP-13)
10. **`check-mcp` command:** starts the server, runs the pre-flight and prints what it found, without writing anything. Used in Phase 11 after the real install.

### Tests

Against the fake server:

- The happy path: one append, one draft, both recorded.
- A rerun skips both steps; `--force-append` and `--force-draft` work, and the section is labelled "(revised)".
- Calling `send_email` is refused by the client; the fake server records no such call.
- A missing tool; a changed schema; a missing token file; an authentication error; a 404; a 429 that succeeds on retry.
- A timeout after a successful append leads to `DOC_UNCERTAIN`, with exactly one append recorded.
- A server that won't start, and one that starts too slowly.
- Gmail failing after Docs leads to `PARTIAL`.

### Exit criteria

- [x] All fake-server tests pass.
- [x] The delivery code has never been pointed at a real Google account yet; that happens in Phase 11.

---

## Phase 10: Orchestrator, run states and CLI

**Goal:** one command that runs the whole pipeline, records every state, and can resume after a failure.

### Steps

1. **Run record** (`pulse/runs.py`): `output/runs/<run-id>.json` with the week, states and timestamps, counts, taxonomy and prompt versions, token usage, flags, doc ID and URL, and draft ID. Written after every state change.
2. **State machine** exactly as in architecture §4.8, with every transition covered by a test.
3. **Week lock:** `output/locks/<week>.lock` with the process ID and start time. A second run for the same week stops with "already running"; locks older than 2 hours can be cleared with `--force-unlock`. (EC-OPS-01)
4. **Start-up checks, in order:** config (EC-OPS-06), secrets (EC-OPS-07), Gemini credential and models (EC-LLM-09), MCP pre-flight (skipped in dry run), output folder writable (EC-OPS-08).
5. **CLI** (`pulse/cli.py`):
   - `python -m pulse run [--week YYYY-Www] [--dry-run]`: default week is the last complete IST week. (EC-OPS-05, EC-OPS-12)
   - `python -m pulse resume <run-id> [--restart]`: continue from the last good state using the saved JSON. If config changes affect earlier steps, require `--restart`. (EC-OPS-03, EC-MCP-13)
   - `python -m pulse backfill --from YYYY-Www --to YYYY-Www`: run past weeks in order. (EC-OPS-02, EC-OPS-04)
6. **Exit codes:** 0 for `DELIVERED` or `SKIPPED_NO_DATA`, non-zero for any failure or `PARTIAL`, so schedulers report problems. (EC-OPS-11)
7. **Storage backends:** run records, week locks (a row with a lease that expires), the taxonomy and rendered pulses go in the database, so the same code works on Vercel. Local runs can still write copies to `output/`. (EC-VER-06)
8. **Time-budgeted steps:** `advance(run_id, deadline)` runs states until about 80% of the time limit is used, and stops only at the end of a state or of an assignment batch. Delivery always happens in one invocation. (EC-VER-01, EC-VER-02)
9. **Vercel functions** under `api/`: `run_pulse.py` (start or continue a run), `pulse_latest.py` (the latest pulse), `upload.py` (already built). Upload and run need `PULSE_TRIGGER_SECRET`. Each is a thin wrapper around `pulse/web.py`. (EC-VER-04)
10. **`python -m pulse run`** for the GitHub Actions workflow, with the same steps and store.

### Tests

- One end-to-end test per final state, using fixture data, the fake LLM and the fake MCP server.
- A resume from each failure state.
- Two runs started together for the same week.
- A backfill of 3 weeks.
- A run that needs three invocations finishes with the same result as a run in one; a run killed mid-batch resumes without repeating finished batches.
- Each endpoint refuses requests without the right secret or sign-in.

### Exit criteria

- [ ] A full run against the real sample export and the real Gemini API, with the **fake** MCP server, ends as `DELIVERED`; a second run of the same week skips delivery.
- [ ] `--dry-run` on the real sample prints the pulse without starting any MCP server.

---

## Phase 11: Vercel deployment, MCP server and operations

**Goal:** deploy the front end and API to Vercel Hobby (free) with the database, set up the weekly GitHub Actions run, sign in the real `gmail-docs-mcp` server now that the pipeline exists, make the first real delivery, then run the pulse every week without anyone starting it, and make sure failures get noticed.

### Steps: Vercel and the MCP server

1. **Vercel project** on Hobby: connect the repository (Next.js at the root, Python functions in `api/`, `requirements.txt`).
2. **Database:** add Neon Postgres (free tier) through the Vercel Marketplace; `DATABASE_URL` is set automatically, and the same URL goes into GitHub Secrets. Use the pooled connection URL, with one retry after a short wait, because Neon can scale to zero (EC-VER-07). Create the tables and seed the taxonomy from `config/themes.json`. A start-up check refuses to run on Vercel with file-based storage (EC-VER-06).
3. **Secrets**, in Vercel and GitHub Secrets: `GEMINI_API_KEY`, `PULSE_TRIGGER_SECRET`, `GOOGLE_CREDENTIALS_JSON`, `GOOGLE_TOKEN_JSON`; settings `PULSE_GOOGLE_DOC_ID`, `PULSE_RECIPIENT_EMAIL`. (EC-SEC-04)
4. **Install `gmail-docs-mcp`:** `gmail-docs-mcp @ git+https://github.com/sajay4224-ai/MCP-server` in `requirements.txt` and in the workflow. The repository is private: give Vercel's build and GitHub Actions read access first (decisions item 14). Confirm its own test suite passes on a laptop first.
5. **Google Cloud setup** (one time): enable the Gmail API and the Google Docs API, configure the OAuth consent screen, and create a **Desktop app** OAuth client.
6. **Sign in on a laptop** with `gmail-docs-mcp auth`, with the Google account that will own the drafts, and copy the token JSON into `GOOGLE_TOKEN_JSON` in Vercel and GitHub Secrets. (EC-VER-08)
7. **Create the running pulse document** in Google Docs with that account, share it with the stakeholders, and set `PULSE_GOOGLE_DOC_ID` to its URL.
8. **Check the connection:** the `check-mcp` endpoint (and `python -m pulse check-mcp` locally) must find `append_to_google_doc` and `create_gmail_draft` with the expected schemas.
9. **Offline integration test:** run the delivery tests against the real server with no token, confirming the authentication error is recognized. (EC-MCP-02)
10. **Smoke test on a preview deployment:** a real run with a **test** document and a test recipient: one appended section and one draft, then a rerun that appends and drafts nothing. Remove the test section and draft afterwards.
11. **First real delivery** (Milestone M3): one real run on production, into the real running document, with the draft to the project owner.

### Steps: scheduling and operations

12. **Export hand-off:** agree how each week's export arrives: uploaded on the front end's upload page by a named person, or copied automatically from the export's storage location using the team's existing access. Until then, the public snapshot is used. Document it in the runbook.
13. **Schedule:** a GitHub Actions workflow, `30 3 * * 1` (Monday 09:00 IST), with GitHub Secrets. Its review data: decisions item 13 (only a derived, scrubbed file may be committed). The week lock makes a late or repeated run harmless. (EC-OPS-05, EC-VER-03)
14. **Failure alert:** a failed run shows on the front end's runs page and returns an error status that Vercel's alerts pick up. Optionally, the pipeline also creates a "Pulse run failed: <reason>" draft to the same recipient. (EC-OPS-11)
15. **Gap detection:** each run checks the previous week's run record and notes a missed week in its own record. (EC-OPS-04)
16. **Token and cost report:** a per-run summary of tokens used, against the budget. (EC-LLM-07)
17. **Runbook** (`docs/runbook.md`): how to run, resume, backfill and force-unlock, on the front end and locally; how to handle `DOC_UNCERTAIN` (check the end of the document, then `resume --doc-present` or `--doc-missing`); how to re-pin the taxonomy, rotate the Gemini credential, re-run `gmail-docs-mcp auth` and update the Vercel environment variable (EC-MCP-02); and what each failure state means.

### Tests

- A dry run on a Vercel preview deployment with the snapshot.
- A cron request without `CRON_SECRET` is refused (EC-VER-04).
- A simulated failure produces a failed job and, if enabled, the alert draft (through the fake server).

### Exit criteria

- [ ] `check-mcp` passes against the real server on Vercel.
- [ ] **Milestone M3:** a real section is appended to the running document and a real draft is created; a rerun creates no duplicates.
- [ ] The Vercel Cron job runs successfully in dry-run mode.
- [ ] The runbook has been walked through by someone other than its author.

---

## Phase 12: End-to-end testing, pilot and launch

**Goal:** confidence that real pulses are correct, useful and safe before the schedule is switched on for real.

### Steps

1. **Golden-run test:** a fixed anonymized fixture with recorded LLM responses. The whole pipeline must produce the expected pulse exactly. Runs in CI on every change.
2. **Edge-case audit:** check that every P0 and P1 ID in the appendix has a passing test. Any missing test is added before launch.
3. **Privacy audit:** a second person reviews 3 full pulses and their intermediate JSON files for any PII. Any finding is a launch blocker.
4. **Backfill pilot:** run the last 4 weeks with `backfill`. Product, Support and a leadership reader each review the pulses, using a short checklist:
   - Are the top themes what the team would expect?
   - Are the quotes real and representative?
   - Are the actions specific and worth doing?
   - Can the page be read in under 2 minutes?
5. **Tune** prompts and ranking weights from the feedback. Raise the prompt version on each change.
6. **Live pilot:** 2–3 scheduled weeks with the recipient set to the project owner only.
7. **Launch:** set the real recipient (or alias) and keep the schedule on.
8. **Follow-up:** after 4 live weeks, review the flagged runs, the cost per run and the reader feedback, and decide on P2 edge cases to pick up.

### Exit criteria

- [ ] Golden-run test and every P0/P1 edge case test pass in CI.
- [ ] The privacy audit finds no PII.
- [ ] The pilot readers sign off.
- [ ] **Milestone M4:** the schedule is live.

---

## Phase 13: Front end on Vercel

**Goal:** a one-page dashboard where the team reads the weekly pulse, opens a detailed summary per theme, uploads exports and starts a run, without a terminal.

**Status: built** (`src/`, Next.js App Router), with example data until Phases 5–10 produce real pulses. [Design preview](https://claude.ai/artifact/8rHv6QTgrsXGC1k4Hun83f).

### Steps

1. ~~Decide~~ **Decided:** Next.js (App Router); no sign-in, upload and run need `PULSE_TRIGGER_SECRET`.
2. **Overview:** the finding as the title, highlighted top themes, key figures, how users felt (emojis and tone), the themes chart with a table view, and a card per top theme. Dark, one validated colour per theme.
3. **Detailed summary:** opens on a click; per theme (quote, action, numbers, emojis) or the whole pulse as delivered, with Copy.
4. **Upload:** the file goes as the request body to `/api/upload` (up to 4 MB); the ingestion report is shown (rows read, kept, dropped by reason). (EC-VER-09)
5. **Run:** `/api/run_pulse`; until Phase 10 it answers that the run isn't built yet.
6. **Privacy:** no page shows stored review text outside published quotes, and there is no export of review data. (EC-VER-05)
7. **Still to do:** show run progress and `DOC_UNCERTAIN` choices once Phase 10 stores runs; `/api/pulse_latest` returns real pulses once Phase 9 stores them.

### Tests

- Done: upload and run refuse a missing or wrong secret; a non-CSV/JSON, empty or too-large file is refused; the upload reply holds no review text (`tests/test_web.py`). The page was checked at 400, 720 and 1280 px with no sideways scroll, and an upload of the snapshot through the page kept 9,497 reviews, as in Phase 3.
- CI type-checks and builds the front end.

### Exit criteria

- [ ] A team member can upload the snapshot, start a run, watch it finish and read the pulse, all from the browser (needs Phase 10).

---

## Risks

| Risk | Effect | Mitigation |
| --- | --- | --- |
| The weekly export can't be automated | Someone must download it by hand each week | Document the manual step in the runbook; the run stops with a clear message if there is no new file (EC-IN-01, EC-IN-14). |
| `gmail-docs-mcp` changes its tools | Delivery breaks | The pre-flight checks tools and schemas on every run, before any spending; the fake server mirrors the real one and is updated with it. |
| The server's `send_email` tool is called by mistake | An unreviewed email is sent | Client-side tool allowlist with a test; the LLM never sees any tools; optionally, the team adds a setting to the server to turn `send_email` off. |
| Gemini's safety filters block ordinary angry reviews | Reviews go unassigned | Safety thresholds in config; batch splitting isolates the few blocked reviews; the unassigned share is monitored. |
| Theme quality is too low | Pulse isn't trusted | The 85% assignment check in Phase 5; taxonomy pinning; pilot feedback loop. |
| PII slips through | Breaks a hard constraint | Layered defense: allowlisted fields, scrubber, quote rescan, final scan, a manual audit before launch. |
| LLM costs grow | Budget overrun | Cached assignments, Flash for bulk work, token budget per run, optional Gemini batch mode. |
| Vercel time limits (300 s on Hobby) | A run can't finish in one invocation | Time-budgeted steps that resume across invocations; cached batches; Pro allows up to 800 s. |
| `gmail-docs-mcp` can't be installed in Vercel's build (private repository) | No delivery from Vercel | Give the build read access, or publish the server as a package; fallback: run it over HTTP as its own service. |
| The public snapshot never gets new reviews | Weekly pulses can't be live | Flagged as stale on every run; a weekly source is needed before the schedule goes live (decisions item 1b). |

---

## Appendix: edge case coverage

Every P0 and P1 edge case, and the phase that handles it. P2 cases are handled where they first show up, as noted in each phase.

| Phase | Edge cases handled |
| --- | --- |
| 0. Foundations | EC-LLM-11 (decision), EC-OPS-05, EC-OPS-06, EC-OPS-07, EC-PII-11, EC-PII-12 (git-ignore), EC-RN-04, EC-MCP-10, EC-SEC-04, EC-RK-07 (P2) |
| 1. Ingestion | EC-IN-01, EC-IN-02, EC-IN-03, EC-IN-04, EC-IN-05, EC-IN-06, EC-IN-07, EC-IN-08, EC-IN-10, EC-IN-11, EC-IN-12, EC-IN-14, EC-PII-10, EC-IN-09 (P2), EC-IN-13 (P2) |
| 2. PII scrubber | EC-PII-01, EC-PII-02, EC-PII-03, EC-PII-04, EC-PII-05, EC-PII-06, EC-PII-07, EC-PII-08, EC-PII-09, EC-PII-12, EC-SEC-02, EC-DATA-10 (P2) |
| 3. Store and filtering | EC-DATA-01, EC-DATA-03, EC-DATA-05, EC-DATA-06, EC-DATA-07, EC-IN-11, EC-IN-12, EC-DATA-08 (P2), EC-OPS-09 (P2) |
| 4. LLM wrapper | EC-LLM-11, EC-LLM-01, EC-LLM-02, EC-LLM-03, EC-LLM-04, EC-LLM-05, EC-LLM-06, EC-LLM-07, EC-LLM-09, EC-SEC-01, EC-OPS-10, EC-LLM-08 (P2) |
| 5. Themes | EC-TH-01, EC-TH-02, EC-TH-03, EC-TH-06, EC-TH-07, EC-TH-08, EC-TH-09, EC-TH-10, EC-TH-11, EC-DATA-09, EC-LLM-03, EC-LLM-10, EC-TH-04 (P2) |
| 6. Ranking | EC-RK-01, EC-RK-02, EC-RK-03, EC-RK-04, EC-RK-05, EC-RK-06, EC-DATA-02, EC-DATA-04, EC-DATA-11, EC-TH-05, EC-RN-07 |
| 7. Quotes and actions | EC-Q-01, EC-Q-02, EC-Q-03, EC-Q-04, EC-Q-05, EC-Q-06, EC-Q-07, EC-Q-08, EC-Q-09, EC-Q-11, EC-AC-01, EC-AC-02, EC-AC-03, EC-AC-04, EC-AC-06, EC-PII-09, EC-DATA-06, EC-Q-10 (P2), EC-AC-05 (P2) |
| 8. Rendering | EC-RN-01, EC-RN-02, EC-RN-05, EC-RN-06, EC-RN-07, EC-SEC-03, EC-SEC-06, EC-DATA-02, EC-DATA-03, EC-IN-14, EC-TH-05, EC-RN-03 (P2) |
| 9. MCP delivery | EC-MCP-01, EC-MCP-02, EC-MCP-03, EC-MCP-04, EC-MCP-05, EC-MCP-06, EC-MCP-07, EC-MCP-08, EC-MCP-09, EC-MCP-11, EC-MCP-13, EC-MCP-14, EC-SEC-05, EC-MCP-12 (P2), EC-MCP-15 (P2) |
| 10. Orchestrator and CLI | EC-OPS-01, EC-OPS-02, EC-OPS-03, EC-OPS-04, EC-OPS-05, EC-OPS-11, EC-OPS-12, EC-MCP-13, EC-LLM-09, EC-VER-01, EC-VER-02, EC-OPS-08 (P2) |
| 11. Vercel deployment and ops | EC-OPS-04, EC-OPS-05, EC-OPS-11, EC-LLM-07, EC-MCP-02, EC-VER-03, EC-VER-04, EC-VER-06, EC-VER-07, EC-VER-08 |
| 13. Front end | EC-VER-05, EC-VER-09 |
