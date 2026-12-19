/**
 * Format a `YYYY-MM-DD` date column in the viewer's locale. Parsed as a local
 * date (not UTC) so a week start never renders as the previous day.
 */
export function formatYmdLocal(ymd: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(ymd);
  if (!m) return ymd;
  const [, y, mo, d] = m;
  return new Date(Number(y), Number(mo) - 1, Number(d)).toLocaleDateString();
}
