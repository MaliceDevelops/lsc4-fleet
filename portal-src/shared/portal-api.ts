// Calls to this portal's own /api.
//
// Any program on this PC can reach 127.0.0.1, so server.py answers /api only with this start's pass. start.cmd opens a
// page with the pass after '#'. The page keeps it in localStorage, where only this portal's own pages can read it
// (each origin has its own storage), and takes it out of the address bar, so it isn't kept in the history.

import { demoRequest } from './demo.js';

const PASS_KEY = 'portal-pass';
const PASS_IN_ADDRESS = /^[\w-]{20,}$/;   // the pass is 32 random bytes, base64url: longer than any ordinary #anchor

export const demo = new URLSearchParams(location.search).has('demo');

const passInAddress = location.hash.slice(1);
if (!demo && PASS_IN_ADDRESS.test(passInAddress)) {
  localStorage.setItem(PASS_KEY, passInAddress);
  history.replaceState(null, '', location.pathname + location.search);
}

/** A call the portal refused or couldn't answer: its own error text, or the HTTP status. */
export class PortalError extends Error {
  /** The HTTP status; 0 when the portal sent no answer at all. */
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = 'PortalError';
    this.status = status;
  }
}

/** The `error` text in an answer, which every route sends instead of its data when something went wrong. */
function errorIn(answer: unknown): string {
  if (typeof answer === 'object' && answer !== null && 'error' in answer && typeof answer.error === 'string') {
    return answer.error;
  }
  return '';
}

/**
 * GETs `path` from this portal, or POSTs `body` there as JSON when one is given, and returns the answer. T is what that
 * route sends (api-types.ts): the portal is this app's own server.py, so its answers are trusted to have that shape.
 * Throws PortalError when the portal answers with an error, or doesn't answer with JSON.
 */
export async function callPortal<T>(path: string, body?: object): Promise<T> {
  if (demo) return demoRequest<T>(path, body);
  const pass = localStorage.getItem(PASS_KEY) ?? '';
  // X-Portal on a POST: another site's page can't send a header of its own here without a CORS preflight, which
  // server.py never answers, so only this portal's own pages can change settings or start anything.
  const request: RequestInit = body === undefined
    ? { cache: 'no-store', headers: { 'X-Portal-Token': pass } }
    : {
      method: 'POST',
      cache: 'no-store',
      headers: { 'X-Portal-Token': pass, 'X-Portal': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    };
  const response = await fetch(path, request);
  const answer: unknown = await response.json().catch(() => null);
  const error = errorIn(answer);
  if (error) throw new PortalError(error, response.status);
  if (!response.ok || answer === null) throw new PortalError(`the portal answered ${response.status}`, response.status);
  return answer as T;
}

/** An error's message, for a page to show; anything thrown that isn't an Error says so. */
export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
