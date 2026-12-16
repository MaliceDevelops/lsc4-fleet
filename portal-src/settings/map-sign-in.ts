// "Show my board on the LSC4 map": this PC's sign-in to the map. The PC gets a token of its own there from a one-time
// pairing code typed here; gh's token never leaves this PC. Also shows this PC's lock, which the map's board asks for
// before it sends this PC a key.

import type { FleetAnswer, MapState, SettingsView } from '../shared/api-types.js';
import { byId, eventTarget } from '../shared/dom.js';
import { help } from '../shared/help.js';
import { escapeHtml } from '../shared/text.js';
import { call, page } from './state.js';

const box = byId('mapsign', HTMLElement);

/** " as <login>", when the map said who this PC is paired as. */
const asLogin = (state: MapState) => (state.login ? ` as ${escapeHtml(state.login)}` : '');

/** Paired, but another PC of yours has to OK this one first. */
function waitingHtml(state: MapState): string {
  return `<span class="bad">This PC is paired with the map${asLogin(state)}, but you have another PC paired there: ` +
    "this one sends and gets nothing until you press OK for it on that PC's own settings page (within a day). That " +
    "page shows this PC's lock, below: check they're the same. Can't get to that PC? Press <b>Sign out all my PCs</b> " +
    "on the map's board, then pair this one again: with no other PC paired, it counts at once.</span> " +
    '<button data-sign="out">Sign this PC out</button>';
}

function pairedHtml(state: MapState): string {
  return `<span class="muted">This PC is paired with the map${asLogin(state)}: it has its own token there, and gh's ` +
    'token stays here.</span>\n' +
    '<button data-sign="out" title="Its token stops working on the map, and it sends nothing until you pair it again">' +
    'Sign this PC out</button>';
}

/** Not paired (or signed out): where to get a code, and the box to type it in. */
function unpairedHtml(state: MapState): string {
  const why = state.out
    ? `This PC is signed out of the map (${escapeHtml(state.out)}).`
    : 'This PC is not paired with the map yet.';
  return `<span class="${state.out ? 'bad' : 'muted'}">${why}\n` +
    "On the map's Fleet board press <b>Pair a PC</b>, then type its code here.</span>\n" +
    '<span class="keyrow"><input id="paircode" placeholder="K7QF-3XPM" maxlength="12" spellcheck="false" ' +
    'autocomplete="off" aria-label="Pairing code from the map">' +
    help('Enter the one-time pairing code from the map to connect this computer to your account.') + '<button data-sign="pair">Pair</button></span>';
}

let shown = '';   // what the box shows, so it isn't redrawn while the same

/** Draws the sign-in box; never while the pairing code is being typed. */
export function drawMapSignIn(state: MapState): void {
  const now = JSON.stringify(state);
  if (now === shown || document.activeElement?.id === 'paircode') return;
  shown = now;
  const status = state.paired && state.waiting ? waitingHtml(state) : state.paired ? pairedHtml(state) : unpairedHtml(state);
  box.innerHTML = status +
    `<div class="muted">This PC's lock for keys typed on the map:</div>` +
    `<div class="lockfp mono" aria-label="This PC's lock">${escapeHtml(state.fp)}</div>` +
    '<div class="muted">The first time a browser sees it, the map\'s board asks for all 20 characters: type them from ' +
    'here only, group by group.</div>';
}

/** Makes Pair and Sign out work; `redraw` draws what the portal answers (or the page as it was, if it refused). */
export function setUpMapSignIn(redraw: (view: SettingsView) => void): void {
  box.addEventListener('click', event => {
    const button = eventTarget(event, 'button[data-sign]', HTMLButtonElement);
    if (!button) return;
    button.disabled = true;
    shown = '';   // draw the box again whatever comes back, so the button comes back too
    const body = button.dataset.sign === 'pair'
      ? { action: 'pair', code: byId('paircode', HTMLInputElement).value }
      : { action: 'out' };
    void call<FleetAnswer>('/api/map-pc', body).catch(() => page.view).then(view => {
      if (view) redraw(view);
    });
  });
}
