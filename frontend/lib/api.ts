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

/** Like apiFetch, but parses JSON and throws an Error with the server's message. */
export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const r = await apiFetch(path, init);
  const body: unknown = r.status === 204 ? null : await r.json().catch(() => null);
  if (!r.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new Error(typeof detail === "string" ? detail : `Request failed (${r.status})`);
  }
  return body as T;
}
