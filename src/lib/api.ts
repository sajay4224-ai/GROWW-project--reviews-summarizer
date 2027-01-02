import type { Pulse, UploadResult } from "./types";

export const MAX_UPLOAD_BYTES = 4 * 1024 * 1024; // same limit as pulse/web.py

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

async function parse<T>(response: Response): Promise<T> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // not JSON: fall through with a generic message
  }
  if (!response.ok) {
    const message =
      body &&
      typeof body === "object" &&
      "error" in body &&
      typeof body.error === "string"
        ? body.error
        : `Request failed (${response.status})`;
    throw new ApiError(message, response.status);
  }
  return body as T;
}

/** The latest pulse, or null if none has been generated yet. */
export async function fetchLatestPulse(): Promise<Pulse | null> {
  const response = await fetch("/api/pulse_latest", { cache: "no-store" });
  if (response.status === 404) return null;
  return parse<Pulse>(response);
}

function auth(secret: string): Record<string, string> {
  return { Authorization: `Bearer ${secret}` };
}

export async function uploadExport(
  file: File,
  secret: string,
): Promise<UploadResult> {
  const response = await fetch("/api/upload", {
    method: "POST",
    headers: {
      ...auth(secret),
      "Content-Type": "application/octet-stream",
      "X-Filename": encodeURIComponent(file.name),
    },
    body: file,
  });
  return parse<UploadResult>(response);
}

export async function triggerRun(
  secret: string,
): Promise<Record<string, unknown>> {
  const response = await fetch("/api/run_pulse", {
    method: "POST",
    headers: auth(secret),
  });
  return parse<Record<string, unknown>>(response);
}
