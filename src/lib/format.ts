import type React from "react";
import type { Pulse, Theme, Trend } from "./types";

export const percent = (share: number) => `${Math.round(share * 100)}%`;

export const count = (n: number) => n.toLocaleString("en-IN");

/** "14–20 Dec 2026". Date-only strings are read as calendar dates, not UTC instants. */
export function weekRange(start: string, end: string): string {
  const [ys, ms, ds] = start.split("-").map(Number);
  const [ye, me, de] = end.split("-").map(Number);
  const month = (m: number) =>
    new Date(2000, m - 1, 1).toLocaleString("en-IN", { month: "short" });
  if (ys === ye && ms === me) return `${ds}–${de} ${month(me)} ${ye}`;
  if (ys === ye) return `${ds} ${month(ms)} – ${de} ${month(me)} ${ye}`;
  return `${ds} ${month(ms)} ${ys} – ${de} ${month(me)} ${ye}`;
}

/** Separator between parts of a label, with spaces that don't collapse. */
export const SEP = "\u2002·\u2002";

/** ["21 Dec", "09:02"], in IST. */
export function dateAndTime(iso: string): [string, string] {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return [iso, ""];
  const zone = { timeZone: "Asia/Kolkata" } as const;
  return [
    date.toLocaleDateString("en-IN", {
      day: "numeric",
      month: "short",
      ...zone,
    }),
    date.toLocaleTimeString("en-IN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      ...zone,
    }),
  ];
}

export function trendLabel(trend: Trend): string {
  if (trend === "up") return "Rising";
  if (trend === "down") return "Falling";
  if (trend === "flat") return "Steady";
  return "New";
}

export function themeById(pulse: Pulse, id: string): Theme | undefined {
  return pulse.themes.find((t) => t.id === id);
}

/** The finding, used as the page title: the biggest theme this week. */
export function headline(pulse: Pulse): string {
  const top = themeById(pulse, pulse.top_theme_ids[0]) ?? pulse.themes[0];
  if (!top) return `No clear theme in week ${pulse.week}`;
  return `${top.name} leads this week's reviews`;
}

/** The pulse as plain text, as it goes to the Google Doc and the email draft. */
export function pulseText(pulse: Pulse): string {
  const lines = [
    `Groww weekly review pulse, ${pulse.week} (${weekRange(pulse.week_start, pulse.week_end)})`,
    `${count(pulse.reviews_in_week)} reviews this week`,
    "",
    "Top themes",
  ];
  pulse.top_theme_ids.forEach((id, i) => {
    const theme = themeById(pulse, id);
    if (theme)
      lines.push(`${i + 1}. ${theme.name}: ${percent(theme.share)} of reviews`);
  });
  lines.push("", "What users said");
  for (const quote of pulse.quotes)
    lines.push(`"${quote.text}" (${quote.rating}★)`);
  lines.push("", "Action ideas");
  pulse.actions.forEach((action, i) => lines.push(`${i + 1}. ${action.text}`));
  return lines.join("\n");
}

/**
 * A theme's colour. It follows the theme, not its rank: themes are given the five
 * slots in the order of their ids, so a theme keeps its colour when the ranking changes.
 */
export function themeColor(themes: Theme[], id: string): string {
  const ids = themes.map((t) => t.id).sort();
  const slot = Math.max(ids.indexOf(id), 0) % 5;
  return `var(--c${slot + 1})`;
}

/** Inline style that sets a theme's colour for an element and its children. */
export function colorStyle(themes: Theme[], id: string): React.CSSProperties {
  return { "--c": themeColor(themes, id) } as React.CSSProperties;
}
