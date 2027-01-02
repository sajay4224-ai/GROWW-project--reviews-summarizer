# Decisions

Answers to the open decisions in [architecture.md](../architecture.md) §11 and Phase 0 of the [implementation plan](../implementation-plan.md). Update this file when a decision is made or changes.

## Settled

| # | Decision | Answer | Where it's used |
| --- | --- | --- | --- |
| – | MCP server | The team's own [`gmail-docs-mcp`](https://github.com/sajay4224-ai/MCP-server), run locally over stdio. Tools confirmed: `append_to_google_doc`, `create_gmail_draft` (used) and `send_email` (never used). Installed in Phase 11, after the pipeline is built. | architecture §6, `config/mcp.yaml` |
| – | Google Docs layout | One running document, with a section appended per week. (The server can only append to an existing document.) | architecture §3.10 |
| – | LLM provider | Google Gemini, through the Gen AI SDK (`google-genai`). | architecture §5, `config/settings.yaml` → `llm` |
| 2a | Gemini model | **Gemini 2.5 Flash** (`gemini-2.5-flash`) for every step: theme discovery, assignment, quotes and actions. | `config/settings.yaml` → `llm.models` |
| 1 | Review source (for now) | A **published public snapshot**: `groww_reviews_final.csv` from [somya-gupta0606/groww-review-intelligence](https://github.com/somya-gupta0606/groww-review-intelligence), 10,269 India-store English reviews from 28 Sep to 20 Dec 2026. It was the newest published Groww file found. Download with `make sample-data`; it goes to `data/raw/`, which git ignores. Caveats: no licence is stated, it was probably scraped, and it never gets new reviews. It is fine for building and testing, but each run against it is flagged as a stale export. | `Makefile`, `data/raw/` |
| 3 | Language | Python, version 3.11 or newer. CI tests 3.11 and 3.13. | `pyproject.toml` |
| 3b | Review language | **English only.** Reviews in any other language, Hinglish and romanized Bengali included, are dropped at ingestion and never stored or counted. | `config/settings.yaml` → `filtering.languages` |
| 6 | Deployment | **Vercel Hobby (free)** for the Next.js front end and the Python functions in `api/` (`run_pulse.py`, `upload.py`, `pulse_latest.py`). The **weekly run happens in GitHub Actions**, on a schedule with GitHub Secrets, which avoids Hobby's 300 s function limit and its imprecise cron. | architecture §12 |
| 7 | Front end | **One-page Next.js (App Router) dashboard**: an overview (headline finding, key figures, themes chart, the emojis reviewers used), a detailed summary per theme or for the whole pulse, CSV/JSON upload, and a run button. Dark theme, one validated colour per theme. Design preview: [Weekly review pulse preview](https://claude.ai/artifact/8rHv6QTgrsXGC1k4Hun83f) (private to its owner until shared). | `src/`, `package.json` |
| 9 | Front-end protection | **No sign-in.** Upload and run need the **`PULSE_TRIGGER_SECRET`**, typed into the page and sent as `Authorization: Bearer …`; it is never in the front end's code. The pulse itself is readable without it, since it holds no personal data. | `pulse/web.py` |
| 10 | MCP server on Vercel | Installed from git (`gmail-docs-mcp @ git+https://github.com/sajay4224-ai/MCP-server`). `GOOGLE_CREDENTIALS_JSON` and `GOOGLE_TOKEN_JSON` env vars are written to private files in `/tmp` just for delivery, then deleted; tools are called over stdio. **Caveat:** that repository is **private**, so Vercel's build and GitHub Actions need read access to it (a deploy key or token), or the server must be made installable another way. | architecture §12.6 |
| 11 | Delivery settings | `PULSE_GOOGLE_DOC_ID` (the running document) and `PULSE_RECIPIENT_EMAIL` (comma-separated for several) come from environment variables and override `config/mcp.yaml`. | `pulse/config.py` |
| 2b | How Gemini is reached | **`GEMINI_API_KEY`** (Gemini Developer API through `google-genai`), from a paid, billing-enabled project. | `pulse/credentials.py`, `pulse/llm.py` |
| 12 | Emojis | The pulse shows the emojis reviewers used (counted once per review, skin tones merged) and their tone, for the week and per theme. | `pulse/emotions.py` |
| – | Data source type | Public reviews only, read from export files. No scraping. | architecture §3.1 |

## Pending

| # | Decision | Options | Current placeholder | Blocks |
| --- | --- | --- | --- | --- |
| 1b | **Weekly review source** for live runs | A source that gets new reviews every week, in line with the Terms of Service: Groww's own Play Console export (best), or an agreed alternative. Needed before the schedule goes live. | the snapshot above | Phase 11 |
| 13 | **Dataset for the GitHub Actions run** | Asked for: a committed dataset file. **Not committed yet:** the raw snapshot has no licence and keeps review text as published, and the project rule is that no raw review data goes into git (EC-PII-12). Proposal: commit only a derived file (English only, scrubbed, no review IDs or links), after the snapshot's licence is checked; or have the workflow download the snapshot at run time (`make sample-data`). | none | Phase 11 |
| 14 | **Access to the private MCP server repository** from Vercel and GitHub Actions | A read-only deploy key or token stored as a secret, or publishing the server as a package. | none | Phase 11 |
| – | **Values for the delivery settings** | `PULSE_GOOGLE_DOC_ID` and `PULSE_RECIPIENT_EMAIL` themselves. | not set | Phase 11 |
