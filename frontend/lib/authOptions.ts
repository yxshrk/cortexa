/** Where GitHub's App callback lands. It carries a ?code= too, but that one is
 * for our backend, not a Supabase sign-in code. */
export const GITHUB_CALLBACK_PATH = "/github/callback";

/** Auth settings for the page at `pathname` (undefined while rendering on the server).
 *
 * detectSessionInUrl must be a boolean: supabase-js also accepts a function,
 * but treats its answer as "this is an implicit-flow URL", which PKCE rejects. */
export function authOptions(pathname: string | undefined) {
  return {
    persistSession: true,
    flowType: "pkce" as const,
    detectSessionInUrl: pathname !== GITHUB_CALLBACK_PATH,
  };
}
