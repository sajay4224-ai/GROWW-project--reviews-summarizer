import type { Pulse } from "./types";

// Made-up example, shown only when NEXT_PUBLIC_PULSE_DEMO=1 and no real pulse
// exists yet. It is labelled "Example data" on the page. No real review text.
export const DEMO_PULSE: Pulse = {
  week: "2026-W51",
  week_start: "2026-12-14",
  week_end: "2026-12-20",
  generated_at: "2026-12-21T09:02:00+05:30",
  reviews_in_week: 724,
  word_count: 214,
  max_words: 250,
  themes: [
    {
      id: "withdrawals",
      name: "Withdrawals and payments",
      reviews: 96,
      share: 0.27,
      trend: "up",
      emotions: {
        reviews: 96,
        reviews_with_emoji: 21,
        top: [
          { emoji: "😡", reviews: 9, tone: "negative" },
          { emoji: "😭", reviews: 5, tone: "negative" },
          { emoji: "👎", reviews: 4, tone: "negative" },
          { emoji: "🙏", reviews: 3, tone: "positive" },
        ],
        tone: { positive: 0.14, negative: 0.76, mixed: 0.05, neutral: 0.05 },
      },
    },
    {
      id: "support",
      name: "Customer support",
      reviews: 81,
      share: 0.23,
      trend: "flat",
      emotions: {
        reviews: 81,
        reviews_with_emoji: 17,
        top: [
          { emoji: "😤", reviews: 6, tone: "negative" },
          { emoji: "🤬", reviews: 4, tone: "negative" },
          { emoji: "👎", reviews: 4, tone: "negative" },
          { emoji: "🙄", reviews: 3, tone: "negative" },
        ],
        tone: { positive: 0.06, negative: 0.88, mixed: 0.0, neutral: 0.06 },
      },
    },
    {
      id: "charges",
      name: "Charges and brokerage",
      reviews: 68,
      share: 0.19,
      trend: "down",
      emotions: {
        reviews: 68,
        reviews_with_emoji: 12,
        top: [
          { emoji: "😒", reviews: 4, tone: "negative" },
          { emoji: "🤔", reviews: 3, tone: "neutral" },
          { emoji: "💸", reviews: 3, tone: "neutral" },
          { emoji: "👎", reviews: 2, tone: "negative" },
        ],
        tone: { positive: 0.0, negative: 0.67, mixed: 0.0, neutral: 0.33 },
      },
    },
    {
      id: "app_performance",
      name: "App speed and crashes",
      reviews: 61,
      share: 0.17,
      trend: "up",
      emotions: {
        reviews: 61,
        reviews_with_emoji: 10,
        top: [
          { emoji: "😩", reviews: 4, tone: "negative" },
          { emoji: "🐢", reviews: 3, tone: "neutral" },
          { emoji: "👍", reviews: 2, tone: "positive" },
        ],
        tone: { positive: 0.2, negative: 0.6, mixed: 0.1, neutral: 0.1 },
      },
    },
    {
      id: "kyc",
      name: "KYC and onboarding",
      reviews: 49,
      share: 0.14,
      trend: null,
      emotions: {
        reviews: 49,
        reviews_with_emoji: 8,
        top: [
          { emoji: "😕", reviews: 3, tone: "negative" },
          { emoji: "⏳", reviews: 3, tone: "neutral" },
          { emoji: "👍", reviews: 2, tone: "positive" },
        ],
        tone: { positive: 0.25, negative: 0.5, mixed: 0.0, neutral: 0.25 },
      },
    },
  ],
  top_theme_ids: ["withdrawals", "support", "charges"],
  quotes: [
    {
      theme_id: "withdrawals",
      text: "Example: money left my account but the order never went through.",
      rating: 1,
    },
    {
      theme_id: "support",
      text: "Example: the chat closes my ticket without an answer.",
      rating: 2,
    },
    {
      theme_id: "charges",
      text: "Example: I can't tell which charge was taken for what.",
      rating: 2,
    },
  ],
  actions: [
    {
      theme_id: "withdrawals",
      text: "Show the status and expected time of every pending withdrawal.",
    },
    {
      theme_id: "support",
      text: "Keep tickets open until the customer confirms the fix.",
    },
    {
      theme_id: "charges",
      text: "Add a per-order breakdown of brokerage and taxes.",
    },
  ],
  // The week's emoji counts are real: 2026-W51 of the public snapshot.
  emotions: {
    reviews: 724,
    reviews_with_emoji: 115,
    top: [
      { emoji: "👍", reviews: 73, tone: "positive" },
      { emoji: "👌", reviews: 11, tone: "positive" },
      { emoji: "😊", reviews: 10, tone: "positive" },
      { emoji: "💯", reviews: 6, tone: "positive" },
      { emoji: "🙂", reviews: 4, tone: "positive" },
      { emoji: "✅", reviews: 3, tone: "positive" },
      { emoji: "🌟", reviews: 2, tone: "positive" },
      { emoji: "👏", reviews: 2, tone: "positive" },
    ],
    tone: { positive: 0.939, negative: 0.052, mixed: 0.0, neutral: 0.009 },
  },
  notes: ["Example data: no pulse has been generated yet."],
  doc_url: null,
};
