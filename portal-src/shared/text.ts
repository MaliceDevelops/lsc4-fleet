// Turning values into the text the pages show.

const HTML_ESCAPES: Readonly<Record<string, string>> = {
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
};

/**
 * The value as text that is safe inside HTML, in an element or in a quoted attribute. Every value that comes from the
 * portal or from what someone typed goes through this before it is put in a page's HTML.
 */
export function escapeHtml(value: string | number | null | undefined): string {
  return String(value ?? '').replace(/[&<>"']/g, character => HTML_ESCAPES[character] ?? character);
}

/** A count with this PC's thousands separators: 12,345. */
export function formatCount(n: number): string {
  return n.toLocaleString();
}

/** A Unix time (seconds) as this PC's hour and minute, with the weekday too when `withDay` is set. */
export function formatClock(unixSeconds: number, withDay = false): string {
  const options: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit' };
  if (withDay) options.weekday = 'short';
  return new Date(unixSeconds * 1000).toLocaleString([], options);
}

/** How long ago a Unix time (seconds) was: 'just now', '5 min ago', '3 h ago'. */
export function formatAge(unixSeconds: number, now = Date.now() / 1000): string {
  const minutes = Math.floor((now - unixSeconds) / 60);
  if (minutes < 2) return 'just now';
  return minutes < 120 ? `${minutes} min ago` : `${Math.floor(minutes / 60)} h ago`;
}

/** The text with a capital first letter; a dash for empty text. */
export function capitalize(text: string | null | undefined): string {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : '—';
}

/** "a / b" as a percent with one decimal: 12.3%; a dash when there is nothing to divide by. */
export function percentOf(part: number, whole: number): string {
  return whole ? (100 * part / whole).toFixed(1) + '%' : '—';
}

/** "1 thing" or "3 things" (or the given plural): the count with this PC's separators. */
export function countOf(n: number, one: string, many = one + 's'): string {
  return formatCount(n) + ' ' + (n === 1 ? one : many);
}

/**
 * A score as the fleet writes it, "equal words/target words", as a fraction between 0 and 1; -1 when there is no
 * score yet, so a row without one sorts below every row with one.
 */
export function scoreFraction(score: string | null | undefined): number {
  const [equal, total] = (score ?? '').split('/').map(Number);
  return equal !== undefined && total ? equal / total : -1;
}
