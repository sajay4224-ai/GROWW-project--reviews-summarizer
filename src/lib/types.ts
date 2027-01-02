// The shapes returned by the Python API (pulse/web.py). Keep in step with it.

export type Trend = "up" | "down" | "flat" | null;

export type Tone = "positive" | "negative" | "neutral";

export interface EmojiCount {
  emoji: string;
  reviews: number; // reviews that used it at least once
  tone: Tone;
}

/** The emojis reviewers used (pulse/emotions.py). */
export interface Emotions {
  reviews: number;
  reviews_with_emoji: number;
  top: EmojiCount[];
  tone: { positive: number; negative: number; mixed: number; neutral: number }; // shares
}

export interface Theme {
  id: string;
  name: string;
  reviews: number; // reviews in the pulse week with this theme
  share: number; // 0..1 of the week's themed reviews
  trend: Trend; // against the previous weeks; null when there isn't enough history
  emotions: Emotions | null; // emojis in this theme's reviews
}

export interface Quote {
  theme_id: string;
  text: string; // verbatim, PII-scrubbed and checked
  rating: number;
}

export interface Action {
  theme_id: string;
  text: string;
}

export interface Pulse {
  week: string; // ISO week, e.g. 2026-W51
  week_start: string; // YYYY-MM-DD (Monday, IST)
  week_end: string; // YYYY-MM-DD (Sunday, IST)
  generated_at: string; // ISO timestamp
  reviews_in_week: number;
  word_count: number;
  max_words: number; // 250
  themes: Theme[]; // at most 5, largest first
  top_theme_ids: string[]; // the (up to) 3 in the pulse
  quotes: Quote[];
  actions: Action[];
  emotions: Emotions | null; // emojis in the whole week's reviews
  notes: string[]; // e.g. "Only 2 themes this week", "Stale export"
  doc_url: string | null;
}

export interface IngestionReport {
  rows_read: number;
  rows_kept: number;
  skipped: Record<string, number>;
  invalid_share: number;
  newest_review: string | null;
  flags: string[];
}

export interface UploadResult {
  ingestion: IngestionReport;
  store: {
    inserted: number;
    updated: number;
    unchanged: number;
    older_ignored: number;
  };
  reviews_stored: number;
}
