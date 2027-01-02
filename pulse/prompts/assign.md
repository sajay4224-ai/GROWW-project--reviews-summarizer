---
name: assign
version: 1
---
Task: give each review exactly one theme from the list, and its sentiment.

Rules:
- Pick the theme for the review's main point. If a review mentions two topics, pick the one it complains or talks about most.
- Use "unassigned" only when no theme fits, for example a review with no clear topic ("nice", "worst app") or one about something outside every theme.
- Sentiment comes from what the review says, not its star rating: positive, negative, mixed (clearly both) or neutral (neither).
- Return one entry for every review, with the review's id exactly as given, and a theme id exactly as listed (or "unassigned").
