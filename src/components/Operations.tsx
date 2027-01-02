"use client";

import { useId, useState } from "react";
import {
  ApiError,
  MAX_UPLOAD_BYTES,
  triggerRun,
  uploadExport,
} from "@/lib/api";
import { count } from "@/lib/format";
import type { UploadResult } from "@/lib/types";

type Status = { kind: "ok" | "error" | "busy"; text: string } | null;

const REASONS: Record<string, string> = {
  other_language: "not in English",
  out_of_window: "too old",
  duplicate: "duplicates",
  malformed_row: "malformed rows",
};

function describe(result: UploadResult): string {
  const { ingestion, store } = result;
  const dropped = Object.entries(ingestion.skipped)
    .filter(([, n]) => n > 0)
    .map(
      ([reason, n]) =>
        `${count(n)} ${REASONS[reason] ?? reason.replaceAll("_", " ")}`,
    );
  return [
    `Read ${count(ingestion.rows_read)} rows, kept ${count(ingestion.rows_kept)} English reviews.`,
    dropped.length ? `Dropped: ${dropped.join(", ")}.` : "",
    `${count(store.inserted)} new, ${count(store.updated)} updated, ${count(store.unchanged)} unchanged.`,
    `${count(result.reviews_stored)} reviews stored in total.`,
    ingestion.flags.length
      ? `Flags: ${ingestion.flags.join(", ").replaceAll("_", " ")}.`
      : "",
  ]
    .filter(Boolean)
    .join(" ");
}

function message(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "The trigger secret is wrong.";
    return error.message;
  }
  return "Couldn't reach the server. Try again.";
}

/** Upload an export and start a run. Both need the trigger secret, kept in memory only. */
export function Operations({ onUploaded }: { onUploaded: () => void }) {
  const ids = { secret: useId(), file: useId() };
  const [secret, setSecret] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [upload, setUpload] = useState<Status>(null);
  const [run, setRun] = useState<Status>(null);

  async function send() {
    if (!file) return;
    if (file.size > MAX_UPLOAD_BYTES) {
      setUpload({
        kind: "error",
        text: "The file is over 4 MB. Split it and upload the parts.",
      });
      return;
    }
    setUpload({ kind: "busy", text: `Uploading ${file.name}…` });
    try {
      setUpload({
        kind: "ok",
        text: describe(await uploadExport(file, secret)),
      });
      onUploaded();
    } catch (error) {
      setUpload({ kind: "error", text: message(error) });
    }
  }

  async function start() {
    setRun({ kind: "busy", text: "Starting the run…" });
    try {
      const reply = await triggerRun(secret);
      setRun({
        kind: "ok",
        text: `Run started${reply.run_id ? ` (${String(reply.run_id)})` : ""}.`,
      });
    } catch (error) {
      setRun({ kind: "error", text: message(error) });
    }
  }

  return (
    <section className="band" id="run" aria-labelledby="ops-title">
      <div className="wrap">
        <h2 id="ops-title">Data and runs</h2>
        <div className="field" style={{ marginTop: 16 }}>
          <label htmlFor={ids.secret}>Trigger secret</label>
          <input
            id={ids.secret}
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
          />
        </div>
        <div className="ops-grid">
          <div className="panel">
            <h3>Upload a review export</h3>
            <p>
              A CSV or JSON export of public Play Store reviews, up to 4 MB.
              Only English reviews are kept; personal details are removed and
              the file is deleted after it&apos;s read.
            </p>
            <label htmlFor={ids.file}>Export file</label>
            <input
              id={ids.file}
              type="file"
              accept=".csv,.json,text/csv,application/json"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
            <button
              className="primary"
              type="button"
              disabled={!file || !secret || upload?.kind === "busy"}
              onClick={send}
            >
              Upload and ingest
            </button>
            {upload && (
              <p className={`status ${upload.kind}`} role="status">
                {upload.text}
              </p>
            )}
          </div>
          <div className="panel">
            <h3>Run this week&apos;s pulse</h3>
            <p>
              Builds the pulse for the last complete week (Monday to Sunday,
              IST), adds it to the Google Doc and creates a Gmail draft. It also
              runs every Monday on its own.
            </p>
            <button
              className="primary"
              type="button"
              disabled={!secret || run?.kind === "busy"}
              onClick={start}
            >
              Run weekly pulse
            </button>
            {run && (
              <p className={`status ${run.kind}`} role="status">
                {run.text}
              </p>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
