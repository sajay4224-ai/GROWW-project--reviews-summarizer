import { count, percent } from "@/lib/format";
import type { Emotions as EmotionsData } from "@/lib/types";

const TONES = [
  { key: "positive", label: "Positive", color: "var(--c1)" },
  { key: "mixed", label: "Mixed", color: "#8a93a6" },
  { key: "neutral", label: "Neutral", color: "#4b5466" },
  { key: "negative", label: "Negative", color: "var(--c2)" },
] as const;

/** "How users felt": the emojis reviewers used, and the tone they carry. */
export function Emotions({
  data,
  title = "How users felt",
  small = false,
}: {
  data: EmotionsData | null;
  title?: string;
  small?: boolean;
}) {
  if (!data || data.reviews_with_emoji === 0) return null;
  return (
    <section className="moods" aria-label={title}>
      <div className="moods-head">
        <h3>{title}</h3>
        <p>
          {count(data.reviews_with_emoji)} of {count(data.reviews)} reviews used
          emojis
        </p>
      </div>
      <ul className={small ? "emojis small" : "emojis"}>
        {data.top.map((e) => (
          <li key={e.emoji} title={`${e.reviews} reviews used ${e.emoji}`}>
            <span className="e" role="img" aria-label={`${e.tone} emoji`}>
              {e.emoji}
            </span>
            <span>{count(e.reviews)}</span>
          </li>
        ))}
      </ul>
      <div className="mood-split" role="img" aria-label={toneText(data)}>
        {TONES.filter((t) => data.tone[t.key] > 0).map((t) => (
          <span
            key={t.key}
            style={{ width: `${data.tone[t.key] * 100}%`, background: t.color }}
          />
        ))}
      </div>
      <div className="mood-legend">
        {TONES.filter((t) => data.tone[t.key] > 0).map((t) => (
          <span key={t.key}>
            <span className="dot" style={{ background: t.color }} />
            {t.label} {percent(data.tone[t.key])}
          </span>
        ))}
      </div>
    </section>
  );
}

function toneText(data: EmotionsData): string {
  return TONES.map((t) => `${t.label} ${percent(data.tone[t.key])}`).join(", ");
}
