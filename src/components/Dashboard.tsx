"use client";

import type React from "react";
import { useCallback, useEffect, useState } from "react";
import { fetchLatestPulse } from "@/lib/api";
import { DEMO_PULSE } from "@/lib/demo";
import {
  SEP,
  colorStyle,
  count,
  dateAndTime,
  headline,
  percent,
  themeById,
  weekRange,
} from "@/lib/format";
import type { Pulse } from "@/lib/types";
import { Emotions } from "./Emotions";
import { Operations } from "./Operations";
import { ALL, PulseDetail } from "./PulseDetail";
import { ThemeChart } from "./ThemeChart";

type Load =
  | { state: "loading" }
  | { state: "ready"; pulse: Pulse | null; demo: boolean }
  | {
      state: "error";
    };

const DEMO = process.env.NEXT_PUBLIC_PULSE_DEMO === "1";

export function Dashboard() {
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [selected, setSelected] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const pulse = await fetchLatestPulse();
      if (!pulse && DEMO)
        setLoad({ state: "ready", pulse: DEMO_PULSE, demo: true });
      else setLoad({ state: "ready", pulse, demo: false });
    } catch {
      if (DEMO) setLoad({ state: "ready", pulse: DEMO_PULSE, demo: true });
      else setLoad({ state: "error" });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  function open(id: string) {
    setSelected(id);
    requestAnimationFrame(() =>
      document
        .getElementById("detail")
        ?.scrollIntoView({ behavior: "smooth", block: "start" }),
    );
  }

  const pulse = load.state === "ready" ? load.pulse : null;

  return (
    <>
      <header className="band top">
        <div className="wrap">
          <p className="brand">
            Weekly review pulse <span>{SEP}Groww on Google Play</span>
          </p>
          <nav aria-label="Sections">
            <a href="#overview">Overview</a>
            {pulse && (
              <a href="#detail" onClick={() => setSelected((s) => s ?? ALL)}>
                Detailed summary
              </a>
            )}
            <a href="#run">Data and runs</a>
          </nav>
        </div>
      </header>

      <main>
        <section
          className="band overview"
          id="overview"
          aria-labelledby="page-title"
        >
          <div className="wrap">
            {load.state === "loading" && (
              <p className="kicker">Loading the latest pulse…</p>
            )}
            {load.state === "error" && (
              <div className="empty">
                <h1 id="page-title">The pulse couldn&apos;t be loaded</h1>
                <p>
                  The server didn&apos;t answer. Reload the page in a minute.
                </p>
              </div>
            )}
            {load.state === "ready" && !pulse && (
              <div className="empty">
                <h1 id="page-title">No weekly pulse yet</h1>
                <p>
                  Once a week&apos;s reviews are in and the run has finished,
                  the overview appears here: the top themes, what users said,
                  and three action ideas. Upload an export below, then start a
                  run.
                </p>
              </div>
            )}
            {pulse && (
              <Overview
                pulse={pulse}
                demo={load.state === "ready" && load.demo}
                selected={selected}
                onSelect={open}
              />
            )}
          </div>
        </section>

        {pulse && selected && (
          <PulseDetail
            pulse={pulse}
            selected={selected}
            onSelect={setSelected}
          />
        )}

        <Operations onUploaded={refresh} />
      </main>

      <footer className="band foot">
        <div className="wrap">
          Public Play Store reviews in English only. Quotes are anonymous and
          have personal details removed.
        </div>
      </footer>
    </>
  );
}

function Overview({
  pulse,
  demo,
  selected,
  onSelect,
}: {
  pulse: Pulse;
  demo: boolean;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const over = pulse.word_count > pulse.max_words;
  const [day, time] = dateAndTime(pulse.generated_at);
  return (
    <>
      <div className="hero">
        <div>
          <p className="kicker">
            {pulse.week}
            {SEP}
            {weekRange(pulse.week_start, pulse.week_end)}
            {demo && <span className="tag">Example data</span>}
          </p>
          <h1 id="page-title">{headline(pulse)}</h1>
          <p className="lede">
            {pulse.top_theme_ids
              .map((id) => themeById(pulse, id))
              .filter((t) => t !== undefined)
              .map((t, i, all) => (
                <span key={t.id}>
                  <mark style={colorStyle(pulse.themes, t.id)}>
                    {t.name} {percent(t.share)}
                  </mark>
                  {i < all.length - 2
                    ? ", "
                    : i === all.length - 2
                      ? " and "
                      : ""}
                </span>
              ))}{" "}
            of the week&apos;s <b>{count(pulse.reviews_in_week)}</b> reviews.
          </p>
          <div className="figures">
            <div
              className="figure"
              style={{ "--c": "var(--c1)" } as React.CSSProperties}
            >
              <b>{count(pulse.reviews_in_week)}</b>
              <span>reviews this week</span>
            </div>
            <div
              className="figure"
              style={{ "--c": "var(--c3)" } as React.CSSProperties}
            >
              <b>{pulse.themes.length}</b>
              <span>themes found</span>
            </div>
            <div
              className="figure"
              style={{ "--c": "var(--c4)" } as React.CSSProperties}
            >
              <b className={over ? "over" : undefined}>{pulse.word_count}</b>
              <span>of {pulse.max_words} words</span>
            </div>
            <div
              className="figure"
              style={{ "--c": "var(--c5)" } as React.CSSProperties}
            >
              <b>{day}</b>
              <span>generated {time} IST</span>
            </div>
          </div>
          <Emotions data={pulse.emotions} />
          {pulse.notes.length > 0 && (
            <ul className="notes">
              {pulse.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </div>
        <ThemeChart
          themes={pulse.themes}
          topIds={pulse.top_theme_ids}
          selected={selected}
          onSelect={onSelect}
        />
      </div>

      <div className="summary">
        {pulse.top_theme_ids.map((id, i) => {
          const theme = themeById(pulse, id);
          if (!theme) return null;
          const quote = pulse.quotes.find((q) => q.theme_id === id);
          const action = pulse.actions.find((a) => a.theme_id === id);
          return (
            <button
              type="button"
              className="card"
              key={id}
              style={colorStyle(pulse.themes, id)}
              onClick={() => onSelect(id)}
            >
              <span className="rank">
                <span>
                  #{i + 1}
                  {SEP}
                  {percent(theme.share)} of reviews
                </span>
                {theme.emotions && (
                  <span className="row-emoji">
                    {theme.emotions.top
                      .slice(0, 3)
                      .map((e) => e.emoji)
                      .join("")}
                  </span>
                )}
              </span>
              <h3>{theme.name}</h3>
              {quote && <blockquote>“{quote.text}”</blockquote>}
              {action && (
                <p className="idea">
                  <span className="label">Action</span>
                  {action.text}
                </p>
              )}
              <span className="more">See the details</span>
            </button>
          );
        })}
      </div>
    </>
  );
}
