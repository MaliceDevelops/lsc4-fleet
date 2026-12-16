// The Agents page's "Needs a fix" card, from /api/state's `prs` (pr_alerts.prs, read once a minute): each of your open
// PRs that a newer comment holds (the team's checker, or a reviewer): the comment's first line, the rest folded under it. The agents never read
// it, so it waits on you. The card shows only while one does.

import type { PortalState } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { escapeHtml } from '../shared/text.js';

const REPO_NAMES: Record<string, string> = { cpp: 'C++', rust: 'Rust' };

/** Redraws the card; hides it when nothing is held. */
export function renderHeld(state: PortalState): void {
  const held = Object.entries(state.prs ?? {}).flatMap(([key, repo]) =>
    repo.prs.filter(pr => pr.state === 'OPEN' && pr.held).map(pr => ({ key, pr })));
  byId('held', HTMLElement).hidden = !held.length;
  byId('heldList', HTMLElement).innerHTML = held.map(({ key, pr }) =>
    `<li><a class="link" target="_blank" rel="noopener" href="${escapeHtml(pr.url)}">` +
    `${REPO_NAMES[key] ?? escapeHtml(key)} #${pr.number}</a> ` +
    `${escapeHtml(pr.title)}<small>Needs a fix before it can merge ` +
    `(<a target="_blank" rel="noopener" href="${escapeHtml(pr.held?.url ?? pr.url)}">on GitHub</a>):</small>` +
    heldText(pr.held?.text ?? '') + '</li>').join('');
}

/** The comment's first line (up to 300 characters); the whole comment behind "Show the whole comment" when there's more. */
function heldText(text: string): string {
  const first = text.split('\n')[0] ?? '';
  const short = first.length > 300 ? first.slice(0, 300) + '…' : first;
  return `<div class="heldText">${escapeHtml(short)}</div>` + (short === text ? '' :
    `<details class="heldMore"><summary>Show the whole comment</summary><div class="heldText">${escapeHtml(text)}</div></details>`);
}
