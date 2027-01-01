# Decisions

Answers to the open decisions in [architecture.md](../architecture.md) §11 and Phase 0 of the [implementation plan](../implementation-plan.md). Update this file when a decision is made or changes.

## Settled

| # | Decision | Answer | Where it's used |
| --- | --- | --- | --- |
| – | MCP server | The team's own [`gmail-docs-mcp`](https://github.com/sajay4224-ai/MCP-server), run locally over stdio. Tools confirmed: `append_to_google_doc`, `create_gmail_draft` (used) and `send_email` (never used). Installed in Phase 11, after the pipeline is built. | architecture §6, `config/mcp.yaml` |
| – | Google Docs layout | One running document, with a section appended per week. (The server can only append to an existing document.) | architecture §3.10 |
| – | LLM provider | Google Gemini, through the Gen AI SDK (`google-genai`). | architecture §5, `config/settings.yaml` → `llm` |
| 2a | Gemini model | **Gemini 2.5 Flash** (`gemini-2.5-flash`) for every step: theme discovery, assignment, quotes and actions. | `config/settings.yaml` → `llm.models` |
| 3 | Language | Python, version 3.11 or newer. CI tests 3.11 and 3.13. | `pyproject.toml` |
| – | Data source type | Public reviews only, read from export files. No scraping. | architecture §3.1 |

## Pending

| # | Decision | Options | Current placeholder | Blocks |
| --- | --- | --- | --- | --- |
| 1 | **Review source**: a published public dataset (chosen). Which one, and how it is refreshed each week | No Groww dataset was found on Kaggle, Hugging Face or Mendeley. The only published Groww review files are CSVs in other people's public GitHub repositories: one-off scrapes with unclear licences that don't update weekly. | none | Phase 1 (building against a real sample) |
| 2b | **How Gemini is reached** | A Gemini API key from a **paid**, billing-enabled project, or Vertex AI. Never a free-tier key (EC-LLM-11). | `backend: developer` | Phase 4 |
| 4 | **Draft recipient** (address or alias) | – | empty in `config/mcp.yaml`, which fails validation on purpose | Phase 11 |
| 5 | **Where scheduled runs happen** | A team member's machine (the MCP server's Google token is already there), or CI (token stored as a CI secret). | – | Phase 11 |
| – | **Running pulse document** URL | Created once in Google Docs with the account the MCP server signs in with. | empty in `config/mcp.yaml`, which fails validation on purpose | Phase 11 |
