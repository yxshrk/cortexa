/** An error reply from our backend. */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/**
 * The readable part of a FastAPI error body: `{"detail": "..."}`,
 * `{"detail": {"message": "..."}}` (our 409s), a list of validation problems,
 * or plain text.
 */
export function extractDetail(text: string): string {
  try {
    const parsed: unknown = JSON.parse(text);
    if (typeof parsed === "string") return parsed;
    const detail = (parsed as { detail?: unknown } | null)?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return detail.map((d) => field(d, "msg")).join("; ");
    if (detail && typeof detail === "object") return field(detail, "message");
  } catch {
    // Not JSON: show the text as it is.
  }
  return text.slice(0, 240);
}

function field(value: unknown, key: string): string {
  const text = (value as Record<string, unknown> | null)?.[key];
  return typeof text === "string" ? text : JSON.stringify(value);
}

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
