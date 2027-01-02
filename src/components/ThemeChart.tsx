"use client";

import { useState } from "react";
import { SEP, colorStyle, count, percent, trendLabel } from "@/lib/format";
import type { Theme } from "@/lib/types";

interface Props {
  themes: Theme[];
  topIds: string[];
  selected: string | null;
  onSelect: (id: string) => void;
}

/** Share of the week's reviews per theme: one series, so one colour and no legend. */
export function ThemeChart({ themes, topIds, selected, onSelect }: Props) {
  const [asTable, setAsTable] = useState(false);
  const max = Math.max(...themes.map((t) => t.share), 0.0001);

  return (
    <section className="chart" aria-labelledby="chart-title">
      <div className="chart-head">
        <div>
          <h2 id="chart-title">Themes this week</h2>
          <p>
            Share of the week&apos;s reviews. Select a theme for its details.
          </p>
        </div>
        <button
          className="link-button"
          type="button"
          onClick={() => setAsTable(!asTable)}
        >
          {asTable ? "Show as chart" : "Show as table"}
        </button>
      </div>

      {asTable ? (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Theme</th>
                <th className="num">Reviews</th>
                <th className="num">Share</th>
                <th>Trend</th>
              </tr>
            </thead>
            <tbody>
              {themes.map((t) => (
                <tr key={t.id} style={colorStyle(themes, t.id)}>
                  <td>
                    <button
                      className="link-button"
                      type="button"
                      onClick={() => onSelect(t.id)}
                    >
                      <span className="dot" />
                      {t.name}
                    </button>
                  </td>
                  <td className="num">{count(t.reviews)}</td>
                  <td className="num">{percent(t.share)}</td>
                  <td>{trendLabel(t.trend)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <ol className="rows">
          {themes.map((t) => {
            const rank = topIds.indexOf(t.id);
            return (
              <li key={t.id} style={colorStyle(themes, t.id)}>
                <button
                  type="button"
                  className="row"
                  aria-pressed={selected === t.id}
                  onClick={() => onSelect(t.id)}
                >
                  <span className="row-name">
                    {t.name}
                    {rank >= 0 && (
                      <span className="pill">#{rank + 1} in the pulse</span>
                    )}
                    <span className="trend">{trendLabel(t.trend)}</span>
                  </span>
                  <span className="row-value">{percent(t.share)}</span>
                  <span className="track" aria-hidden="true">
                    <span
                      className="fill"
                      style={{ width: `${(t.share / max) * 100}%` }}
                    />
                  </span>
                  <span className="tip" role="presentation">
                    {count(t.reviews)} reviews{SEP}
                    {percent(t.share)}
                    {SEP}
                    {trendLabel(t.trend)}
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
