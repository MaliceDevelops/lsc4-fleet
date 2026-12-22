// The Agents page's "Subscription usage" card: what is left on Claude, Codex, Antigravity and OpenCode, with
// editable stop cutoffs. Values come from /api/state (portal/usage_limits.py); cutoffs POST /api/usage-cutoffs.

import type {
  PortalState, SubscriptionId, SubscriptionUsage, UsageCutoffs, UsageState, UsageWindow, UsageWindowId,
} from '../shared/api-types.js';
import { byId, eventTarget, setHtml } from '../shared/dom.js';
import { callPortal, demo, messageOf } from '../shared/portal-api.js';
import { escapeHtml, formatAge, formatClock } from '../shared/text.js';
import { page } from './state.js';

const IDS: readonly SubscriptionId[] = ['claude-cli', 'codex-cli', 'agy-cli', 'opencode-cli'];
const WINDOW_IDS: readonly UsageWindowId[] = ['five', 'week', 'month'];
const SUB_WINDOWS: Record<SubscriptionId, readonly [UsageWindowId, string][]> = {
  'claude-cli': [['five', '5-hour session'], ['week', 'Weekly']],
  'codex-cli': [['five', '5-hour session'], ['week', 'Weekly']],
  'agy-cli': [['five', '5-hour session'], ['week', 'Weekly']],
  'opencode-cli': [['five', '5-hour session'], ['week', 'Weekly'], ['month', 'Monthly']],
};
let status = '';

function percentText(left: number | null): string {
  if (left === null) return 'Unknown';
  return (Math.round(left * 10) / 10) + '% left';
}

function cutoffHtml(sub: SubscriptionUsage, id: UsageWindowId, label: string, value: number,
  showLabel = false): string {
  const disabled = demo || page.frozen ? ' disabled' : '';
  const title = 'Stop work when remaining usage is at or below this percent (0 = only when exhausted)';
  return `<label class="usageCutoff" title="${title}">` +
    `${showLabel ? escapeHtml(label) + ' ' : ''}Stop at <input type="number" min="0" max="99" step="1" ` +
    `value="${value || 0}" data-connect="${sub.id}" data-window="${id}" ` +
    `aria-label="${escapeHtml(sub.name)} ${escapeHtml(label)} cutoff percent remaining"${disabled}>%</label>`;
}

function windowHtml(sub: SubscriptionUsage, w: UsageWindow): string {
  const unknown = w.left === null || w.stale;
  const width = w.left === null || w.stale ? 0 : Math.max(0, Math.min(100, w.left));
  const cutoff = w.cutoff || 0;
  const marker = cutoff ? `<i class="cutoffMark" style="left:${Math.max(0, Math.min(100, cutoff))}%" ` +
    `title="Stops at ${cutoff}% remaining"></i>` : '';
  const state = w.limited ? '<span class="usageFlag">limit reached</span>'
    : w.stale ? '<span class="usageFlag">waiting for a new reading</span>' : '';
  const resets = w.resets > 0 ? `Resets ${formatClock(w.resets, true)}` : '';
  const now = unknown ? 'Unknown' : percentText(w.left);
  return `<div class="usageWindow">` +
    `<div class="usageTop"><span>${escapeHtml(w.label)}</span><b>${now}</b>${state}</div>` +
    `<div class="usageMeter${unknown ? ' unknown' : ''}">` +
    `<i style="width:${width}%"></i>${marker}</div>` +
    `<div class="usageMeta"><small>${resets}</small>${cutoffHtml(sub, w.id, w.label, cutoff)}</div></div>`;
}

function subscriptionHtml(sub: SubscriptionUsage): string {
  const age = sub.windows.length ? 'read ' + formatAge(sub.at) : '';
  const about = [sub.plan, sub.src, age].filter(Boolean).map(part => escapeHtml(part)).join(' · ');
  const windows = sub.windows.length
    ? sub.windows.map(w => windowHtml(sub, w)).join('')
    : '<p class="usageNote">No usage windows reported.</p>' +
      '<div class="usageFallbackCutoffs">' +
      SUB_WINDOWS[sub.id].map(([id, label]) =>
        cutoffHtml(sub, id, label, sub.cutoffs[id] ?? 0, true)).join('') + '</div>';
  const note = sub.error ? `<p class="usageNote failed">${escapeHtml(sub.error)}</p>`
    : sub.paused ? `<p class="usageNote paused">${escapeHtml(sub.paused)}</p>` : '';
  return `<div class="subUsage" data-connect="${sub.id}">` +
    `<div class="usageHead"><strong>${escapeHtml(sub.name)}</strong><small>${about}</small></div>` +
    windows + note + '</div>';
}

/** Redraws the subscription usage card from /api/state's usage collector. */
export function renderUsage(state: PortalState): void {
  const usage: UsageState | undefined = state.usage;
  const list = byId('usageList', HTMLElement);
  if (!usage) {
    page.usage = null;
    setHtml(list, '<p class="usageNote">Waiting for the subscription usage collector.</p>');
    return;
  }
  page.usage = usage;
  const subs = usage.subscriptions ?? [];
  if (document.activeElement instanceof HTMLInputElement && list.contains(document.activeElement)) return;
  if (!subs.length) {
    setHtml(list, '<p class="usageNote">No subscription CLI agents are configured yet. ' +
      'Add one in Settings to see its usage.</p>');
    renderCutoffError();
    return;
  }
  setHtml(list, subs.map(subscriptionHtml).join(''));
  renderCutoffError();
}

/** Redraws from the last reading (after a cutoff save or freeze toggle). */
export function redrawUsage(): void {
  if (!page.usage) return;
  const list = byId('usageList', HTMLElement);
  setHtml(list, page.usage.subscriptions.map(subscriptionHtml).join(''));
  renderCutoffError();
}

function renderCutoffError(): void {
  const foot = byId('usageFoot', HTMLElement);
  foot.textContent = status || 'Cutoffs stop work before the next call at or below the saved remaining percent.';
  foot.classList.toggle('failed', Boolean(status));
}

function validCutoffs(raw: UsageCutoffs, connect: SubscriptionId, window: UsageWindowId, value: number): UsageCutoffs {
  const next: UsageCutoffs = {};
  for (const id of IDS) {
    const saved = raw[id];
    if (!saved) continue;
    const copy: Partial<Record<UsageWindowId, number>> = {};
    for (const key of WINDOW_IDS) {
      if (typeof saved[key] === 'number') copy[key] = saved[key];
    }
    next[id] = copy;
  }
  next[connect] = { ...(next[connect] ?? {}), [window]: value };
  return next;
}

async function saveCutoff(input: HTMLInputElement): Promise<void> {
  const connect = input.dataset.connect;
  const window = input.dataset.window;
  const id = IDS.find(item => item === connect);
  const win = WINDOW_IDS.find(item => item === window);
  if (!id || !win || !page.usage) return;
  const raw = input.value.trim();
  const value = raw === '' ? 0 : Number(raw);
  if (!Number.isInteger(value) || value < 0 || value > 99) {
    status = 'A cutoff must be a whole percent from 0 to 99.';
    input.value = String(page.usage.cutoffs[id]?.[win] ?? 0);
    renderUsageFromState();
    return;
  }
  const cutoffs = validCutoffs(page.usage.cutoffs, id, win, value);
  try {
    const answer = await callPortal<{ cutoffs: UsageCutoffs }>('/api/usage-cutoffs', { cutoffs });
    if (page.usage) {
      page.usage.cutoffs = answer.cutoffs;
      for (const sub of page.usage.subscriptions) {
        const saved = answer.cutoffs[sub.id] ?? {};
        sub.cutoffs = saved;
        for (const w of sub.windows) w.cutoff = saved[w.id] ?? 0;
      }
    }
    status = '';
  } catch (error) {
    status = `Could not save the cutoff: ${messageOf(error)}`;
  }
  renderUsageFromState();
}

function renderUsageFromState(): void {
  redrawUsage();
}

/** Saves a window's cutoff when its input changes. */
export function setUpUsage(): void {
  const list = byId('usageList', HTMLElement);
  list.addEventListener('change', event => {
    const input = eventTarget(event, 'input[data-connect][data-window]', HTMLInputElement);
    if (input && !demo && !page.frozen) void saveCutoff(input);
  });
}
