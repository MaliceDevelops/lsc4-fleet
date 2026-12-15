// The "Matching tiers" switches, on the Agents page's Run settings and at the settings page's top: which of the four
// tiers new claims may take. Its look is in portal/css/tiers.css. The page that shows it saves each change
// (onChange).

import type { Policy } from './api-types.js';
import { query, queryAll, eventTarget } from './dom.js';
import { escapeHtml } from './text.js';

const TIERS = [
  { tier: 1, name: 'Simple', why: 'Straight line · up to 64 B' },
  { tier: 2, name: 'Standard', why: 'Small branches or 2 calls' },
  { tier: 3, name: 'Complex', why: 'Locals or multiple branches' },
  { tier: 4, name: 'Expert', why: 'VMX, switches or over 200 B' },
] as const;

const ALL_TIERS: number[] = TIERS.map(t => t.tier);

/** Whether the switches can be used now. */
export interface TierPanelState {
  frozen: boolean;   // the Agents page's view is frozen
  saving: boolean;   // a change is being saved
}

export class TierPanel {
  private readonly count: HTMLElement;
  private readonly enableAll: HTMLButtonElement;
  private readonly status: HTMLElement;
  private readonly switches: HTMLButtonElement[];
  private policy: Policy | null = null;
  private state: TierPanelState = { frozen: false, saving: false };

  /** Draws the panel into `container`; `onChange` gets the tiers a click asks for, ascending. */
  constructor(container: HTMLElement, onChange: (tiers: number[]) => void) {
    const switches = TIERS.map(({ tier, name, why }) =>
      `<button disabled type="button" role="switch" data-tier="${tier}" aria-checked="false">` +
      `<b>T${tier} · ${escapeHtml(name)}</b><span>${escapeHtml(why)}</span></button>`).join('');
    container.innerHTML =
      // the note waits in the title's row until the page's first read (shared/loading.ts):
      // nothing moves when it goes
      '<div class="tier-title"><strong>Matching tiers</strong><span class="tier-count"></span>' +
      '<p class="wait">Reading the matching tiers…</p>' +
      '<button class="tier-all" type="button">Enable all</button></div>' +
      `<div class="tier-options">${switches}</div>` +
      '<div class="tier-message" role="status"></div>';
    this.count = query('.tier-count', HTMLElement, container);
    this.enableAll = query('.tier-all', HTMLButtonElement, container);
    this.status = query('.tier-message', HTMLElement, container);
    this.switches = queryAll('[data-tier]', HTMLButtonElement, container);

    container.addEventListener('click', event => {
      const button = eventTarget(event, 'button', HTMLButtonElement);
      if (!button || !this.policy || this.state.saving || this.state.frozen) return;
      onChange(button === this.enableAll ? ALL_TIERS : this.toggled(Number(button.dataset.tier)));
    });
  }

  /** The tiers on now, with `tier` switched over. */
  private toggled(tier: number): number[] {
    const on = this.policy?.tiers ?? [];
    return on.includes(tier) ? on.filter(t => t !== tier) : [...on, tier].sort((a, b) => a - b);
  }

  /** Shows the policy's tiers, and what a change does now. */
  show(policy: Policy, state: TierPanelState): void {
    this.policy = policy;
    this.state = state;
    const on = policy.tiers;
    const locked = state.frozen || state.saving;
    this.count.textContent = `${on.length} / ${ALL_TIERS.length} enabled`;
    for (const button of this.switches) {
      button.disabled = locked;
      button.setAttribute('aria-checked', String(on.includes(Number(button.dataset.tier))));
    }
    this.enableAll.disabled = locked || on.length === ALL_TIERS.length;
    this.status.textContent =
      state.saving ? 'Saving…'
      : !on.length ? 'New claims are off. Existing work can finish. Enable a tier to allow new claims.'
      : policy.mode === 'complete' ? 'Saved. Resume the fleet to scan the selected tiers.'
      : 'Saves automatically for new claims. Existing rows keep their budgets. The highest matching tier wins.';
  }

  /** Shows a message in the panel's status line, such as why the last change failed. */
  say(text: string): void {
    this.status.textContent = text;
  }
}
