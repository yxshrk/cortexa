/** A Linear or Devin draft as text to paste into that tool. */
export function draftText(payload: Record<string, unknown>): string {
  const text = (key: string) => (typeof payload[key] === "string" ? (payload[key] as string).trim() : "");
  const list = (key: string) =>
    Array.isArray(payload[key]) ? (payload[key] as unknown[]).map((x) => `- ${String(x)}`).join("\n") : "";
  const section = (title: string, body: string) => (body ? `${title}:\n${body}` : "");

  return [
    text("title") || text("task"),
    text("description"),
    section("Acceptance criteria", list("acceptance_criteria")),
    section("Files", list("files")),
    section("Labels", list("labels")),
  ]
    .filter(Boolean)
    .join("\n\n");
}
