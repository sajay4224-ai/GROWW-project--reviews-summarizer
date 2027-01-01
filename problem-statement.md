# Problem Statement: Groww Weekly Review Pulse

## Context

This project is for the **Groww** platform: *Groww Stocks, Mutual Fund, IPO* on Google Play.

- Play Store listing: <https://play.google.com/store/apps/details?id=com.nextbillion.groww&hl=en_IN>

## Goal

Turn raw mobile-store feedback into a **weekly pulse** the team can scan in minutes. It should show:

- **what users care about**,
- **what they actually said**, and
- **what to do next**.

The reviews are already public. The job is to **aggregate, theme, summarize and deliver** that insight through familiar tools: **Google Docs** for the written pulse, and **Gmail** for a draft email you can send yourself. You should not have to handle credentials or REST wiring yourself.

## End-to-End Flow (Definition of Done)

1. **Pull** recent Play Store reviews for the product, within the constraints below.
2. **Cluster** them into a small set of themes and write a one-page weekly note.
3. **Publish** that note where stakeholders can read it (Google Docs).
4. **Draft** an email to yourself (or an alias) that contains the pulse or links to it (Gmail).

## Deliverables

The **weekly one-page pulse** must include:

- **Top themes**: what people talk about most.
- **Real user quotes**: verbatim snippets from reviews. No invented wording.
- **Three action ideas**: concrete next steps based on the themes.

Finally, **create a draft email to yourself** that contains this weekly note or clearly points to it.

## Who This Helps

| Audience            | Why                                                        |
| ------------------- | ---------------------------------------------------------- |
| Product / Growth    | Prioritize fixes and improvements from real signals        |
| Support             | Align messaging with what users are actually saying        |
| Leadership          | One-page health check without drowning in raw reviews      |

## What You Must Build

1. **Import reviews** from roughly the **last 8–12 weeks**. Use whatever fields the export provides, such as rating, title, text and date.
2. **Group reviews into at most 5 themes**. Examples: onboarding, KYC, payments, statements, withdrawals. Pick what fits the product.
3. **Generate a weekly one-page note** with:
   - the **top 3 themes** (chosen from your themes as appropriate),
   - **3 user quotes**, and
   - **3 action ideas**.
4. **Draft an email** containing the note, addressed to yourself or an alias.

## Integrations: Google Docs & Gmail via MCP

Use **MCP (Model Context Protocol) servers** for Google Docs and Gmail, for example to create or update the pulse document and to create the draft email. Do **not** integrate the Google APIs directly: a custom OAuth client plus REST client code must not be the main integration path.

MCP servers expose tools that an agent or app can call. Using that pattern keeps Docs and Gmail consistent with the course tooling and avoids duplicating auth and HTTP plumbing.

> Choose the MCP servers or connectors your environment provides for Docs and Gmail. The requirement is **MCP-first**, not "call the Google APIs manually."

## Key Constraints

- **Reviews:** Use **public review exports only**. No scraping behind store logins and no automation that violates the store's Terms of Service.
- **Themes:** Cluster into **at most 5 themes**. The written pulse highlights the **top 3**.
- **Length:** Keep the note scannable and **≤ 250 words** where applicable.
- **Privacy:** Include **no PII** in any artifact: no usernames, emails, device IDs or other data that identifies a reviewer. Quotes must be anonymous, with identifying details removed as needed.
