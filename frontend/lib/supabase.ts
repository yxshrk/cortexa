"use client";

import { createClient } from "@supabase/supabase-js";
import { authOptions } from "@/lib/authOptions";

// Browser client. MUST use the publishable / anon key (NEVER the secret key).
// Accepts either env var name:
//   NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY  (current Supabase naming)
//   NEXT_PUBLIC_SUPABASE_ANON_KEY         (legacy / older projects)
const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
const supabaseAnonKey =
  process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY ??
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

if (!supabaseUrl) {
  throw new Error("Missing NEXT_PUBLIC_SUPABASE_URL");
}
if (!supabaseAnonKey) {
  throw new Error(
    "Missing NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY or NEXT_PUBLIC_SUPABASE_ANON_KEY",
  );
}

export const supabase = createClient(supabaseUrl, supabaseAnonKey, {
  auth: authOptions(typeof window === "undefined" ? undefined : window.location.pathname),
  realtime: { params: { eventsPerSecond: 10 } },
});
