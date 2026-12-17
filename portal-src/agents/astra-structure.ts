import { escapeHtml as esc, formatCount as fmt } from '../shared/text.js';
import type { AstraView, AstraReport } from './astra.js';

const steps = [
  ['map', 'Map what the game does'],
  ['input', 'Check inputs, outputs and layout'],
  ['rebuild', 'Rebuild the C++'],
  ['compare', 'Compare the compiler output'],
  ['verify', 'Verify every byte and linker address'],
] as const;
type Stage = typeof steps[number][0];
type State = 'checked' | 'working' | 'unchecked';
const stateNames = { checked: 'Checked', working: 'Working', unchecked: 'Unchecked' } as const;
const ADDRESS = /^8[0-9A-F]{7}$/;

export interface StructureNote {
  v: 1;
  target: string;
  at: number;
  label: string;
  status: 'active' | 'parked' | 'handoff';
  steps: Record<Stage, State>;
  next: string;
  evidence?: string;
  score?: { equal: number; words: number; kind: 'positional' | 'rebound' };
}

interface Entry {
  target: string;
  note?: StructureNote;
  current?: AstraReport;
  last?: AstraReport;
  proof?: AstraReport;
}
type Clock = (at: number, now: number) => string;

function entries(v: AstraView): Entry[] {
  const rows = new Map<string, Entry>();
  const get = (target: string): Entry => {
    const existing = rows.get(target);
    if (existing) return existing;
    const entry: Entry = { target };
    rows.set(target, entry);
    return entry;
  };
  for (const note of v.notes ?? []) {
    if (ADDRESS.test(note.target)) get(note.target).note = note;
  }
  for (const r of v.workers) {
    if (!r.target || !ADDRESS.test(r.target)) continue;
    const row = get(r.target);
    if (!row.current || (row.current.stale && !r.stale) ||
      (!!row.current.stale === !!r.stale && r.at > row.current.at)) row.current = r;
  }
  for (const r of [...v.targets, ...(v.exacts ?? [])]) {
    if (!r.target) continue;
    const row = rows.get(r.target);
    if (!row) continue;
    if (!row.last || r.at > row.last.at) row.last = r;
    if (r.exact && r.relocs && r.audit && r.words && r.equal === r.words && r.mine === r.words) row.proof = r;
  }
  return [...rows.values()];
}

function saved(row: Entry): boolean {
  if (row.proof || row.current?.status === 'running') return false;
  if (row.current?.status === 'parked' || row.last?.status === 'parked') return true;
  return row.note?.status === 'parked' && !row.current;
}

function status(row: Entry): string {
  if (row.proof) return 'Verified exact';
  if (saved(row)) return 'Saved for later';
  if (row.current?.stale) return 'Worker report is stale';
  if (row.current?.status === 'running') return 'Worker is matching';
  if (row.current?.status === 'blocked') return 'Worker is blocked';
  return 'Handoff note';
}

function size(row: Entry): number {
  return (row.current?.words ?? row.last?.words ?? row.note?.score?.words ?? 0) * 4;
}

function stageList(row?: Entry): string {
  return '<ol class="aStructSteps">' + steps.map(([key, title]) => {
    // Notes may explain verification work, but only the audited status ledger may finish it.
    const state = key === 'verify' && row?.proof ? 'checked'
      : key === 'verify' && row?.note?.steps.verify === 'checked' ? 'unchecked'
        : row?.note?.steps[key] ?? 'unchecked';
    return '<li class="aStep-' + esc(state) + '"><i aria-hidden="true">' +
      (state === 'checked' ? '✓' : state === 'working' ? '◒' : '○') + '</i><span>' +
      title + '</span>' + (row ? '<small>' + stateNames[state] + '</small>' : '') + '</li>';
  }).join('') + '</ol>';
}

function checkpoint(row: Entry): string {
  const score = row.note?.score;
  return score ? fmt(score.equal) + ' / ' + fmt(score.words) + ' words ' +
    (score.kind === 'rebound' ? 'after resolving linker addresses' : 'at the same positions') : '';
}

function entry(row: Entry, v: AstraView, when: Clock): string {
  const r = row.current ?? row.last;
  return '<details class="aStructTarget" id="astraNote-' + esc(row.target) + '"><summary>' +
    '<span><code>' + esc(row.target) + '</code> <b>' + esc(row.note?.label ?? 'Function') + '</b></span>' +
    (size(row) ? '<small>' + fmt(size(row)) + ' B</small>' : '') + '</summary>' +
    '<div class="aStructBody"><div class="aStructMeta"><strong>' + status(row) + '</strong>' +
    (row.note ? ' <small>Note recorded ' + when(row.note.at, v.now) + '</small>' : '') + '</div>' +
    (row.note?.evidence ? '<p>' + esc(row.note.evidence) + '</p>' : '') +
    (checkpoint(row) ? '<p class="aStructCheckpoint"><b>Saved checkpoint:</b> ' + checkpoint(row) + '</p>' : '') +
    stageList(row) + '<p class="aStructNext"><b>Next:</b> ' +
    (row.proof ? 'No more matching needed. Bytes and linker addresses were independently checked.'
      : esc(row.note?.next ?? 'No structure note yet. The worker update below is the latest evidence.')) + '</p>' +
    (r ? '<small class="aStructReport">' + (row.current ? 'Worker report ' : 'Earlier worker report ') +
      when(r.at, v.now) + (r.activity ? ' · ' + esc(r.activity) : '') + '</small>' : '') +
    '</div></details>';
}

export function structureButton(r: AstraReport): string {
  if (!r.target || !ADDRESS.test(r.target)) return '';
  return '<button class="aStructButton" type="button" id="astraWorkerNote-' + esc(r.worker) +
    '" data-astra-open="' + esc(r.target) + '" aria-controls="astraStructurePane" aria-label="Structure notes for ' +
    esc(r.target) + '">Notes <span aria-hidden="true">›</span></button>';
}

export function structureHtml(v: AstraView, when: Clock): string {
  const rows = entries(v);
  if (!rows.length) return '';
  const parked = rows.filter(saved).sort((a, b) => size(b) - size(a) || a.target.localeCompare(b.target));
  const other = rows.filter(row => !saved(row)).sort((a, b) =>
    Number(!a.current) - Number(!b.current) || size(b) - size(a) || a.target.localeCompare(b.target));
  // Keep the largest documented checkpoint visible even if its worker later pivots. Its badge is live.
  const featured = [...rows].filter(r => r.note && !r.proof).sort((a, b) =>
    size(b) - size(a) || a.target.localeCompare(b.target))[0];
  const teaser = featured
    ? '<div class="aStructTeaser"><small>' + (saved(featured) ? 'Saved for later' : 'Featured checkpoint') +
      '</small><button class="aStructButton" type="button" id="astraFeaturedNote" data-astra-open="' +
      esc(featured.target) + '" aria-controls="astraStructurePane"><code>' + esc(featured.target) + '</code> ' +
      esc(featured.note?.label) + (size(featured) ? ' · ' + fmt(size(featured)) + ' B' : '') + '</button>' +
      (checkpoint(featured) ? '<small>' + checkpoint(featured) + '</small>' : '') + '</div>' : '';
  return '<div class="aStructShelf">' + teaser +
    '<details id="astraStructure"><summary aria-controls="astraStructurePane">What’s happening <small>Structure notes</small></summary>' +
    '<aside class="aStructPane" id="astraStructurePane" aria-label="Structure notes"><div class="aStructHeader">' +
    '<div><h3>Structure notes</h3><small>How a function gets matched</small></div>' +
    '<button id="astraStructureClose" class="aStructButton" type="button" aria-label="Close structure notes">Close</button></div>' +
    '<div class="aStructIntro">' + stageList() +
    '<p>Checked means that step has evidence. It takes a separate whole-function check to count as exact.</p></div>' +
    (other.length ? '<section><h4>Current targets and handoffs</h4>' + other.map(r => entry(r, v, when)).join('') + '</section>' : '') +
    (parked.length ? '<section><h4>Saved for later</h4>' + parked.map(r => entry(r, v, when)).join('') + '</section>' : '') +
    (v.notesClipped ? '<p class="aStructIntro">Showing recent notes only.</p>' : '') + '</aside></details></div>';
}

export function bindStructure(node: HTMLElement): void {
  const drawer = node.querySelector<HTMLDetailsElement>('#astraStructure');
  const pane = node.querySelector<HTMLElement>('#astraStructurePane');
  if (!drawer || !pane) return;
  const toggle = drawer.querySelector('summary');
  const key = (event: KeyboardEvent) => {
    if (event.key === 'Escape' && drawer.open) close();
  };
  const close = () => {
    drawer.open = false;
    // Restore the opening control, including after a polling re-render.
    const opener = [...node.querySelectorAll<HTMLButtonElement>('button[data-astra-open]')]
      .find(button => button.id === node.dataset.astraNoteOpener);
    (opener ?? toggle)?.focus({ preventScroll: true });
  };
  node.querySelector<HTMLButtonElement>('#astraStructureClose')?.addEventListener('click', close);
  pane.addEventListener('keydown', key);
  node.querySelectorAll<HTMLButtonElement>('button[data-astra-open]').forEach(button => {
    button.addEventListener('click', () => {
      const address = button.dataset.astraOpen;
      if (!address || !ADDRESS.test(address)) return;
      node.dataset.astraNoteOpener = button.id;
      drawer.open = true;
      pane.querySelectorAll<HTMLDetailsElement>('.aStructTarget').forEach(el => {
        el.open = el.id === 'astraNote-' + address;
        if (el.open) el.querySelector('summary')?.focus();
      });
    });
  });
}
