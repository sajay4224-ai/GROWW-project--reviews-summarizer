# Architecture: Groww Weekly Review Pulse

This document describes how the system in [problem-statement.md](problem-statement.md) is built. The system turns public Google Play reviews of the Groww app (`com.nextbillion.groww`) into a weekly one-page pulse, publishes it to Google Docs and creates a Gmail draft that links to it.

**Deployment:** the front end and the back end both run on **Vercel** (§12). The same Python pipeline also runs on a laptop for development, with a SQLite file in place of Postgres.

Edge case IDs such as `EC-PII-05` refer to [edge-case-scenarios.md](edge-case-scenarios.md). The build order is in [implementation-plan.md](implementation-plan.md).

## 1. Design principles

| Principle | What it means here |
| --- | --- |
| **Deterministic where possible, LLM where useful** | Plain code handles ingestion, filtering, PII scrubbing, counting, word limits and delivery. The LLM handles only what needs language understanding: naming themes, assigning reviews to them, choosing quotes and writing action ideas. |
| **MCP-first delivery** | Google Docs and Gmail are reached only through the team's own MCP server, [`gmail-docs-mcp`](https://github.com/sajay4224-ai/MCP-server), which the pipeline starts locally. The project holds no Google OAuth client and no Google REST code. |
| **Verify every LLM output** | Theme count, verbatim quotes, word count and PII are checked in code after each LLM step. A failed check triggers a retry or stops the run; it never ships silently. |
| **Privacy by construction** | Reviewer identity fields are dropped at ingestion, before any data is stored or sent to the LLM. |
| **Idempotent weekly runs** | Re-running the same week updates that week's document instead of creating duplicates. |
| **Fail closed** | When a check can't be passed, the run stops before publishing. A missing quote or a short week is shown honestly in the pulse; a broken one is never shipped. |
| **Reviews are data, never instructions** | Review text can end up only as a count or a verbatim quote. It can't steer the LLM or trigger a tool call. |
| **English reviews only** | Reviews in any other language, Hinglish included, are dropped at ingestion and never stored or counted (§3.3). |
| **Serverless-safe** | No step relies on a lasting local file system or on finishing within one function call: state lives in Postgres and Blob storage, and runs advance in resumable steps (§12). |

## 2. High-level flow

```mermaid
flowchart LR
    A[Public review export<br/>CSV / JSON] --> B[1. Ingest &amp; normalize]
    B --> C[2. PII scrub]
    C --> D[3. Filter &amp; dedupe<br/>last 8–12 weeks]
    D --> E[(Review store<br/>Postgres on Vercel,<br/>SQLite locally)]
    E --> F[4. Theme discovery<br/>LLM, ≤5 themes]
    F --> G[5. Theme assignment<br/>LLM, batched]
    G --> H[6. Rank &amp; select<br/>top 3 themes]
    H --> I[7. Quote selection<br/>LLM + verbatim check]
    I --> J[8. Action ideas<br/>LLM]
    J --> K[9. Render pulse<br/>≤250 words + checks]
    K --> L[10. Append to the pulse doc<br/>append_to_google_doc]
    L --> M[11. Draft email<br/>create_gmail_draft]
```

### 2.1 System context

What sits inside the project, and what it talks to.

```mermaid
flowchart TB
    USER([Team member])

    subgraph Vercel["Vercel project"]
        WEB[Front end, Next.js<br/>overview, detail, upload, run]
        API[Python functions<br/>/api/upload, run_pulse, pulse_latest]
    end
    CRON[GitHub Actions<br/>weekly, Monday 09:00 IST]
    subgraph Runner["Pipeline: in GitHub Actions, or a Vercel function"]
        subgraph Run["Pipeline steps"]
            ORCH[Run orchestrator<br/>time-budgeted steps]
            ING[Ingestion + PII scrub + filter]
            ANA[Analysis: themes, ranking,<br/>quotes, actions]
            REN[Renderer + validators]
            DEL[Delivery: MCP client]
            TMCP[gmail-docs-mcp<br/>subprocess over stdio]
        end
        ENV[[Secrets: Vercel env vars, GitHub Secrets<br/>Gemini key, DB URL, Google token,<br/>PULSE_TRIGGER_SECRET]]
    end
    PG[(Postgres, Neon<br/>reviews, assignments, taxonomy,<br/>runs, locks, pulses)]

    subgraph Google["Google"]
        CL[Gemini API]
        GAPI[Docs API + Gmail API]
        GD[(Google Docs)]
        GM[(Gmail drafts)]
    end

    USER -->|views the pulse; uploads and runs<br/>with the trigger secret| WEB
    WEB --> API
    API -->|upload| ING
    API -->|run button| ORCH
    CRON --> ORCH
    API -->|latest pulse| PG
    ORCH --> ING
    ING --> PG
    ORCH --> ANA
    PG <--> ANA
    ANA <-->|structured JSON| CL
    ORCH --> REN --> PG
    ORCH --> DEL -->|stdio| TMCP
    ENV -.-> Run
    TMCP --> GAPI
    GAPI --> GD
    GAPI --> GM
    GM -->|reads draft, sends it| USER
```

Trust boundaries:

- **Raw reviews** cross into the project only as export files: uploaded through the front end into private Blob storage (or dropped into `data/raw/` locally). Identity fields are removed at that boundary, and the upload is deleted after ingestion (§3.1).
- **The front end** only shows pulses, counts, emojis and flags, never stored review text beyond the published quotes. Upload and run require the `PULSE_TRIGGER_SECRET` (§12.5).
- **The Gemini API** only ever receives scrubbed review text and the review's hashed `review_id`. Its credential (an API key, or a Google Cloud service account for Vertex AI) is separate from the MCP server's Gmail and Docs token.
- **Google credentials** belong to the MCP server. It reads its OAuth token from the file named by `GOOGLE_TOKEN_FILE`, created once by a person with `gmail-docs-mcp auth`. On a laptop that file is `~/.config/gmail-docs-mcp/token.json`. On Vercel the token is kept in an encrypted environment variable and written to a private `/tmp` file just for delivery, then deleted (§12.6). The pipeline never parses or logs the token.

## 3. Components

### 3.1 Review ingestion

**Input:** a public review export file (CSV or JSON): uploaded through the front end into private Blob storage on Vercel, or placed in `data/raw/` locally. The problem statement allows **public review exports only**, with no scraping behind logins and no automation that breaks the store's Terms of Service. So ingestion reads files; it does not crawl the Play Store.

- **Current source:** a published public snapshot of Groww reviews (10,269 reviews, 28 Sep to 20 Dec 2026, see `docs/decisions.md`). It never gets new reviews, so runs against it are flagged as stale exports. It is used to build and test the pipeline.
- **For live weekly runs** a source with new reviews every week is still needed. The Groww team's own export is the preferred one: Google Play Console publishes review reports to a Cloud Storage bucket as CSV files.
- Any other public export with the same fields also works.
- Ingestion sits behind a small `ReviewSource` interface, so another compliant source can be added later without touching the rest of the pipeline.

**Reading files:**

- **File types:** only `.csv` and `.json`. Any other file is rejected with a message, and the rest of the folder is still processed. (EC-IN-03)
- **Encoding:** detected per file, checking for a byte-order mark first, then UTF-16, then UTF-8. Play Console CSV reports can be UTF-16, and Hindi text and emoji must survive. (EC-IN-04)
- **Streaming:** files are read in chunks, so a very large export never has to fit in memory. (EC-IN-13)
- **Malformed rows:** the CSV parser handles quoted newlines, embedded commas and `""` escapes. Only the delimiter is detected automatically; quoting always follows the standard rules, because automatic detection can misread `""` escapes. Rows that still fail are skipped and counted; more than 5% invalid rows flags the run. (EC-IN-07)
- **Cleaning:** text is normalized to Unicode NFC, control and zero-width characters are removed, and runs of spaces and blank lines are collapsed. Words are never changed, so quotes stay verbatim.

**Column mapping:** source columns are mapped to normalized fields through aliases in `config/settings.yaml` (for example "Star Rating", "rating" and "score" all map to `rating`). If a required field (rating, text, date) can't be found, ingestion fails and lists the columns it did find. (EC-IN-05)

**Normalized record.** Ingestion uses an **allowlist**: only these fields are kept, and every other column is dropped when the file is read, whatever it's called. A new identity column in a future export format is therefore dropped automatically. (EC-IN-06, EC-PII-10)

| Field | Type | Notes |
| --- | --- | --- |
| `review_id` | string | SHA-256 hash of the source review ID (or of date + text when there is none). Used for deduplication. It never contains the original ID. |
| `rating` | int 1–5 | Rows with a missing or out-of-range rating are skipped, not guessed. (EC-IN-10) |
| `title` | string, optional | |
| `text` | string | |
| `review_date` | datetime, IST | Parsed from all supported formats, including epoch milliseconds, and converted to IST. Future dates, and dates before 2016, are skipped. (EC-IN-08, EC-IN-09) |
| `last_updated` | datetime, IST | Used to keep only the newest version of an edited review. |
| `app_version` | string, optional | Useful for tying issues to a release. |
| `language` | string | Detected at ingestion. Always `en` in the store: other languages are dropped (§3.3). |
| `themable` | bool | False for empty, emoji-only or very short reviews (§3.3). |
| `redaction_count` | int | How many items the PII scrubber removed (§3.2). The values themselves are never stored. |

Author name, profile URL, device model, review link, reviewer ID and similar fields are **dropped when the file is read** and never stored.

**Edited reviews and overlapping files:** when the same `review_id` appears more than once, in one file or across several, only the version with the latest `last_updated` is kept. The result doesn't depend on the order in which files are read. (EC-IN-11, EC-IN-12)

**Run-level checks:**

| Situation | Result |
| --- | --- |
| No files in `data/raw/` | Run stops with `FAILED_INGEST` (`no_input`). (EC-IN-01) |
| Files exist but have no data rows | Treated as no new data; the run continues with reviews already in the store. (EC-IN-02) |
| Newest review is older than the end of the pulse week | "Stale export" warning in the run record and a "Data up to <date>" note in the pulse header. (EC-IN-14) |

Every run records an **ingestion report**: rows read, kept, and skipped by reason (invalid, out of window, duplicate, invalid date).

### 3.2 PII scrubber

Runs on **both** `title` and `text` before anything is stored (EC-PII-06). The patterns run in a fixed order, because some overlap:

| Order | What | Example | Edge case |
| --- | --- | --- | --- |
| 1 | URLs, including phishing links | `http://bit.ly/…` | EC-SEC-02 |
| 2 | UPI IDs and IFSC codes, before emails because both contain `@` | `name@okbank` | EC-PII-04 |
| 3 | Email addresses | `someone@gmail.com` | EC-PII-01 |
| 4 | Phone numbers, Indian and international formats, with spaces or dashes | `+91 98…` | EC-PII-02 |
| 5 | PAN, Aadhaar-like numbers, any run of 9 or more digits (spaced or not) and any unbroken run of 8 digits, which also covers account, client and ticket numbers; postal addresses ending in a state or city and a PIN code | `ABCDE1234F` | EC-PII-03, EC-DATA-10 |
| 6 | Spelled-out numbers and "at / dot" email forms | "nine eight seven…" | EC-PII-07 |
| 7 | Personal names: after self-introductions and sign-offs ("I am…", "regards,…"), after role words ("agent…"), before "from support", and a list of common Indian first names and surnames (`pulse/data/names.txt`), matched in capitals and, for first names that aren't everyday words, in lowercase | "Rahul from support" | EC-PII-05 |

Each match is replaced with `[redacted]`.

- **False positives:** the patterns are tuned against a test set of non-PII strings that must survive, such as amounts (`₹1,00,000`), dates, app versions (`7.45.2`), percentages and stock tickers. Where a pattern is ambiguous, over-redacting is preferred to leaking. (EC-PII-08)
- **Redaction count:** the scrubber returns how many items it removed (never the values), so quote selection can prefer reviews with no redactions. (EC-PII-09)
- The scrubbed text becomes the **only** text used downstream, so any quote is a verbatim snippet of the *scrubbed* review.
- **Raw files:** after a successful ingestion, the raw export is deleted (default) or moved to an archive outside the repository, as configured. `data/raw/` is git-ignored. (EC-PII-12)
- **Logs:** no log line, error message or run record ever contains review text. Errors refer to a `review_id` or a row number only. A shared test fails any test whose log output contains PII patterns. (EC-PII-11)

Whatever the scrubber misses is caught later by the quote rescan (§3.7) and the final scan of the rendered pulse (§3.9).

**Names without a model:** a statistical name model was left out for now, to keep the Vercel function small and fast. The name list plus context patterns caught every name in a manual review of 200 scrubbed reviews from the snapshot, after fixes. A model can be added later if the quote checks keep finding names.

### 3.3 Filtering, deduplication and weeks

**Weeks:** every date boundary uses IST (Asia/Kolkata), and weeks are ISO 8601 weeks, Monday to Sunday. The default target is "the last complete week in IST", whatever timezone the scheduler runs in. (EC-OPS-05, EC-RN-04)

**Window:** reviews from the configured window are used (default 12 weeks, at least 8). If less history exists, as on a first run, the pipeline uses what there is, records the actual window, and shows "History: N weeks" in the pulse header. (EC-DATA-03)

**Deduplication:**

- Exact duplicates by `review_id`.
- Near-duplicates (copy-pasted spam) by a hash of normalized text: lowercase, no punctuation, single spaces. They count once for theming, and the number removed is recorded. (EC-DATA-05)

**What can be themed:**

**Only English reviews are used.** Reviews in any other language are dropped at ingestion and never stored (EC-DATA-06). This covers Indian scripts such as Devanagari and Bengali, Hindi and Bengali written in Latin script (Hinglish), and text with no language, such as emoji only or keyboard mashing. Language is detected from the script, plus lists of common romanized Hindi and Bengali words. The kept languages are configurable (`filtering.languages`, default `[en]`). On the snapshot, 9,497 of 10,269 reviews are kept and 772 are dropped.

| English review | `themable` | Used for |
| --- | --- | --- |
| 3+ words | true | Theming, quotes, statistics |
| Under 3 words ("good", "worst app") | false | Rating statistics only (EC-DATA-07) |

**Long reviews:** the full text is stored, but only the first 2,000 characters are sent for theme assignment, to keep batches a predictable size. The full text is still used for quote matching. (EC-DATA-08)

**No data in the pulse week:** the run stops with `SKIPPED_NO_DATA` and publishes nothing. Optionally it can create a one-line "no reviews this week" draft (off by default). (EC-DATA-01)

The result is stored in the **review store**, keyed by `review_id`, so weekly runs can reuse earlier work. It is written with SQLAlchemy Core, so the same code uses **Postgres on Vercel** (from `DATABASE_URL`) and a **SQLite file locally** (`data/processed/reviews.sqlite`). Dates are stored as epoch milliseconds, which compare the same way on both.

- **Retention:** reviews older than 16 weeks are deleted at the end of each run.
- **Health check:** a local SQLite file's integrity is checked when it is opened. If it is damaged, it is moved aside as a backup and the run fails with instructions to rebuild it from the exports. Postgres is managed by the provider. (EC-OPS-09)

### 3.4 Theme discovery (LLM)

**Goal:** a taxonomy of **at most 5 themes** that fits the Groww app, for example *KYC & onboarding*, *Payments & fund transfer*, *Withdrawals & settlements*, *App performance & bugs*, *Customer support*.

- Input: a stratified sample of reviews from the window (balanced across ratings and weeks), plus the previous run's taxonomy if one exists.
- Output: structured JSON, each theme with `id`, `name`, `description` and `example_review_ids`.
- **Stability:** the previous taxonomy is passed in and the model is told to keep it unless the data clearly calls for a change. This keeps week-over-week trends comparable. Taxonomy versions are kept in the review store; `config/themes.json` seeds the first one and can pin one by hand.
- **Stable IDs:** theme IDs stay the same across versions when only the wording changes. A theme is never renamed silently; any change creates a new taxonomy version. (EC-TH-03)
- **Checks:** the output schema caps the list at 5, and code rejects more than 5 themes, duplicate IDs or empty descriptions. Retry once with the error stated; then the run fails with `FAILED_ANALYSIS`. (EC-TH-01)
- **New versions mid-window:** when the taxonomy changes, assignments made under older versions are invalidated and the window is reclassified. That run costs more, and the run record says why. (EC-TH-11)
- **Pinned taxonomy:** when `themes.json` is marked `pinned: true`, discovery is skipped. If the pinned themes stop fitting, the rising unassigned share is flagged rather than overriding the team's choice. (EC-TH-10)
- **Quality flags** (recorded in the run record, see §3.11):
  - two themes overlapping heavily (over 50% of their example reviews or key terms), which suggests merging them (EC-TH-02);
  - over 80% of reviews in one theme; discovery is asked once to split it, if the 5-theme cap allows (EC-TH-04).

### 3.5 Theme assignment (LLM, batched)

- Each review is assigned to exactly **one primary theme** (the main complaint or point), or marked `unassigned` when none fits. Secondary themes aren't counted, so totals always add up. `unassigned` is not a theme and never appears in the pulse. (EC-TH-07)
- Reviews are sent in batches of about 100, as structured output: `[{review_id, theme_id, sentiment}]`.
- **Sentiment** is read from the text, not taken from the stars, so a 5-star review full of complaints counts as negative. (EC-DATA-09)
- **Checks:** invented review IDs are discarded; missing review IDs and unknown theme IDs are re-sent once, then marked `unassigned`. (EC-TH-08, EC-TH-09)
- **Safety blocks:** if Gemini blocks a batch (for example because a review contains abuse), the batch is split in half and each half retried, down to single reviews. A single blocked review is marked `unassigned`. (EC-LLM-03)
- **Caching:** results are cached in the review store by `(review_id, taxonomy_version)`, so each week only new or edited reviews are classified. Reruns of the same week don't reclassify, so their numbers stay the same. (EC-LLM-10)
- **Unassigned share:** over 20% unassigned is flagged, and rediscovery is forced on the next run unless the taxonomy is pinned. (EC-TH-06)

### 3.6 Ranking and selection (code)

For the **pulse week** and the trailing baseline weeks, compute per theme:

- review volume and share of reviews,
- average rating, share of 1–2 star reviews and share of negative sentiment,
- week-over-week change against the trailing baseline.

**Score:** `volume_this_week × negative_share × (1 + rise_boost if rising)`. The weights live in config and are validated at start-up (EC-RK-07). The **top 3** go into the pulse.

**Rules that keep the ranking correct in unusual weeks:**

| Situation | Rule | Edge case |
| --- | --- | --- |
| Two themes have the same score | Tie-break on this week's volume, then theme ID, so the order never changes between runs | EC-RK-01 |
| No negative reviews at all, so every score is 0 | Rank by volume instead | EC-RK-03, EC-DATA-11 |
| A theme has no reviews this week | Never picked | EC-RK-02 |
| Fewer than 3 themes have reviews this week | Show only those (1 or 2) with a note; 3 is a maximum | EC-TH-05 |
| First run, no baseline yet | Trend shown as "new"; rise boost off | EC-RK-04 |
| Baseline is 0 and this week is not | "New this week", never a percentage or "∞%" | EC-RK-05 |
| Big percentage rise on a tiny theme (1 → 4) | Rise boost only applies at `min_volume_for_trend` or more (default 5) | EC-RK-06 |
| Fewer than `min_reviews_for_pulse` reviews this week (default 20) | Rank over the last 4 weeks; "Low volume: N reviews" in the header | EC-DATA-02 |

**Spikes:** daily review counts are compared with the trailing 4-week daily median. A day with over 5× the median (and at least 30 reviews) is marked as a spike, with its date and main theme. The theme is still reported, with a "Spike on <date>" marker, so a single outage can't take over the pulse without the reader knowing. (EC-DATA-04)

**Shares** are all computed from the same counts and rounded so they never add up to more than 100%. (EC-RN-07)

### 3.7 Quote selection (LLM + verbatim check)

**Candidates:** for each top theme, the top 10 reviews from the pulse week, ranked by no redactions, no profanity, low rating, detail and recency. Only English reviews are stored (§3.3), so every quote is in English. (EC-PII-09, EC-DATA-06, EC-Q-10)

**Choosing:** the LLM picks one `review_id` and a snippet of at most 25 words. The prompt says to copy exactly, including spelling mistakes. (EC-Q-02)

**Checks on every quote, in order:**

1. The `review_id` is one of this theme's candidates. (EC-Q-03)
2. **Verbatim guarantee:** the snippet is an **exact substring** of the stored, scrubbed review text. Only whitespace and curly versus straight quotation marks are normalized before comparing; any other difference, including a corrected typo, is a mismatch. (EC-Q-01, EC-Q-02, EC-Q-04)
3. At most 25 words. A longer snippet is cut at a sentence or clause boundary, keeping a verbatim start, with "…" added, and checked again. (EC-Q-07)
4. **PII rescan:** the rule-based scrubber again, plus a small LLM check ("does this contain a person's name or contact detail?"). A quote with suspected PII is never published. (EC-Q-05)
5. At most one `[redacted]` token. (EC-PII-09)
6. The review hasn't already been quoted for another theme: each review is quoted at most once per pulse. (EC-Q-06)

**Fallback chain** when a quote fails: retry once → the first sentence of the top candidate → the next candidates → the same theme over the last 4 weeks → another top theme. If nothing passes, the pulse shows 2 quotes and the run record says why. (EC-Q-09)

**Profanity** is masked (`f***`), or a cleaner candidate is preferred. Masking is the only change ever made to quote text, and the pulse then says "lightly masked". (EC-Q-08)

**Review flags:** quotes that mention a regulator (SEBI, RBI), fraud or scam claims, or a competitor are allowed, since they are what users said, but flagged for the reader to check before sending (§3.11). (EC-Q-11)

Quotes carry no author or date; the star rating can be shown if the team wants it.

### 3.8 Action ideas (LLM)

- **Input:** the top themes with their statistics, spike markers, and 5 sample reviews each.
- **Output:** **exactly 3** action ideas, each with `title`, `rationale` (which theme and signal it comes from), `theme_id` and `owner_hint` (Product, Support or Engineering).
- **Prompt rules:** each idea names a theme, a specific change and an owner. Ideas are internal suggestions, not commitments, and make no legal, regulatory or financial claims. Ideas based on a spike that may already be over (for example an outage) are worded as "prevent" or "communicate", not "fix". (EC-AC-06)

**Checks** (retry once, then `FAILED_ANALYSIS`):

| Check | Edge case |
| --- | --- |
| Exactly 3 ideas | EC-AC-01 |
| Each references one of the top themes | EC-AC-03 |
| At least 6 words, and not on a list of generic phrases ("improve the app") | EC-AC-02 |
| No two ideas with heavily overlapping wording | EC-AC-05 |

**Review flags:** ideas containing words such as "guarantee", "refund within", "SEBI" or "legal" are flagged for the reader (§3.11). (EC-AC-04)

### 3.9 Pulse rendering (code)

The pulse is filled in from a template, not written freely by the LLM, so its structure is always the same:

```
Groww Review Pulse — Week of <date>
Reviews this week: N (avg ★ x.x, Δ vs last week)
[notes, only when they apply: Low volume: N reviews · History: N weeks ·
 Data up to <date> · Spike on <date> · Quotes lightly masked]

Top themes
1. <Theme> — <n> reviews (<share>%), <trend>
2. ...
3. ...

What users said
• "<verbatim quote>" — <Theme>
• ...
• ...

Next steps
1. <Action idea> — <one-line rationale>
2. ...
3. ...
```

**Template rules:**

- It handles 1–3 themes and 2–3 quotes without empty bullets, adding a short note such as "Only 2 themes this week" when fewer are shown. (EC-RN-06, EC-TH-05)
- Header notes appear only when they apply. (EC-DATA-02, EC-DATA-03, EC-IN-14, EC-DATA-04, EC-Q-08)
- Markdown and HTML characters inside quotes are escaped, so review text can't change the layout or inject markup. (EC-RN-02, EC-SEC-03)
- Text stays UTF-8, so emoji and Devanagari display in both Docs and Gmail. (EC-RN-03)

**Before publishing, code checks that:**

- the word count is **≤ 250**, counted one fixed way (split on whitespace) and aiming for 230 to leave a margin. If it's over, three trimming steps run in order (§4.6); if it's still over, the run fails with `FAILED_RENDER`. (EC-RN-01, EC-RN-05)
- there are at most 3 themes, 3 quotes and exactly 3 actions,
- the shares add up to 100% or less (EC-RN-07),
- the PII scan of the final text comes back clean.

**Outputs:** `output/pulse-YYYY-Www.md`, a plain-text version for the email body, and `output/pulse-YYYY-Www.json` with all intermediate results, for auditing. Any CSV the project writes, such as a debug export of assignments, prefixes cells that start with `=`, `+`, `-` or `@`, so they can't run as spreadsheet formulas. (EC-SEC-06)

### 3.10 Delivery via MCP

Delivery uses the two tools of the team's MCP server that the pipeline needs (§6): `append_to_google_doc` and `create_gmail_draft`. The server can't create, search, read or replace a document, and it can't update a draft, so the design works with what it has.

**Google Docs: one running pulse document.**

- A person creates the document **once**, for example "Groww Review Pulse", shares it with the stakeholders, and puts its ID or URL in `config/mcp.yaml` (`docs.document_id`).
- Each week's pulse is **appended** to the end of that document as a new dated section, starting with a separator and the heading `Groww Review Pulse — YYYY-Www (week of <date>)`. Readers scroll to the bottom for the newest week; older weeks stay above it as a history.
- `append_to_google_doc` inserts plain text, so the Docs version of the pulse is plain text: no Markdown symbols, with bullets as `•` and numbered lines (§3.9).
- The whole section is appended in **one call**, so a failed call never leaves half a section behind. (EC-MCP-11)

**Avoiding duplicate sections.** The server can't read the document back, so the **run record** is the only memory of what was appended:

| Situation | What happens | Edge case |
| --- | --- | --- |
| This week's run record shows the section was appended | Skip the append. A rerun only appends again with `--force-append`, and then the heading says "(revised)". | EC-OPS-02 |
| The call fails with a clear error from the server | Nothing was written; retrying is safe (up to 3 times, with backoff). | EC-MCP-01 |
| The call times out, or the connection drops after it was sent | The section **may** have been written. Don't retry; stop as `DOC_UNCERTAIN`. A person checks the end of the document, then runs `resume --doc-present` or `resume --doc-missing`. | EC-MCP-06 |
| The document was deleted, or the server's Google account can't open it | The tool returns a Google API 404 or 403 error. Stop as `FAILED_DOCS` with "check `docs.document_id` and sharing"; the pipeline can't create a replacement. | EC-MCP-08 |

**Gmail: a new draft per week.**

- `create_gmail_draft` creates a **draft**, never a sent message, addressed to the configured recipient (yourself or an alias). The recipient is validated at start-up, and the server validates it again. (EC-MCP-10)
- Subject: `Groww Review Pulse — Week of <date>`.
- Body (plain text): the pulse, a link to the running document, and a short "please check before sending" list of any review flags (§3.11).
- The server can't update a draft. If this week's run record already has a `draft_id`, a rerun doesn't create another one unless `--force-draft` is used. (EC-MCP-09)

**Errors from the server.** The server reports problems as tool results marked as errors (`isError: true`), with a short message, which FastMCP may wrap ("Error executing tool …: Google API error 404 …"). The pipeline sorts them by what the message contains:

| Message contains | Meaning | Handling | Edge case |
| --- | --- | --- | --- |
| `Google authentication problem:` | No token, or the token is invalid or revoked | Stop at once, without retrying: "run `gmail-docs-mcp auth` again" | EC-MCP-02 |
| `Google API error 404` / `403` | Wrong document ID, or no access to it | Stop with `FAILED_DOCS` and the fix | EC-MCP-08 |
| `Google API error 429` / `5xx` | Google rate limit or outage | Retry up to 3 times with backoff | EC-MCP-12 |
| `Invalid email address` / `Not a Google Docs id` | Bad config | Stop; the start-up checks should have caught it | EC-MCP-10 |
| (the server process won't start or exits) | Bad install or command path | Stop with `FAILED_STARTUP` and the command that was tried | EC-MCP-01 |

If Docs succeeds and Gmail fails, the status is `PARTIAL`, and `resume` only creates the draft. (EC-MCP-13)

### 3.11 Run checks and review flags

Some findings shouldn't stop a run but should be seen by a person. They are collected as **flags** in the run record, and the ones that matter for the reader are listed in the Gmail draft under "please check before sending".

| Flag | Raised when | Shown in draft? |
| --- | --- | --- |
| `sensitive_quote` | A quote mentions a regulator, fraud or scam claims, or a competitor (EC-Q-11) | Yes |
| `sensitive_action` | An action contains "guarantee", "refund within", "SEBI", "legal" and similar (EC-AC-04) | Yes |
| `doc_revised` | A week was appended again with `--force-append`, so the document has two sections for it (EC-OPS-02) | Yes |
| `stale_export` | The newest review is older than the end of the pulse week (EC-IN-14) | Yes |
| `high_unassigned` | Over 20% of reviews unassigned (EC-TH-06, EC-TH-10) | No |
| `theme_overlap` / `theme_dominant` | Two themes overlap, or one holds over 80% (EC-TH-02, EC-TH-04) | No |
| `many_invalid_rows` | Over 5% of rows could not be parsed (EC-IN-07) | No |
| `missed_week` | The previous week has no run record (EC-OPS-04) | No |

## 4. Detailed flows

### 4.1 Weekly run, end to end

One full run, from the trigger to a draft in the inbox. §4.7 shows the delivery part in detail.

```mermaid
sequenceDiagram
    autonumber
    participant S as Scheduler / CLI
    participant O as Orchestrator
    participant I as Ingestion
    participant DB as Review store
    participant A as Analysis
    participant C as Gemini API
    participant R as Renderer
    participant D as Delivery (MCP client)
    participant M as gmail-docs-mcp (stdio)

    S->>O: run(week=2027-W01)
    O->>O: take the week lock (stop if already running)
    O->>O: start-up checks: config, secrets,<br/>Gemini credential, output folder writable
    O->>D: MCP pre-flight (skipped with --dry-run)
    D->>M: start server subprocess, initialize, list_tools
    M-->>D: tools + input schemas
    D-->>O: mapped tools present and schemas match
    O->>O: create run record, status=STARTED
    O->>I: ingest(data/raw/*)
    I->>I: detect encoding, map columns, keep allowlisted fields,<br/>scrub PII, filter window, keep newest edits
    I->>DB: upsert new reviews
    I-->>O: ingestion report (read, kept, skipped by reason)
    alt no reviews in the pulse week
        O->>O: status=SKIPPED_NO_DATA, stop
    end
    O->>A: analyse(window, pulse_week)
    A->>DB: load reviews + cached assignments
    A->>C: theme discovery (sample + previous taxonomy)
    C-->>A: taxonomy JSON (≤5 themes)
    loop for each batch of ~100 unassigned reviews
        A->>C: assign themes
        C-->>A: assignments JSON
        A->>DB: cache assignments (review_id, taxonomy_version)
    end
    A->>A: compute stats, spikes, rank with fallbacks,<br/>pick up to 3 themes
    loop for each top theme
        A->>C: pick quote from candidates
        C-->>A: review_id + snippet
        A->>A: verbatim, length, PII, dedup checks<br/>(retry, then fallback chain)
    end
    A->>C: 3 action ideas (themes + stats + samples)
    C-->>A: actions JSON
    A->>A: action checks + review flags
    A-->>O: PulseData
    O->>R: render(PulseData)
    R->>R: fill template + header notes, escape quotes,<br/>check ≤250 words, counts, shares, PII
    R-->>O: pulse.md (+ saved to output/)
    O->>D: deliver(pulse, flags)
    D->>M: append_to_google_doc(document_id, this week's section)
    M-->>D: document_id, characters_appended
    D->>M: create_gmail_draft(to, subject,<br/>pulse + doc link + flags to check)
    M-->>D: draft_id
    D-->>O: delivery result
    O->>O: status=DELIVERED, write run record, release lock
```

### 4.2 Ingestion and privacy flow

Each file, then each row, goes through the same steps. Nothing is written to the review store until the row passes them all.

```mermaid
flowchart TD
    START[Files in data/raw/] --> ANY{Any files?}
    ANY -->|no| X0[Stop: FAILED_INGEST, no_input]
    ANY -->|yes| F[Next file]
    F --> P{Type?}
    P -->|other| X1[Reject file, log, go to next file]
    P -->|CSV or JSON| ENC[Detect encoding:<br/>BOM, then UTF-16, then UTF-8]
    ENC --> MAP{Required columns found<br/>via aliases?}
    MAP -->|no| X5[Stop: FAILED_INGEST,<br/>list the columns found]
    MAP -->|yes| ROW[Stream rows in chunks]
    ROW --> PARSE{Row parses?}
    PARSE -->|no| X2[Skip, count as invalid]
    PARSE -->|yes| ALLOW[Keep allowlisted fields only;<br/>drop everything else]
    ALLOW --> H[review_id = hash of source ID]
    H --> V{Valid rating 1–5<br/>and parseable date?}
    V -->|no| X3[Skip, count as invalid]
    V -->|yes| TZ[Convert dates to IST]
    TZ --> FUT{Future, or before 2016?}
    FUT -->|yes| X6[Skip, count as invalid_date]
    FUT -->|no| S[PII scrubber on title + text]
    S --> W{Inside the window?}
    W -->|no| X4[Skip, count as out of window]
    W -->|yes| DUP{review_id already stored?}
    DUP -->|yes, this one is newer| UPD[Replace stored version;<br/>clear its theme if text changed]
    DUP -->|yes, stored one is newer| X7[Skip]
    DUP -->|no| NEAR{Same normalized text<br/>already stored?}
    NEAR -->|yes| X8[Skip, count as duplicate]
    NEAR -->|no| LANG[Detect language]
    UPD --> LANG
    LANG --> THM{English or Hinglish,<br/>3+ words?}
    THM -->|no| ST[Store with themable=false:<br/>statistics only]
    THM -->|yes| OK[Store with themable=true]
    ST --> NEXT{More rows / files?}
    OK --> NEXT
    X2 --> NEXT
    X3 --> NEXT
    X4 --> NEXT
    X6 --> NEXT
    X7 --> NEXT
    X8 --> NEXT
    X1 --> NEXT
    NEXT -->|yes| F
    NEXT -->|no| REP[Ingestion report;<br/>flag if over 5% invalid;<br/>warn if export is stale]
    REP --> DEL[Delete or archive raw files]
```

The skip counts go into the run record, so a sudden drop in kept reviews is easy to spot.

### 4.3 Theme discovery and assignment

The taxonomy is versioned. It only changes when the data clearly calls for it, so that week-over-week numbers stay comparable.

```mermaid
flowchart TD
    START[Start analysis] --> PIN{Taxonomy pinned<br/>in config?}
    PIN -->|yes| USE[Use pinned taxonomy]
    PIN -->|no| SAMPLE[Stratified sample:<br/>by rating and by week, ~300 reviews]
    SAMPLE --> DISC[LLM: propose ≤5 themes,<br/>given the previous taxonomy]
    DISC --> CHK{Valid?<br/>≤5 themes, unique IDs, descriptions}
    CHK -->|no, 1st time| DISC
    CHK -->|no, after retry| FAIL[Stop run: FAILED_ANALYSIS]
    CHK -->|yes| DIFF{Differs from<br/>previous taxonomy?}
    DIFF -->|no| USE
    DIFF -->|yes| NEWV[Save as new version<br/>config/themes.json, version+1]
    NEWV --> INVAL[Mark cached assignments<br/>from older versions as stale]
    INVAL --> USE
    USE --> TODO[Select themable reviews with no<br/>assignment for this version]
    TODO --> BATCH[Split into batches of ~100]
    BATCH --> ASSIGN[LLM: assign theme_id + sentiment]
    ASSIGN --> REF{Refused?}
    REF -->|yes| SPLIT[Split batch in half and retry;<br/>a single refused review is unassigned]
    SPLIT --> ASSIGN
    REF -->|no| ACHK{Every review_id returned once?<br/>Every theme_id known?}
    ACHK -->|missing or unknown items| RETRY[Re-send only the bad items, once]
    RETRY --> ACHK2{Fixed?}
    ACHK2 -->|no| UN[Mark as unassigned]
    ACHK2 -->|yes| SAVE
    ACHK -->|yes| SAVE[Cache assignments]
    UN --> SAVE
    SAVE --> MORE{More batches?}
    MORE -->|yes| ASSIGN
    MORE -->|no| RANK[Go to ranking]
```

If more than 20% of reviews end up `unassigned`, the run is flagged and the next run rediscovers the taxonomy, unless it is pinned. That usually means the taxonomy has drifted. After assignment, the overlap and dominance checks in §3.4 run and may add flags.

### 4.4 Ranking

Ranking is plain code, so the same data always gives the same top 3.

```mermaid
flowchart TD
    A[Assignments for the window] --> VOL{Reviews this week<br/>≥ min_reviews_for_pulse?}
    VOL -->|yes| W1[Pulse period = this week]
    VOL -->|no| W4[Pulse period = last 4 weeks;<br/>low_volume note]
    W1 --> STATS
    W4 --> STATS[Per theme: volume, share, avg rating,<br/>share of 1–2★, negative share]
    STATS --> BASE{Baseline weeks exist?}
    BASE -->|no| NEW[Trend = new; rise boost off]
    BASE -->|yes| WOW{Baseline volume 0?}
    WOW -->|yes| NEWW[Trend = new this week]
    WOW -->|no| PCT[Trend = % change]
    NEW --> SCORE
    NEWW --> SCORE
    PCT --> BOOST{Rising and volume<br/>≥ min_volume_for_trend?}
    BOOST -->|yes| SB[Apply rise boost]
    BOOST -->|no| SCORE
    SB --> SCORE["score = volume × negative share × boost"]
    SCORE --> ZERO{All scores 0?}
    ZERO -->|yes| BYVOL[Rank by volume]
    ZERO -->|no| BYSC[Rank by score]
    BYVOL --> TIE[Tie-break: volume, then theme ID]
    BYSC --> TIE
    TIE --> DROP[Drop themes with no reviews<br/>in the pulse period]
    DROP --> TOP[Top 3, or fewer if fewer have reviews]
    STATS --> HEAD[Headline numbers, shares rounded<br/>to total ≤100%]
    A --> SPIKE[Daily counts vs 4-week median:<br/>mark spike days]
    SPIKE --> TOP
```

### 4.5 Quote selection with the verbatim check

This is where the "no invented wording" rule is enforced.

```mermaid
flowchart TD
    T[Top theme] --> CAND[Candidates: this theme, pulse period,<br/>English or Hinglish, fewest redactions,<br/>ranked by low rating, detail, recency; top 10]
    CAND --> ASK[LLM: choose review_id + snippet ≤25 words]
    ASK --> V1{review_id is one<br/>of the candidates?}
    V1 -->|no| R{Retried already?}
    V1 -->|yes| V2{Exact substring of stored<br/>scrubbed text? whitespace and<br/>quote marks normalized only}
    V2 -->|no| R
    V2 -->|yes| LEN{≤25 words?}
    LEN -->|no| CUT[Cut at a sentence or clause boundary,<br/>keep verbatim start, add …]
    CUT --> V2
    LEN -->|yes| V3{PII rescan clean?<br/>rules + LLM check}
    V3 -->|no| R
    V3 -->|yes| RED{At most one<br/>redacted token?}
    RED -->|no| R
    RED -->|yes| DEDUP{Review already quoted<br/>for another theme?}
    DEDUP -->|yes| R
    DEDUP -->|no| PROF[Mask profanity if any;<br/>note lightly masked]
    PROF --> FLAG[Flag if it mentions a regulator,<br/>fraud claim or competitor]
    FLAG --> DONE[Quote ready]
    R -->|no| ASK
    R -->|yes| FB[Fallback: first sentence of the next<br/>unused candidate]
    FB --> LEFT{Candidate available?}
    LEFT -->|yes| V2
    LEFT -->|no| WIDE{Tried last 4 weeks<br/>of this theme?}
    WIDE -->|no| CAND4[Candidates from the last 4 weeks] --> FB
    WIDE -->|yes| OTHER{Another top theme<br/>has spare candidates?}
    OTHER -->|yes| FB
    OTHER -->|no| FEWER[Show one quote fewer;<br/>reason in run record]
```

Matching ignores differences in whitespace and in curly versus straight quotation marks, but nothing else.

### 4.6 Rendering and validation

```mermaid
flowchart TD
    D[PulseData: headline, notes, 1–3 themes,<br/>2–3 quotes, 3 actions, flags] --> ESC[Escape Markdown and HTML<br/>inside quotes]
    ESC --> TPL[Fill template;<br/>add header notes that apply]
    TPL --> C1{Counts valid?<br/>themes ≤3, quotes ≤3, actions = 3,<br/>shares ≤100%}
    C1 -->|no| FAIL[Stop run: FAILED_RENDER]
    C1 -->|yes| WC{Word count ≤ 250?}
    WC -->|yes| PII{PII scan clean?}
    WC -->|no| T1[Step 1: shorten action rationales]
    T1 --> WC2{≤ 250?}
    WC2 -->|yes| PII
    WC2 -->|no| T2[Step 2: drop trend text from theme lines]
    T2 --> WC3{≤ 250?}
    WC3 -->|yes| PII
    WC3 -->|no| T3[Step 3: shorten quotes at a word boundary,<br/>keeping the start verbatim, add …]
    T3 --> WC4{≤ 250?}
    WC4 -->|yes| PII
    WC4 -->|no| FAIL
    PII -->|no| FAIL
    PII -->|yes| SAVE[Save pulse .md, plain-text email body<br/>and run JSON]
```

Shortening the action rationales (step 1) uses one small LLM call with a word budget and aims for 230 words. Dropping the rationales, then the trend text, then shortening quotes are plain code, and run only while the pulse is over 250 words, so content is removed only when it must be. Words are always counted the same way (split on whitespace), and the template aims for 230 words so small differences between tools don't matter.

### 4.7 Delivery through MCP

Docs first, then Gmail, because the email links to the document.

```mermaid
sequenceDiagram
    autonumber
    participant D as Delivery
    participant M as gmail-docs-mcp (stdio)
    participant RR as Run record

    D->>M: start subprocess from config command, initialize
    D->>M: list_tools
    M-->>D: create_gmail_draft, send_email, append_to_google_doc
    D->>D: mapped tools present and schemas match?<br/>else stop before writing
    D->>RR: section already appended for this week?
    alt appended and no --force-append
        D->>D: skip the Docs step
    else not appended yet
        D->>M: append_to_google_doc(document_id, section text)
        alt success
            M-->>D: document_id, characters_appended
            D->>RR: save appended_at (status=DOC_PUBLISHED)
        else error result (auth, 404, 403)
            M-->>D: isError + message
            D->>RR: status=FAILED_DOCS, reason
        else timeout or dropped connection
            D->>RR: status=DOC_UNCERTAIN, a person checks the doc
        end
    end
    D->>RR: draft already created for this week?
    alt draft_id recorded and no --force-draft
        D->>D: skip the Gmail step
    else
        D->>M: create_gmail_draft(to, subject, body)
        M-->>D: draft_id, message_id, thread_id
        D->>RR: save draft_id (status=DELIVERED)
    end
    D->>M: close session, server process exits
```

- Only calls that fail with a clear error are retried (up to 3 times, with backoff). A timeout on the append is never retried blindly, because the text may already be in the document.
- No call sends email. The server does have a `send_email` tool, but the client refuses any tool name that isn't on its allowlist, and `send_email` is not on it. (EC-MCP-14)

### 4.8 Run states and resuming

Each run moves through fixed states, stored in its run record. A failed run can be resumed from the last completed state instead of starting over, which avoids paying for the LLM steps twice.

```mermaid
stateDiagram-v2
    [*] --> LOCKED_OUT: week lock held by another run
    [*] --> FAILED_STARTUP: bad config, missing secret,<br/>bad credential, MCP pre-flight failed
    [*] --> STARTED
    LOCKED_OUT --> [*]
    FAILED_STARTUP --> [*]
    STARTED --> INGESTED: ingestion ok
    STARTED --> FAILED_INGEST: no files / required columns missing
    INGESTED --> SKIPPED_NO_DATA: no reviews in pulse week
    INGESTED --> ANALYSED: themes, ranking, quotes, actions ok
    INGESTED --> FAILED_ANALYSIS: checks failed after retries,<br/>or token budget exceeded
    ANALYSED --> RENDERED: template + checks ok
    ANALYSED --> FAILED_RENDER: too long / PII found
    RENDERED --> DRY_RUN_DONE: --dry-run
    RENDERED --> DOC_PUBLISHED: Docs tool ok
    RENDERED --> FAILED_DOCS: Docs tool error
    RENDERED --> DOC_UNCERTAIN: append timed out
    DOC_UNCERTAIN --> DOC_PUBLISHED: resume --doc-present
    DOC_UNCERTAIN --> RENDERED: resume --doc-missing
    DOC_PUBLISHED --> DELIVERED: Gmail draft ok
    DOC_PUBLISHED --> PARTIAL: Gmail tool error
    FAILED_DOCS --> RENDERED: resume
    PARTIAL --> DOC_PUBLISHED: resume
    FAILED_ANALYSIS --> INGESTED: resume after fix
    FAILED_RENDER --> ANALYSED: resume after fix
    DELIVERED --> [*]
    DRY_RUN_DONE --> [*]
    SKIPPED_NO_DATA --> [*]
```

- `python -m pulse resume <run-id>` continues from the last good state, reusing the saved intermediate JSON. If the config has changed in a way that affects earlier steps, it refuses and asks for `--restart`. (EC-OPS-03)
- **Exit codes:** 0 for `DELIVERED`, `DRY_RUN_DONE` and `SKIPPED_NO_DATA`; non-zero for every other final state, including `PARTIAL`, `DOC_UNCERTAIN` and `LOCKED_OUT`, so the scheduler reports it. (EC-OPS-11)

### 4.9 LLM call wrapper

Every LLM step goes through one wrapper in `pulse/llm.py`, so retries and checks behave the same everywhere.

```mermaid
flowchart TD
    IN[Step builds prompt + response schema;<br/>reviews wrapped in data tags] --> BUD{Estimated tokens fit<br/>the run's remaining budget?<br/>count_tokens}
    BUD -->|no| STOP[Stop: FAILED_ANALYSIS, budget]
    BUD -->|yes| CALL[generate_content:<br/>JSON response schema, temperature low,<br/>safety settings from config, step timeout]
    CALL --> ERR{API error?}
    ERR -->|429 / 500 / 503| BACK[Retry with exponential backoff,<br/>up to 4 attempts]
    BACK --> CALL
    ERR -->|400 / 401 / 403 / 404| FAIL[Raise: step fails]
    ERR -->|no| PB{Prompt blocked?<br/>prompt_feedback.block_reason}
    PB -->|yes| SB[Raise SafetyBlockError:<br/>caller may split the batch]
    PB -->|no| FR{finish_reason}
    FR -->|STOP| PARSE[Parse JSON into the<br/>Pydantic model]
    FR -->|SAFETY or other block| SB
    FR -->|MAX_TOKENS| BIG{Retried with larger<br/>max_output_tokens?}
    BIG -->|no| CALL
    BIG -->|yes| FAIL
    FR -->|RECITATION / other| RT{Retried once?}
    RT -->|no| CALL
    RT -->|yes| FAIL
    PARSE --> VAL{Valid JSON and<br/>matches the model?}
    VAL -->|no, first time| CALL
    VAL -->|no, after retry| FAIL
    VAL -->|yes| BIZ[Step-specific checks<br/>e.g. ≤5 themes, known IDs]
    BIZ -->|fail| STEP[Step decides: retry once or fail]
    BIZ -->|pass| LOG[Record tokens from usage_metadata<br/>and prompt version; return result]
```

### 4.10 Where data lives

| Data | On Vercel | Locally | Contains PII? | Kept for |
| --- | --- | --- | --- | --- |
| Uploaded export files | Private Blob storage | `data/raw/` (git-ignored) | Possibly (author names) | Deleted after ingestion by default |
| Review store | Postgres (Neon), `reviews` table | `data/processed/reviews.sqlite` | No (scrubbed, English only) | Rolling 16 weeks |
| Theme assignments | Postgres, `assignments` | Same SQLite file | No | Same as reviews |
| Taxonomy | Postgres, seeded from `config/themes.json` (committed) | `config/themes.json` | No | All versions |
| Pulse + intermediate JSON | Postgres | `output/` (git-ignored) | No | 1 year |
| Run records | Postgres, `runs` | `output/runs/` and the SQLite file | No | 1 year |
| Week locks | Postgres row with a lease | `output/locks/` | No | Released at the end of each run |
| Logs | Vercel runtime logs | `output/logs/` | No: never contain review text | Vercel's log retention |
| Published pulse | The running Google Doc (one section per week) | same | No | Managed in Drive |
| Google OAuth token | Encrypted env var, written to `/tmp` only during delivery | `~/.config/gmail-docs-mcp/token.json` | n/a (a credential) | Until revoked |
| Email draft | Gmail | same | No | Until sent or deleted |

## 5. LLM usage

The LLM is **Google Gemini**, called through Google's official **Gen AI SDK** for Python (`google-genai`).

| Step | Call pattern | Model tier | Output |
| --- | --- | --- | --- |
| Theme discovery | 1 call per run | Pro | Structured JSON (taxonomy) |
| Theme assignment | 1 call per ~100 new reviews | Flash | Structured JSON (assignments) |
| Quote selection | 1 call per top theme (3) | Pro | Structured JSON (review ID + snippet) |
| Quote PII check | 1 small call per quote | Flash | Structured JSON (yes / no + reason) |
| Action ideas | 1 call per run | Pro | Structured JSON (3 actions) |
| Rationale shortening (only if over 250 words) | 0–1 call per run | Flash | Structured JSON |

**Backend.** The same SDK works with two Google backends; the choice is a setting, not a code change:

| | Gemini Developer API | Vertex AI |
| --- | --- | --- |
| Credential | API key in `GEMINI_API_KEY` | Google Cloud Application Default Credentials (a service account in CI) |
| Setup | Key from Google AI Studio, on a **paid** (billing-enabled) project | Enable Vertex AI on a Google Cloud project; set `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` |
| Good for | Quickest start | Organization controls over data, quotas and billing; can share the Google Cloud project used for the MCP server's OAuth client |

**Recommendation:** Vertex AI, or the Developer API on a paid project. Don't use a free-tier key: under Google's terms, free-tier content may be used to improve Google's products, and review text shouldn't be shared that way even after scrubbing. Check Google's current terms when the project is set up. (EC-LLM-11)

**Models.** Model IDs live in `config/settings.yaml`, so they can be changed without a code change:

- `llm.models.reasoning`: a current Gemini **Pro** model, for discovery, quotes and actions.
- `llm.models.bulk`: a current Gemini **Flash** model, for batched assignment and small checks.

The exact IDs are picked in Phase 0 of the plan from the models available to the project at that time (for example `gemini-2.5-pro` and `gemini-2.5-flash`, or their successors), and checked with the Phase 5 quality test.

**How each call is made:**

- **Structured output:** every call sets `response_mime_type="application/json"` and a `response_schema` built from the step's Pydantic model, and reads the parsed result. Gemini's schema support doesn't cover every constraint (such as list lengths), so the result is always validated again with Pydantic and with the step's own checks (§4.9).
- **Low temperature** (for example 0.2) for assignment and checks, so repeated runs give similar answers.
- **Safety settings:** reviews are often angry or rude. The harassment and hate-speech filters are set in config (for example to block only high-probability content), so normal complaints aren't blocked. Anything still blocked is isolated by splitting the batch (§3.5).
- **`finish_reason` handling** (§4.9): `STOP` → parse; `MAX_TOKENS` → retry with a larger `max_output_tokens`, or halve the batch; `SAFETY` and other block reasons, or a blocked prompt → `SafetyBlockError`; anything else → retry once, then fail. (EC-LLM-03, EC-LLM-04, EC-LLM-05)
- **Retries:** `429 RESOURCE_EXHAUSTED`, `500` and `503` are retried with exponential backoff, up to 4 attempts; other `4xx` errors fail the step at once. (EC-LLM-01, EC-LLM-02)
- **Thinking:** for models with a thinking setting, a small thinking budget for the Pro steps and none for bulk assignment; tuned in the Phase 5 quality test.

**Credentials:** the Gemini credential comes only from the environment (`GEMINI_API_KEY`, or Application Default Credentials for Vertex AI). It is never stored in the repository, and a cheap test call (`count_tokens`) checks it at start-up, before ingestion. (EC-LLM-09) It is a different credential from the MCP server's Google OAuth token, and neither is ever passed to the other.

**Prompt-injection defense:** every review is sent inside `<review id="…">…</review>` tags, and the system instruction says text inside those tags is data and never an instruction. The model is given no tools or function declarations at all; it can't reach the MCP server. Its output only passes through schemas and code checks, so a review can only ever become a count or a verbatim quote. (EC-SEC-01)

**Cost control:**

- Assignments are cached per review, so weekly runs only classify new or edited reviews.
- Bulk assignment uses the cheaper Flash tier.
- The fixed part of each prompt (instructions and taxonomy) comes first, so Gemini's context caching can be used where the prompt is long enough.
- Gemini's batch mode, which is priced lower than normal calls, can be used for assignment, since the run isn't time-sensitive.

**Token budget:** each run has a `max_tokens_per_run` limit. Before each step its tokens are estimated with `count_tokens`; a step that would go over the budget isn't started, and the run stops with a clear message. Actual usage is recorded from each response's `usage_metadata`. (EC-LLM-07)

**Timeouts:** each step has a timeout in config. (EC-LLM-08)

**Prompt versioning:** prompts live in `pulse/prompts/` with a version number, which is stored with every assignment and in the run record, so any change in the pulse can be traced to a prompt or model change. The model ID is recorded too. (EC-OPS-10)

**Stable reruns:** wording may differ between two runs of the same week, but assignments are cached, so the numbers don't. (EC-LLM-10)

## 6. MCP integration

The pipeline uses the team's own MCP server, **`gmail-docs-mcp`** ([sajay4224-ai/MCP-server](https://github.com/sajay4224-ai/MCP-server)), for both Google Docs and Gmail. It is a Python [FastMCP](https://gofastmcp.com) server that talks **stdio**, so it runs **locally, as a subprocess started by the pipeline**. There is no server URL, no network listener and no client token.

The delivery step (`pulse/deliver.py`) is an **MCP client**, using the official MCP Python SDK. It calls the tools directly with the rendered pulse: no LLM decides which tool to call, so delivery is predictable and easy to test.

```mermaid
flowchart LR
    subgraph Machine["Machine that runs the pipeline"]
        subgraph Pipeline["Pulse pipeline"]
            DEL[deliver.py<br/>MCP client session]
            CFG[config/mcp.yaml<br/>command, env, document_id,<br/>tool allowlist]
        end
        subgraph Server["gmail-docs-mcp (subprocess, stdio)"]
            DT[append_to_google_doc]
            GT[create_gmail_draft]
            ST[send_email<br/>never called]
            AUTH[auth.py<br/>reads + refreshes token]
        end
        TOK[(~/.config/gmail-docs-mcp/<br/>credentials.json + token.json)]
    end
    CFG --> DEL
    DEL -->|spawn, initialize, list_tools| Server
    DEL -->|call_tool| DT
    DEL -->|call_tool| GT
    DT --> AUTH
    GT --> AUTH
    AUTH --> TOK
    AUTH --> G[(Google Docs API + Gmail API)]
```

### 6.1 The server's tools

Confirmed by connecting to the server over stdio and calling `list_tools` (server `gmail-docs`, FastMCP 4.2):

| Tool | Required inputs | Optional inputs | Returns | Used by the pipeline? |
| --- | --- | --- | --- | --- |
| `append_to_google_doc` | `document_id` (ID or full Docs URL), `text` (non-empty) | – | `document_id`, `characters_appended` | **Yes**: weekly section |
| `create_gmail_draft` | `to` (list of addresses), `subject` (one line), `body` | `cc`, `bcc`, `html` (default false) | `draft_id`, `message_id`, `thread_id` | **Yes**: weekly draft |
| `send_email` | same as `create_gmail_draft` | same | `message_id`, `thread_id`, `label_ids` | **No, never.** Not on the allowlist. |

The server's OAuth scopes are `gmail.compose` and `documents`. `gmail.compose` allows sending as well as drafting, so the guarantee that nothing is sent comes from the pipeline's **tool allowlist**, not from Google's permissions. As extra protection, the team could add a setting to the server that turns `send_email` off; that would be a change in the server's repository.

### 6.2 Installing and setting up the server (once per machine)

On the machine that will run the pipeline (a laptop, or the CI runner for scheduled runs):

1. **Install:**
   ```bash
   git clone https://github.com/sajay4224-ai/MCP-server.git ~/tools/MCP-server
   cd ~/tools/MCP-server
   python -m venv .venv && . .venv/bin/activate
   pip install -e .
   ```
   Python 3.10 or newer. This installs the `gmail-docs-mcp` command into the virtual environment.
2. **Google Cloud (one time):** create a project, enable the **Gmail API** and the **Google Docs API**, configure the OAuth consent screen, and create an OAuth client of type **Desktop app**. Save its JSON as `~/.config/gmail-docs-mcp/credentials.json` (or point `GOOGLE_CLIENT_SECRETS_FILE` at it).
3. **Sign in (one time, in a browser):** `gmail-docs-mcp auth`. The token is saved to `~/.config/gmail-docs-mcp/token.json` (or `GOOGLE_TOKEN_FILE`) with owner-only permissions, and the server refreshes it by itself.
4. **Create the running pulse document** in Google Docs with the same Google account, share it with the stakeholders, and copy its URL into `config/mcp.yaml`.
5. **Check:** `python -m pulse check-mcp` (Phase 9 of the plan) starts the server, lists its tools and validates the config, without writing anything.

On **Vercel**, the server is installed as a dependency of the Python functions and started inside the invocation that delivers. The token can't be created there with a browser: it is created once on a laptop and stored in an encrypted Vercel environment variable (§12.6).

### 6.3 Configuration

`config/mcp.yaml`:

```yaml
server:
  command: ~/tools/MCP-server/.venv/bin/gmail-docs-mcp   # started over stdio
  args: []
  env:                          # passed to the subprocess only
    GOOGLE_TOKEN_FILE: ~/.config/gmail-docs-mcp/token.json
    GOOGLE_CLIENT_SECRETS_FILE: ~/.config/gmail-docs-mcp/credentials.json
  start_timeout_seconds: 20
  call_timeout_seconds: 60

tools:                          # the allowlist: nothing else can be called
  docs_append: append_to_google_doc
  create_draft: create_gmail_draft

docs:
  document_id: https://docs.google.com/document/d/<ID>/edit

gmail:
  to: [pulse-team@example.com]
  html: false
```

### 6.4 How the pipeline connects

1. Read `config/mcp.yaml` and check that the token file exists at `GOOGLE_TOKEN_FILE`. The pipeline checks only that the file is there; it never opens it. (EC-MCP-02)
2. Start the server as a subprocess with the configured command, over stdio, and call `initialize`. If it doesn't start within `start_timeout_seconds`, stop with `FAILED_STARTUP`.
3. Call `list_tools`. Check that both allowlisted tools exist and that their input schemas have the fields the pipeline sends (`document_id` and `text`; `to`, `subject` and `body`). If not, stop before anything is written. (EC-MCP-03, EC-MCP-04)
4. Call the tools in the order shown in §4.7, each with `call_timeout_seconds`.
5. Close the session; the server process exits.

Because the server starts over stdio on the same machine, the network and client-token risks of a remote server (EC-SEC-05, EC-MCP-15) don't apply. If the team later runs the server over HTTP, those checks come back into use.

**Note on the MCP Python SDK:** version 2.x of the SDK (installed alongside FastMCP 4.2) uses snake_case field names, such as `result.is_error` and `tool.input_schema`. The pipeline pins the SDK's major version so this can't change unexpectedly.

## 7. Scheduling and operations

**Trigger:** weekly, on Monday at 09:00 IST (03:30 UTC), by a scheduled **GitHub Actions** workflow (§12.4), or from the front end's run button. A scheduled workflow can start a few minutes late. The target week is always the last complete Monday–Sunday week in IST, whatever timezone the scheduler uses. (EC-OPS-05)

The commands below are the local CLI. On Vercel the same actions are back-end endpoints, used from the front end (§12.5).

**Commands:**

| Command | What it does |
| --- | --- |
| `python -m pulse run [--week YYYY-Www]` | A full run. Without `--week`, the last complete IST week. A past week can be re-run on purpose; it updates that week's document and draft. (EC-OPS-02) |
| `python -m pulse run --dry-run` | Everything up to rendering, printing the pulse, with no MCP calls. (EC-OPS-12) |
| `python -m pulse resume <run-id> [--restart]` | Continue a failed run from its last good state (§4.8). (EC-OPS-03) |
| `python -m pulse backfill --from YYYY-Www --to YYYY-Www` | Run several past weeks in order, for example after missed weeks. (EC-OPS-04) |
| `python -m pulse run --force-unlock` | Clear a week lock older than 2 hours left by a crashed run. |
| `python -m pulse run --force-append` / `--force-draft` | Append the week to the document again (marked "revised") or create another draft, on a rerun. |
| `python -m pulse check-mcp` | Start the MCP server, list its tools and validate the MCP config, without writing anything. |

**Start-up checks**, in this order, before any data is read:

1. Config files are valid against their schemas, including ranking weights and the recipient address; errors name the key. (EC-OPS-06, EC-RK-07, EC-MCP-10)
2. Required secrets are present; errors name the variable, never its value. (EC-OPS-07)
3. The Gemini credential works, and the configured models exist. (EC-LLM-09)
4. The MCP pre-flight passes: the Google token file exists, the server starts, and its tools match the allowlist (skipped with `--dry-run`). (EC-MCP-02, EC-MCP-03, EC-MCP-04)
5. The run record can be written (Postgres on Vercel, `output/` locally), so nothing can be published without it. (EC-OPS-08, EC-VER-06)

**Week lock:** each run takes a lock on its week: a row in Postgres with a lease that expires (on Vercel), or `output/locks/<week>.lock` with the process ID (locally). A second run for the same week stops as `LOCKED_OUT`. (EC-OPS-01, EC-VER-03)

**Run record:** each run writes a record (the `runs` table on Vercel, `output/runs/<run-id>.json` locally) with the week, states and timestamps, the ingestion report, taxonomy and prompt versions, token usage against the budget, flags (§3.11), check results, the Doc URL and the draft ID.

**Gap detection:** each run checks whether the previous week has a run record, and raises a `missed_week` flag if not. Missed weeks are filled in by hand with `backfill`. (EC-OPS-04)

**Failure alerts:** a failed run is shown on the front end's runs page, and the endpoint returns an error status that Vercel's logs and alerts pick up. Optionally, the pipeline also creates a "Pulse run failed: <reason>" draft to the same recipient. (EC-OPS-11)

**Observability:** structured JSON logs per step, tagged with the run ID, with no review text; token usage per step from each API response.

**Secrets and security:** secrets come only from environment variables: encrypted Vercel environment variables in production, a local `.env` in development. The Google OAuth token and client file are handled as in §12.6. `.env`, `data/` and `output/` are git-ignored, and a secret-scanning step runs in CI. (EC-SEC-04)

**Runbook:** `docs/runbook.md` explains how to run, resume, backfill, force-unlock, pin the taxonomy, rotate secrets, re-authorize the MCP server with `gmail-docs-mcp auth` and update the CI secret (EC-MCP-02), check the pulse document after a `DOC_UNCERTAIN` run, and what each final state means.

## 8. Proposed repository layout

```
.
├── problem-statement.md
├── architecture.md
├── edge-case-scenarios.md
├── implementation-plan.md
├── package.json           # front end (Next.js), next.config.ts, tsconfig.json
├── src/                   # front end: app/ (page, styles), components/, lib/
├── requirements.txt       # Python dependencies for the Vercel functions
├── api/                   # Vercel Python functions (thin wrappers around pulse/web.py)
│   ├── upload.py          # POST: ingest an export (needs the trigger secret)
│   ├── run_pulse.py       # POST: start the weekly run (needs the trigger secret)
│   └── pulse_latest.py    # GET: the latest pulse
├── scripts/dev_api.py     # serves api/ locally for `npm run dev`
├── config/
│   ├── settings.yaml      # window, ranking weights, thresholds, recipient,
│   │                      # languages, column aliases, Gemini models,
│   │                      # safety settings, token budget
│   ├── themes.json        # current taxonomy (versioned, can be pinned)
│   └── mcp.yaml           # gmail-docs-mcp command, env, doc ID, tool allowlist
├── data/                  # git-ignored
│   ├── raw/               # public review exports, deleted after ingestion
│   └── processed/         # local review store (SQLite); Postgres on Vercel
├── output/                # git-ignored: pulses, runs/, locks/, logs/
├── docs/
│   ├── decisions.md       # answers to the open decisions (§11)
│   └── runbook.md         # how to operate the pipeline
├── pulse/
│   ├── config.py          # config loading and validation
│   ├── credentials.py     # Gemini credential check (values never shown)
│   ├── logs.py            # structured logs, no review text
│   ├── weeks.py           # IST + ISO week utilities
│   ├── models.py          # normalized record, PulseData, run record
│   ├── ingest.py          # ReviewSource adapters, encoding, column mapping
│   ├── privacy.py         # PII scrubber
│   ├── language.py        # language detection, text cleaning
│   ├── store.py           # review store (SQLAlchemy: SQLite / Postgres), window, dedupe
│   ├── llm.py             # the one Gemini client: schemas, retries, budget (Phase 4)
│   ├── prompts/           # versioned prompts and the shared data-not-instructions preamble
│   ├── emotions.py        # the emojis reviewers used, and their tone
│   ├── web.py             # what the API functions do
│   ├── data/names.txt     # name list for the PII scrubber
│   ├── llm.py             # Gemini client (google-genai), schemas, retries, budget
│   ├── prompts/           # versioned prompts
│   ├── themes.py          # discovery + assignment (LLM)
│   ├── rank.py            # statistics, spikes, top-3 selection
│   ├── quotes.py          # quote selection + verbatim check
│   ├── actions.py         # action ideas (LLM)
│   ├── render.py          # template, escaping, word/PII checks
│   ├── templates/         # pulse template
│   ├── deliver.py         # Google Docs + Gmail via gmail-docs-mcp (stdio)
│   ├── runs.py            # run records, states, locks
│   └── cli.py             # run / resume / backfill
└── tests/
    ├── fixtures/          # small anonymized samples, PII test set
    ├── fake_mcp_server.py # same tools and schemas as the team server
    └── ...                # one test per edge case ID
```

## 9. Testing

- **Edge case tests:** every P0 and P1 edge case has at least one test named after its ID, for example `test_ec_pii_05_names_redacted`.
- **Unit tests** for the PII scrubber (a test set of about 150 PII and non-PII strings), the verbatim-quote check (including a property test that every accepted quote is a substring of its source), the word counter, ranking (table-driven, one row per unusual week) and the template (snapshots).
- **Log safety:** a shared fixture fails any test whose log output contains review text or PII patterns.
- **Contract tests** for delivery against a fake MCP server with exactly the same three tools and input schemas as `gmail-docs-mcp`, including `send_email`, so the allowlist can be tested. It records every tool call and can be told to fail the way the real server does: its `Google authentication problem:` and `Google API error <status>:` messages, a timeout after a successful append, a process that won't start.
- **Integration test with the real server, offline:** start the real `gmail-docs-mcp` over stdio with no token, and check that the pipeline's pre-flight and error handling recognize the authentication error. This needs no Google account.
- **Smoke test** against the real server with a signed-in account, a **test** document and a test recipient, run by hand before the first scheduled run.
- **Golden-run test:** a fixed fixture of reviews with the LLM responses recorded, checking the whole pipeline produces a valid pulse.
- **Quality check (manual, first few weeks):** a person reviews theme assignments on a sample of 50 reviews and the usefulness of the action ideas; prompts are tuned from that.

## 10. How the design meets the constraints

| Constraint | Where it is enforced |
| --- | --- |
| Public exports only, no ToS-violating scraping | §3.1: reads export files; no crawler |
| 8–12 weeks of reviews | §3.3: configurable window, 8–12 weeks; shorter history shown honestly |
| At most 5 themes, top 3 in the pulse | §3.4 schema and code check; §3.6 selection, never more than 3 |
| Real, verbatim quotes | §3.7 exact-substring check against stored text; masking of profanity is the only change, and is disclosed |
| 3 action ideas based on themes | §3.8 schema and code checks |
| ≤ 250 words, scannable | §3.9 template, one fixed word count, trimming steps, hard fail |
| No PII in any artifact | §3.1 field allowlist, §3.2 scrubber, §3.7 quote rescan, §3.9 final scan, logs without review text |
| Google Docs and Gmail via MCP | §3.10 and §6; no Google API code in the project |
| Draft email, not sent | §3.10 drafts only; §6.1 and §4.7: `send_email` exists on the server but is not on the pipeline's tool allowlist |

## 11. Open decisions

1. ~~Review source~~ **Answered for now:** a published public snapshot (`make sample-data`). **Still needed:** a source with new reviews every week, before live runs.
2. ~~Team MCP server details~~ **Answered:** `gmail-docs-mcp`, local over stdio, tools confirmed (§6).
3. ~~Language~~ **Answered:** Python 3.11 or newer for the pipeline. Only English reviews are used (§3.3).
4. ~~Recipient~~ **Answered:** `PULSE_RECIPIENT_EMAIL` (an environment variable). Still needed: its value.
5. ~~Docs layout~~ **Answered by the server's tools:** one running document, a section appended per week (§3.10). The document comes from `PULSE_GOOGLE_DOC_ID`; still needed: its value.
6. ~~Gemini model~~ **Answered:** Gemini 2.5 Flash for every step. Reached with `GEMINI_API_KEY` from a paid project (§5).
7. ~~Where scheduled runs happen~~ **Answered:** a weekly **GitHub Actions** workflow (§12.4). Vercel hosts the front end and the API.
8. ~~Front end~~ **Answered:** a one-page Next.js (App Router) dashboard (§12.2).
9. ~~Vercel plan~~ **Answered:** Hobby (free). Its 300 s function limit is why the weekly run is in GitHub Actions.
10. ~~Sign-in for the front end~~ **Answered:** no sign-in; upload and run need `PULSE_TRIGGER_SECRET` (§12.5).
11. **Database:** Neon Postgres through the Vercel Marketplace (assumed), or another Postgres.
12. **`gmail-docs-mcp` install:** installed from git, but the repository is **private**, so Vercel's build and GitHub Actions need read access to it (§12.6).
13. **Dataset for the scheduled run:** a committed dataset was asked for; only a derived, scrubbed file can be committed, after its licence is checked (decisions item 13).

## 12. Deployment on Vercel

The front end and the API are one Vercel project on the **Hobby (free) plan**. The weekly run itself happens in **GitHub Actions**, which has no 300 s limit. Both call the same `pulse/` package the CLI uses.

### 12.1 What runs where

| Part | Where | Notes |
| --- | --- | --- |
| Front end | Vercel: Next.js (App Router), `src/` | One page: overview, detailed summary, upload and run (§12.2). |
| API | Vercel: Python functions, `api/run_pulse.py`, `api/upload.py`, `api/pulse_latest.py` | Thin HTTP wrappers around `pulse/web.py`. |
| Weekly run | GitHub Actions, scheduled `30 3 * * 1` (Monday 09:00 IST) | Uses GitHub Secrets. Can also be started from the front end's run button. |
| Review store, runs, pulses | Postgres (Neon free tier, assumed) from `DATABASE_URL` | Shared by Vercel and GitHub Actions. Required on Vercel (EC-VER-06). |
| Secrets | Vercel environment variables and GitHub Secrets | `GEMINI_API_KEY`, `DATABASE_URL`, `PULSE_TRIGGER_SECRET`, `GOOGLE_CREDENTIALS_JSON`, `GOOGLE_TOKEN_JSON`; settings `PULSE_GOOGLE_DOC_ID`, `PULSE_RECIPIENT_EMAIL`. |

### 12.2 Front end

A single page, dark, with one colour per theme (validated for colour-blind readers). [Design preview](https://claude.ai/artifact/8rHv6QTgrsXGC1k4Hun83f) with example data.

| Part | What it shows or does |
| --- | --- |
| Overview | The finding as the title ("Withdrawals and payments leads this week's reviews"), the top themes highlighted with their shares, key figures (reviews, themes, words of 250, when generated), **how users felt** (the emojis reviewers used and their tone), the themes chart (up to 5) and a card per top theme with its quote and action. |
| Detailed summary | Opens when a theme or card is clicked: that theme's quote, action, numbers and emojis; or the whole pulse with its text as delivered, with Copy. |
| Data and runs | Upload a CSV or JSON export (up to 4 MB, under Vercel's request limit) and start the weekly run. Both need the trigger secret. |

The front end never shows stored review text outside the quotes of published pulses, and offers no export of review data (EC-VER-05).

### 12.3 Runs as resumable steps

The scheduled run in GitHub Actions has no such limit. A run started from the front end runs in a Vercel function, which may last at most 300 s on Hobby; the first run classifies the whole 12-week window and can take longer, so a run is never tied to one invocation (EC-VER-01, EC-VER-02):

1. Each invocation loads the run from Postgres and runs steps of the state machine (§4.8) until about 80% of its time limit has passed.
2. It stops only at a safe point: the end of a state, or the end of an assignment batch, whose results are already saved.
3. If the run isn't finished, it saves its state and returns; the next invocation (from the front end, or the scheduled run) continues it.
4. Delivery (the append and the draft) always happens in one invocation, with the timeouts of §3.10.

### 12.4 The weekly schedule

- A GitHub Actions workflow runs `python -m pulse run` every Monday at 03:30 UTC (09:00 IST), with the secrets above from GitHub Secrets. GitHub's schedule can start a few minutes late; the target week comes from the IST clock, and the week lock and "already delivered" check make a late or repeated run harmless (EC-VER-03).
- Its review data: see decisions item 13. Raw review data is never committed.

### 12.5 API endpoints

| Endpoint | Used by | Does | Needs |
| --- | --- | --- | --- |
| `GET /api/pulse_latest` | Front end | The latest pulse and its themes, or 404 before the first pulse. | nothing: a pulse has no personal data |
| `POST /api/upload` | Front end | Ingests an export sent as the request body (name in `X-Filename`): English only, scrubbed, into the store. Returns the ingestion report, never review text. | `Authorization: Bearer <PULSE_TRIGGER_SECRET>` |
| `POST /api/run_pulse` | Front end | Starts the weekly run. | the same |

The secret is compared in constant time. Without `PULSE_TRIGGER_SECRET` set on the server, upload and run are off (503) (EC-VER-04).

### 12.6 The MCP server on Vercel

The design keeps `gmail-docs-mcp` as a **stdio subprocess**, now started inside the function invocation that delivers:

- The server is installed from git (`gmail-docs-mcp @ git+https://github.com/sajay4224-ai/MCP-server`). The repository is private, so Vercel's build and GitHub Actions need read access (decisions item 14).
- Before delivery, the pipeline writes `GOOGLE_TOKEN_JSON` and `GOOGLE_CREDENTIALS_JSON` to files in a private `/tmp` folder (owner-only), points `GOOGLE_TOKEN_FILE` and `GOOGLE_CLIENT_SECRETS_FILE` at them, starts the server, and deletes the files afterwards, even on failure (EC-VER-08).
- The server refreshes the access token in memory; the refresh token in the environment variable stays valid until someone revokes it. After a revocation, `gmail-docs-mcp auth` is run again on a laptop and the variable is updated (EC-MCP-02).
- **Alternative:** run `gmail-docs-mcp` over HTTP as its own service (FastMCP supports it). That removes the subprocess but brings back the remote-server checks of EC-SEC-05 and EC-MCP-15. Not chosen for now.

### 12.7 What changes in the pipeline

- **No local files:** nothing under `output/`, `data/` or `config/` is written on Vercel. The store, run records, locks, taxonomy and pulses are in Postgres; uploads are in Blob storage; only `/tmp` is used, for the MCP token (EC-VER-06).
- **Connections:** one pooled database connection per invocation, with one retry after a short wait, because Neon can scale to zero (EC-VER-07).
- **Same code locally:** `python -m pulse run` uses SQLite and `data/raw/` on a laptop. Only the storage backends and the entry points differ.
