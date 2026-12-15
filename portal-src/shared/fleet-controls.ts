// The Agents page's data and the changes its buttons make (server.py's /api/agents routes, overnight.control).

import type { AgentsView, Policy } from './api-types.js';
import { callPortal } from './portal-api.js';

/** A change to the fleet's policy. The server checks each kind's value again. */
export type Control =
  | { key: 'tiers'; value: number[] }
  | { key: 'mode'; value: 'run' | 'pause' | 'drain' }
  | { key: 'muse' | 'claude' | 'opus'; value: boolean };

/** Seconds since the fleet's last heartbeat within which it counts as live. */
export const LIVE_SECONDS = 25;

/** The Agents page's data: the fleet's view, read from its database. */
export function loadAgents(): Promise<AgentsView> {
  return callPortal<AgentsView>('/api/agents');
}

/**
 * Makes one change, as made from the policy of that `revision`: if another page changed the policy since, the
 * portal refuses it ("Controls changed") rather than overwrite that change.
 */
export async function sendControl(control: Control, revision: number): Promise<void> {
  await callPortal<Policy>('/api/agents/control', { ...control, revision });
}

/** The fleet wrote its heartbeat lately (or the database was busy, and the last snapshot is shown). */
export function isLive(view: AgentsView): boolean {
  return view.delayed === true || (view.heartbeat !== undefined && view.now - view.heartbeat < LIVE_SECONDS);
}
