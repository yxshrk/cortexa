// Runs the real supabase-js client against a fake network, because its handling
// of sign-in URLs is easy to break in ways the type checker can't see.
import assert from "node:assert/strict";
import { test } from "node:test";
import { createClient } from "@supabase/supabase-js";
import { authOptions } from "../lib/authOptions.ts";

async function open(url, { verifier = true } = {}) {
  const href = new URL(url, "http://localhost:3000");
  const store = new Map(verifier ? [["sb-x-auth-token-code-verifier", JSON.stringify("verifier")]] : []);
  globalThis.window = {
    location: href,
    history: { state: null, replaceState() {} },
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.document = { visibilityState: "visible", addEventListener() {}, removeEventListener() {} };

  const part = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const exp = Math.floor(Date.now() / 1000) + 3600;
  const token = `${part({ alg: "HS256", typ: "JWT" })}.${part({ sub: "u", exp })}.c2ln`;
  const calls = [];
  const client = createClient("https://x.supabase.co", "key", {
    auth: {
      ...authOptions(href.pathname),
      storage: {
        getItem: (k) => store.get(k) ?? null,
        setItem: (k, v) => void store.set(k, v),
        removeItem: (k) => void store.delete(k),
      },
    },
    global: {
      fetch: async (u) => {
        calls.push(String(u));
        return Response.json({
          access_token: token, refresh_token: "r", token_type: "bearer",
          expires_in: 3600, expires_at: exp, user: { id: "u" },
        });
      },
    },
  });
  await client.auth.initialize();
  const { data } = await client.auth.getSession();
  return { signedIn: !!data.session, calls };
}

test("a sign-in code becomes a session", async () => {
  const { signedIn, calls } = await open("/projects/p1?code=abc");
  assert.equal(signedIn, true);
  assert.match(calls[0], /token\?grant_type=pkce/);
});

test("the GitHub App's code is never sent to Supabase", async () => {
  const { signedIn, calls } = await open("/github/callback?code=abc&state=s");
  assert.equal(signedIn, false);
  assert.deepEqual(calls, []);
});

test("a link opened in another browser doesn't sign anyone in", async () => {
  assert.equal((await open("/?code=abc", { verifier: false })).signedIn, false);
});
