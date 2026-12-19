export type ConnectorId = "slack" | "drive" | "notion" | "gmail" | "github";

export type Connector = {
  id: ConnectorId;
  label: string;
  emoji: string;
  /** Why it can't be connected here. */
  unavailable?: { reason: string; tooltip: string };
};

/** The sources a document can come from, as in the `context_source` enum. */
export const CONNECTORS: Connector[] = [
  { id: "slack", label: "Slack", emoji: "💬" },
  { id: "drive", label: "Drive", emoji: "📄" },
  { id: "notion", label: "Notion", emoji: "📝" },
  {
    id: "gmail",
    label: "Gmail",
    emoji: "✉️",
    unavailable: {
      reason: "not supported by Hyperspell",
      tooltip: "Hyperspell doesn't expose Gmail yet — coming soon.",
    },
  },
  {
    id: "github",
    label: "GitHub",
    emoji: "🐙",
    unavailable: { reason: "connect it on the Actions tab", tooltip: "Connect GitHub on the Actions tab." },
  },
];
