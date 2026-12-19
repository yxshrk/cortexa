import "./globals.css";
import { AuthGate } from "@/components/AuthGate";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Cortexa — Project Brain",
  description: "Per-project engineering brain: a voice agent, Hyperspell connectors and a GPT-5 planning pipeline.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AuthGate>{children}</AuthGate>
      </body>
    </html>
  );
}
