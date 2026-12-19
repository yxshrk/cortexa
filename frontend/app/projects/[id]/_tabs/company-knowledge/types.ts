/** One row of `meetings`. */
export type Meeting = {
  id: string;
  project_id: string;
  title: string | null;
  status: "live" | "ended";
  started_at: string | null;
  ended_at: string | null;
};

/** One row of `meeting_notes`, without its embedding. */
export type MeetingNote = {
  id: string;
  meeting_id: string | null;
  project_id: string;
  type: "decision" | "action_item" | "blocker" | "mention" | "fyi";
  text: string;
  ts: string;
};
