"use client";

import type { Session } from "@supabase/supabase-js";
import { useEffect, useState } from "react";
import { GITHUB_CALLBACK_PATH } from "@/lib/authOptions";
import { supabase } from "@/lib/supabase";

/** Shows the app to signed-in users and the sign-in form to everyone else.
 * This is only the UI half: RLS and the backend enforce access. */
export function AuthGate({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<Session | null | undefined>(undefined);

  useEffect(() => {
    // Fires once with the stored session (or null), then on every change.
    const { data } = supabase.auth.onAuthStateChange((_event, next) => setSession(next));
    return () => data.subscription.unsubscribe();
  }, []);

  if (session === undefined) return <div className="min-h-screen bg-ink-50" aria-busy="true" />;
  // Keyed by user, so nothing one account loaded stays on screen for the next.
  return session ? <div key={session.user.id}>{children}</div> : <SignIn />;
}

/** Still signed out on a URL that carries a sign-in result: say why. */
function failedSignIn(): string | null {
  const { pathname, search, hash } = window.location;
  if (pathname === GITHUB_CALLBACK_PATH) return null;
  const params = new URLSearchParams(search);
  const reason =
    params.get("error_description") ?? new URLSearchParams(hash.slice(1)).get("error_description");
  if (reason) return reason;
  return params.has("code")
    ? "That sign-in link didn't work. Open it in the same browser you asked for it from, or get a new one."
    : null;
}

function SignIn() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(failedSignIn);

  async function attempt(action: () => Promise<{ error: Error | null }>, onOk?: () => void) {
    setBusy(true);
    setError(null);
    const { error: failed } = await action();
    if (failed) setError(failed.message);
    else onOk?.();
    setBusy(false);
  }

  // Back to this page, except GitHub's callback: it would ignore the sign-in code.
  const here = () => {
    const { origin, pathname, search } = window.location;
    if (pathname === GITHUB_CALLBACK_PATH) return origin;
    const params = new URLSearchParams(search);
    for (const key of ["code", "error", "error_code", "error_description"]) params.delete(key);
    return `${origin}${pathname}${params.size ? `?${params}` : ""}`;
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-ink-50 px-4">
      <div className="w-full max-w-[340px] rounded-xl border border-ink-200 bg-white p-6">
        <h1 className="text-[17px] font-semibold tracking-[-0.2px] text-ink-900">Sign in to Cortexa</h1>
        <button
          onClick={() =>
            attempt(() =>
              supabase.auth.signInWithOAuth({ provider: "github", options: { redirectTo: here() } }),
            )
          }
          disabled={busy}
          className="mt-5 w-full rounded-md bg-ink-900 px-3 py-2 text-[13px] font-medium text-white hover:opacity-90 disabled:opacity-50"
        >
          Continue with GitHub
        </button>
        <div className="my-4 text-center text-[11px] text-ink-400">or</div>
        {sent ? (
          <p role="status" className="text-[13px] text-ink-600">
            Check {email} for a sign-in link, and open it in this browser.
          </p>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void attempt(
                () => supabase.auth.signInWithOtp({ email, options: { emailRedirectTo: here() } }),
                () => setSent(true),
              );
            }}
          >
            <label htmlFor="email" className="text-[12px] font-medium text-ink-600">
              Email
            </label>
            <input
              id="email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="mt-1 w-full rounded-md border border-ink-200 px-3 py-2 text-[13px] text-ink-900"
            />
            <button
              disabled={busy}
              className="mt-2 w-full rounded-md border border-ink-200 px-3 py-2 text-[13px] font-medium text-ink-900 hover:bg-ink-50 disabled:opacity-50"
            >
              Email me a link
            </button>
          </form>
        )}
        {error && (
          <p role="alert" className="mt-3 text-[12px] text-rose-700">
            {error}
          </p>
        )}
      </div>
    </main>
  );
}
