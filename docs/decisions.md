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
| 6 | Deployment | **Vercel** for both the front end and the back end: Python functions, Vercel Cron, Postgres (Neon assumed) and private Blob storage. | architecture §12 |
| – | Data source type | Public reviews only, read from export files. No scraping. | architecture §3.1 |

## Pending

| # | Decision | Options | Current placeholder | Blocks |
| --- | --- | --- | --- | --- |
| 1b | **Weekly review source** for live runs | A source that gets new reviews every week, in line with the Terms of Service: Groww's own Play Console export (best), or an agreed alternative. Needed before the schedule goes live. | the snapshot above | Phase 11 |
| 2b | **How Gemini is reached** | A Gemini API key from a **paid**, billing-enabled project, or Vertex AI. Never a free-tier key (EC-LLM-11). | `backend: developer` | Phase 4 |
| 4 | **Draft recipient** (address or alias) | – | empty in `config/mcp.yaml`, which fails validation on purpose | Phase 11 |
| 7 | **Front end** scope and framework | The proposal in architecture §12.2; Next.js is the usual choice on Vercel. | – | Phase 13 |
| 8 | **Vercel plan** | Hobby (300 s per invocation, cron once a day, up to 59 minutes late) or Pro (up to 800 s, precise cron). | – | Phase 11 |
| 9 | **Front-end sign-in** | Vercel deployment protection, or Google sign-in with an allowlist. | – | Phase 13 |
| 10 | **`gmail-docs-mcp` in Vercel's build** | Vercel must be able to install the server repository (public, or with a deploy token); otherwise run it over HTTP as its own service. | – | Phase 11 |
| – | **Running pulse document** URL | Created once in Google Docs with the account the MCP server signs in with. | empty in `config/mcp.yaml`, which fails validation on purpose | Phase 11 |
