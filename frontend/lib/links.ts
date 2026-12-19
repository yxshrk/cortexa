/** Links come from connected apps, so don't trust their scheme. */
export function isWebLink(url: string | null): url is string {
  return !!url && /^https?:\/\//i.test(url);
}
