// What the Agents page's parts share: the fleet's last view, and what this page is doing with it.

import type { AgentsView, BatchRow, RowStatus } from '../shared/api-types.js';
import { escapeHtml } from '../shared/text.js';

/** The Functions table's tabs, in the order they are shown. */
export const TABS = ['Remaining', 'Active', 'Queued', 'Handoff', 'Exact', 'Released', 'Miss', 'Excluded', 'All'] as const;
export type Tab = typeof TABS[number];

/** The statuses of rows still being worked on; the Remaining tab shows these. */
export const OPEN_STATUSES: readonly RowStatus[] = ['Active', 'Queued', 'Handoff'];

export interface AgentsPageState {
  /** The last /api/agents answer; null until the first one arrives. */
  view: AgentsView | null;
  /** view.rows in the table's order, each with its replies and builds counted from every solver's attempts. */
  rows: BatchRow[];
  /** When `view` arrived, by performance.now(): an Active row's work time runs on from there between answers. */
  receivedAt: number;
  /** The last call for the view worked. */
  connected: boolean;
  /** Freeze view is on: the screen stops updating while the fleet goes on. */
  frozen: boolean;
  /** When Freeze view was pressed, by performance.now(): frozen clocks stop there. */
  frozenAt: number;
  /** A change from one of the page's buttons is being saved. */
  saving: boolean;
  /** The Functions table's tab. */
  tab: Tab;
  /** rowId() of the row whose details are open ('' : none). */
  selected: string;
}

export const page: AgentsPageState = {
  view: null,
  rows: [],
  receivedAt: performance.now(),
  connected: false,
  frozen: false,
  frozenAt: 0,
  saving: false,
  tab: 'Remaining',
  selected: '',
};

/** A row's id on this page: its batch and address (an address can come back in a later batch). */
export function rowId(row: { batch: number; addr: string }): string {
  return `${row.batch}-${row.addr}`;
}

/** Whether the row belongs on the tab. */
export function inTab(row: BatchRow, tab: Tab): boolean {
  if (tab === 'Remaining') return OPEN_STATUSES.includes(row.status);
  return tab === 'All' || row.status === tab;
}

/** How long ago a Unix time was, by the fleet's clock: "just now", "4m ago", "2h ago". */
export function ago(unixSeconds: number): string {
  const now = page.view?.now ?? Date.now() / 1000;
  const minutes = Math.floor((now - unixSeconds) / 60);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ago`;
}

/** The address of a PR of the C++ repo, ready to go in an href. */
export function prUrl(pr: number): string {
  return `https://github.com/${escapeHtml(page.view?.repo)}/pull/${Number(pr)}`;
}
