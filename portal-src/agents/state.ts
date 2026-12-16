// What the Agents page's parts share: the fleet's last view, and what this page is doing with it.

import type { BatchRow, RowStatus, UsageState, WorkersView } from '../shared/api-types.js';
import { escapeHtml } from '../shared/text.js';

/** The Functions table's tabs, in the order they are shown. */
export const TABS = [
  'Active', 'Queued', 'Exact', 'Miss', 'Retry', 'Released', 'Handoff', 'Excluded', 'Remaining', 'All',
] as const;
export type Tab = typeof TABS[number];

/** The statuses of rows still being worked on; the Remaining tab shows these. */
export const OPEN_STATUSES: readonly RowStatus[] = ['Active', 'Queued', 'Handoff', 'Retry', 'Stopped'];

export interface AgentsPageState {
  workers: WorkersView | null;
  sampledAt: number;
  /** Worker rows in the table's order. */
  rows: BatchRow[];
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
  /** The latest subscription usage readings shown on this page. */
  usage: UsageState | null;
}

export const page: AgentsPageState = {
  workers: null,
  sampledAt: 0,
  rows: [],
  connected: false,
  frozen: false,
  frozenAt: 0,
  saving: false,
  tab: 'Active',
  selected: '',
  usage: null,
};

/** A row's id on this page: its batch and address (an address can come back in a later batch). */
export function batchId(row: { agent: string; batch: number }): string {
  return `${row.agent}-${row.batch}`;
}

export function rowId(row: { agent: string; batch: number; addr: string }): string {
  return `${batchId(row)}-${row.addr}`;
}

/** Whether the row belongs on the tab. */
export function inTab(row: BatchRow, tab: Tab): boolean {
  if (tab === 'Remaining') return OPEN_STATUSES.includes(row.status);
  if (tab === 'Active' && row.status === 'Stopped') return true;
  return tab === 'All' || row.status === tab;
}

/** How long ago a Unix time was, by the fleet's clock: "just now", "4m ago", "2h ago". */
export function ago(unixSeconds: number): string {
  const now = page.workers?.now ?? Date.now() / 1000;
  const minutes = Math.floor((now - unixSeconds) / 60);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  return `${Math.floor(minutes / 60)}h ago`;
}

/** The address of a PR of the C++ repo, ready to go in an href. */
export function prUrl(pr: number): string {
  return `https://github.com/${escapeHtml(page.workers?.repo)}/pull/${Number(pr)}`;
}
