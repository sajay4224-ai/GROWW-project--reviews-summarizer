"use client";

import { useEffect, useRef, useState } from "react";
import {
  SEP,
  colorStyle,
  count,
  percent,
  pulseText,
  themeById,
  trendLabel,
  weekRange,
} from "@/lib/format";
import { Emotions } from "./Emotions";
import type { Pulse } from "@/lib/types";

export const ALL = "all";

interface Props {
  pulse: Pulse;
  selected: string; // a theme id, or ALL
  onSelect: (id: string) => void;
}

/** The detailed summary: the whole pulse, or one theme with its quotes and actions. */
export function PulseDetail({ pulse, selected, onSelect }: Props) {
  const [copied, setCopied] = useState(false);
  const tabs = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Keep the selected tab in sight when the row of tabs scrolls (phones).
    const on = tabs.current?.querySelector<HTMLElement>(
      '[aria-selected="true"]',
    );
    if (tabs.current && on) tabs.current.scrollLeft = on.offsetLeft - 16;
  }, [selected]);
  const theme = selected === ALL ? undefined : themeById(pulse, selected);
  const inPulse = theme ? pulse.top_theme_ids.includes(theme.id) : true;
  const ids = theme ? [theme.id] : pulse.top_theme_ids;
  const text = pulseText(pulse);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  return (
    <section
      className="band detail"
      id="detail"
      aria-labelledby="detail-title"
      style={theme ? colorStyle(pulse.themes, theme.id) : undefined}
    >
      <div className="wrap">
        <div className="detail-head">
          <div>
            <p className="kicker">
              Detailed summary{SEP}
              {pulse.week}
              {SEP}
              {weekRange(pulse.week_start, pulse.week_end)}
            </p>
            <h2 id="detail-title">
              {theme && <span className="dot" />}
              {theme ? theme.name : "The full weekly pulse"}
            </h2>
          </div>
          {pulse.doc_url && (
            <a
              className="link-button"
              href={pulse.doc_url}
              target="_blank"
              rel="noreferrer"
            >
              Open in Google Docs
            </a>
          )}
        </div>

        <div
          className="tabs"
          role="tablist"
          aria-label="Pulse sections"
          ref={tabs}
        >
          <button
            type="button"
            role="tab"
            aria-selected={selected === ALL}
            onClick={() => onSelect(ALL)}
          >
            Whole pulse
          </button>
          {pulse.themes.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={selected === t.id}
              style={colorStyle(pulse.themes, t.id)}
              onClick={() => onSelect(t.id)}
            >
              <span className="dot" />
              {t.name}
            </button>
          ))}
        </div>

        <div className="detail-grid">
          <div>
            {!inPulse && (
              <p className="status">
                This theme isn&apos;t in the top 3, so the pulse has no quote or
                action for it.
              </p>
            )}
            {ids.map((id, i) => {
              const t = themeById(pulse, id);
              if (!t) return null;
              const quotes = pulse.quotes.filter((q) => q.theme_id === id);
              const actions = pulse.actions.filter((a) => a.theme_id === id);
              if (theme && !inPulse) return null;
              return (
                <article
                  className="section"
                  key={id}
                  style={colorStyle(pulse.themes, id)}
                >
                  <div className="section-title">
                    <h3>
                      {!theme && <span className="dot" />}
                      {theme ? "What users said" : `${i + 1}. ${t.name}`}
                    </h3>
                    <span className="row-value">
                      <mark>{percent(t.share)}</mark>
                      {SEP}
                      {count(t.reviews)} reviews
                    </span>
                  </div>
                  {quotes.map((q, j) => (
                    <blockquote className="quote" key={j}>
                      {q.text}
                      <footer>
                        {q.rating} out of 5 stars{SEP}anonymous Play Store
                        review
                      </footer>
                    </blockquote>
                  ))}
                  {actions.map((a, j) => (
                    <p className="action" key={j}>
                      <span className="label">Action</span>
                      {a.text}
                    </p>
                  ))}
                </article>
              );
            })}
            {!theme && (
              <article className="section">
                <div className="section-title">
                  <h3>As delivered</h3>
                  <button className="link-button" type="button" onClick={copy}>
                    {copied ? "Copied" : "Copy text"}
                  </button>
                </div>
                <p className="plain">{text}</p>
              </article>
            )}
          </div>

          <div className="side">
            <dl className="facts">
              {theme ? (
                <>
                  <div>
                    <dt>Reviews</dt>
                    <dd>{count(theme.reviews)}</dd>
                  </div>
                  <div>
                    <dt>Share of the week</dt>
                    <dd className="hi">{percent(theme.share)}</dd>
                  </div>
                  <div>
                    <dt>Trend</dt>
                    <dd>{trendLabel(theme.trend)}</dd>
                  </div>
                  <div>
                    <dt>In the pulse</dt>
                    <dd>
                      {inPulse
                        ? `Yes, #${pulse.top_theme_ids.indexOf(theme.id) + 1}`
                        : "No"}
                    </dd>
                  </div>
                </>
              ) : (
                <>
                  <div>
                    <dt>Week</dt>
                    <dd>{pulse.week}</dd>
                  </div>
                  <div>
                    <dt>Reviews</dt>
                    <dd>{count(pulse.reviews_in_week)}</dd>
                  </div>
                  <div>
                    <dt>Themes found</dt>
                    <dd>{pulse.themes.length}</dd>
                  </div>
                  <div>
                    <dt>Length</dt>
                    <dd>
                      {pulse.word_count} of {pulse.max_words} words
                    </dd>
                  </div>
                  <div>
                    <dt>Quotes and actions</dt>
                    <dd>
                      {pulse.quotes.length} and {pulse.actions.length}
                    </dd>
                  </div>
                </>
              )}
            </dl>
            <Emotions
              data={theme ? theme.emotions : pulse.emotions}
              title={
                theme ? "Emojis in these reviews" : "How users felt this week"
              }
              small
            />
          </div>
        </div>
      </div>
    </section>
  );
}
