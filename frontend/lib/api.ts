import { ApiError, errorMessage, extractDetail } from "@/lib/http";
import { supabase } from "@/lib/supabase";

export const FASTAPI_URL = process.env.NEXT_PUBLIC_FASTAPI_URL ?? "http://localhost:8000";

/** Headers carrying the signed-in user's access token. `getSession` refreshes
 * an expired one, so ask each time instead of holding on to it. */
export async function sessionHeaders(): Promise<Record<string, string>> {
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  return {
    "content-type": "application/json",
    ...(token ? { authorization: `Bearer ${token}` } : {}),
  };
}

/** fetch against the FastAPI backend, as the signed-in user. */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  return fetch(`${FASTAPI_URL}${path}`, { ...init, headers: await sessionHeaders() });
}

/** Like apiFetch, but parses JSON and throws an ApiError with the server's message. */
export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const r = await apiFetch(path, init);
  const text = await r.text();
  if (!r.ok) {
    throw new ApiError(r.status, extractDetail(text) || r.statusText || `Request failed (${r.status})`);
  }
  return (text ? JSON.parse(text) : null) as T;
}

export type Failure = { headline: string; message: string; hint?: string };

/** A failed backend call, in words for the person who made it. */
export function describeFailure(e: unknown, action: string): Failure {
  const message = errorMessage(e);
  if (!(e instanceof ApiError)) {
    return { headline: "Couldn't reach backend", message, hint: `Is the backend up at ${FASTAPI_URL}?` };
  }
  if (e.status === 401) {
    return { headline: "You're signed out", message, hint: "Reload the page and sign in again." };
  }
  if (e.status === 404) return { headline: "Project not found", message };
  if (e.status >= 500) return { headline: "Backend error", message };
  return { headline: `${action} failed (${e.status})`, message };
}
