// Cards that wait for their data, on both pages.
//
// Every card is in the page from the start, in its place, so nothing jumps in later. Until its data comes it is
// marked aria-busy="true": it shows its heading and one note (a .wait element) that says what it is reading, and its
// other parts stay unseen but keep their room (css/base.css). data-source names the read it waits for. When that read
// answers, arrived() shows the cards' content with one short fade; while it fails, stillWaiting() puts why in each
// note, so no card sits blank without a reason.

import { queryAll } from './dom.js';

const FADE_MS = 400;   // a little longer than the fade in css/base.css: after it, redraws don't fade again

/** Shows a waiting card's content: its notes go, and its parts fade in once. */
export function showCard(card: HTMLElement): void {
  if (card.getAttribute('aria-busy') !== 'true') return;
  for (const note of queryAll('.wait', HTMLElement, card)) note.remove();
  card.removeAttribute('aria-busy');
  card.classList.add('arrived');
  setTimeout(() => card.classList.remove('arrived'), FADE_MS);
}

/** Puts `text` in a waiting card's note: what it still waits for, or (`failed`) why its read didn't answer. */
export function sayWhy(card: HTMLElement, text: string, failed: boolean): void {
  for (const note of queryAll('.wait', HTMLElement, card)) {
    note.textContent = text;
    note.classList.toggle('failed', failed);
  }
}

/** The cards that still wait for this read. */
function waitingFor(source: string): HTMLElement[] {
  return queryAll(`[data-source="${source}"][aria-busy="true"]`, HTMLElement);
}

/** The read named `source` answered: its cards show their content. */
export function arrived(source: string): void {
  for (const card of waitingFor(source)) showCard(card);
}

/** The read named `source` failed: its cards that still wait say why. */
export function stillWaiting(source: string, text: string): void {
  for (const card of waitingFor(source)) sayWhy(card, text, true);
}
