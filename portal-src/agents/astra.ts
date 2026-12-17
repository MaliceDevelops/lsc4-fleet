import { escapeHtml as esc, formatClock, formatCount as fmt, percentOf } from '../shared/text.js';

import { sizeSnapshotHtml } from './matched-so-far.js';
import type { SizeRow } from '../shared/api-types.js';
import { bindStructure, structureButton, structureHtml, type StructureNote } from './astra-structure.js';

export interface AstraReport {
  worker: string;
  at: number;
  verifiedAt?: number;
  status: 'running' | 'blocked' | 'parked' | 'idle' | 'done';
  activity?: string;
  phase?: Phase;
  target?: string;
  variant?: string;
  equal?: number;
  mine?: number;
  words?: number;
  exact?: boolean;
  relocs?: boolean;
  audit?: string;
  stale?: boolean;
}

interface Counts { at: number; count: number; bytes: number }
interface Project extends Counts {
  head: string; index: string; total: number; totalBytes: number;
  raw?: number; userCount?: number; userBytes?: number; unsized?: number; userHead?: string; userAt?: number; bands?: SizeRow[];
}
interface Pull extends Counts { number: number; state: 'draft' | 'opened' | 'merged' | 'closed' }
export interface AstraView {
  workers: AstraReport[];
  targets: AstraReport[];
  activity?: AstraReport[];
  notes?: StructureNote[];
  notesClipped?: boolean;
  exacts?: AstraReport[];
  project?: Project;
  upstream?: { state: 'updated' | 'unchanged' | 'retrying'; attemptAt: number;
    checkedAt?: number; nextAt?: number; head?: string; index?: string };
  queue?: Counts & { goal: number };
  prs?: Pull[];
  now: number;
  exact: number;
  count: number;
  verifiedBytes: number;
  staleAfter: number;
  clipped: boolean;
}

function age(at: number, now: number): string {
  const sec = Math.max(0, Math.floor(now - at));
  if (sec < 60) return sec + 's ago';
  if (sec < 3600) return Math.floor(sec / 60) + 'm ago';
  if (sec < 86400) return Math.floor(sec / 3600) + 'h ago';
  return Math.floor(sec / 86400) + 'd ago';
}

function when(at: number, now: number, absoluteFirst = false): string {
  const date = new Date(at * 1000);
  return '<time datetime="' + date.toISOString() + '" title="' + esc(date.toLocaleString()) + '">' +
    esc(absoluteFirst
      ? formatClock(at, now - at >= 86400) + ' · ' + exactAge(at, now)
      : age(at, now) + ' · ' + formatClock(at, now - at > 86400)) + '</time>';
}

function exactAge(at: number, now: number): string {
  const seconds = Math.max(0, Math.floor(now - at));
  if (seconds < 60) return seconds + 's ago';
  if (seconds < 86400) return Math.floor(seconds / 60) + 'm ago';
  return Math.floor(seconds / 86400) + 'd ago';
}

function evidenceTime(r: AstraReport, now: number): string {
  return (r.verifiedAt == null ? 'Logged ' : 'Verified ') + when(r.verifiedAt ?? r.at, now, true);
}

function sizes(v: AstraView): string {
  if (!v.project?.bands?.length) return '<div class="aSizeEmpty">Size breakdown unavailable for this snapshot.</div>';
  return '<div class="aSizes standing" aria-labelledby="aSizeTitle">' +
    '<div class="aSizeHead"><h3 id="aSizeTitle">C++ matches by function size</h3><small>Snapshot ' +
    when(v.project.at, v.now) + '</small></div>' + sizeSnapshotHtml(v.project.bands) +
    '<p>Left excludes SDK or linker rows. It does not indicate claim eligibility.</p></div>';
}

function exacts(v: AstraView): string {
  const rows = v.exacts ?? v.targets.filter(r => r.exact);
  return '<div class="aProofs"><h3>Recent exact matches</h3><ol class="aScroll">' +
    (rows.map(r => '<li><code>' + esc(r.target) + '</code><b>' + fmt((r.words ?? 0) * 4) + ' B</b><small>' +
      evidenceTime(r, v.now) + '</small></li>').join('') || '<li>No audited matches reported yet.</li>') + '</ol></div>';
}

function result(r: AstraReport): string {
  if (!r.target) return '';
  if (r.exact) return '<strong class="aExact">Exact</strong>';
  if (r.words && r.equal === r.words && r.mine === r.words) return '<strong class="aWait">Audit pending</strong>';
  return r.equal == null ? 'Unscored' : '<strong class="aWait">Not exact</strong>';
}

function score(r: AstraReport): string {
  if (!r.words) return '';
  return (r.equal == null ? '' : fmt(r.equal) + ' / ') + fmt(r.words) + ' words' +
    (r.mine == null ? '' : ' · ' + fmt(r.mine) + ' emitted');
}

function targetSize(r: AstraReport): string {
  if (!r.words) return '';
  const bytes = r.words * 4;
  return '<span class="aTargetSize" title="Full TU8 target size, not candidate size">· ' + fmt(bytes) + ' B' +
    (bytes >= 1024 ? ' <small>(' + (bytes / 1024).toFixed(2) + ' KiB)</small>' : '') + '</span>';
}


type Life = AstraReport['status'];
const lifeLabels = {
  running: ['Running', 'The worker last reported that it was working.'],
  parked: ['Parked', 'The worker saved a checkpoint for later.'],
  blocked: ['Waiting', 'Something needs to be resolved before work can continue.'],
  done: ['Done', 'The worker finished this task. Done does not mean a byte match.'],
  idle: ['Idle', 'The worker has no current task.'],
} as const satisfies Record<Life, readonly [string, string]>;
const phaseLabels = {
  reading: 'Reading original and layout',
  writing: 'Writing C++',
  compiling: 'Compiling',
  comparing: 'Comparing blocks',
  verifying: 'Checking bytes and linker addresses',
  exact: 'Exact confirmed',
  paused: 'Paused',
} as const;
type Phase = keyof typeof phaseLabels;

function lifeBadge(state: Life, last = false): string {
  const [label, hint] = lifeLabels[state];
  return '<span class="aStatus a-' + state + '"' +
    (last ? ' aria-label="Last reported state: ' + label + '"' : '') +
    ' title="' + esc(hint) + '">' + label + '</span>';
}

function workerLegend(staleAfter: number): string {
  const stale = 'No update for ' + fmt(staleAfter / 60) + ' minutes. The worker may still be working.';
  const badges = (Object.keys(lifeLabels) as Life[]).map(s => lifeBadge(s)).join('');
  return '<details class="aRosterLegend" id="astraWorkerLegend"><summary>' +
    '<b>Worker legend</b> <span class="aLegendStates">' + badges +
    '<span class="aStatus a-Stale" title="' + esc(stale) + '">Stale</span></span></summary>' +
    '<div class="aLegendDetail"><dl>' + Object.values(lifeLabels).map(([label, hint]) =>
      '<div><dt>' + label + '</dt><dd>' + esc(hint) + '</dd></div>').join('') +
    '<div><dt>Stale</dt><dd>' + esc(stale) + '</dd></div></dl>' +
    '<p><b>Phase</b> is the last step the worker reported, separate from its status. The clock shows when it reported.</p></div></details>';
}

function phaseLabel(r: AstraReport): string {
  const phase = r.phase;
  if (!phase || !Object.hasOwn(phaseLabels, phase)) return '';
  if (phase === 'exact' && (!r.exact || !r.relocs || !r.audit || !r.words || r.equal !== r.words || r.mine !== r.words)) return '';
  return phaseLabels[phase];
}

function card(r: AstraReport, now: number): string {
  return '<article class="aCard" data-worker="' + esc(r.worker) + '">' +
    '<div class="aLine"><b>' + esc(r.worker) + '</b><span class="aLifeBadges">' + lifeBadge(r.status, r.stale) +
    (r.stale ? '<span class="aStatus a-Stale" title="Report is stale, not proof the worker stopped">Stale</span>' : '') +
    '</span></div>' +
    '<div class="aLine aWorkerTarget">' + (r.target ? '<div class="aTarget"><code>' + esc(r.target) + '</code>' +
      targetSize(r) + '</div>' + result(r) : '') + '</div>' +
    '<div class="aLine aWorkerScore"><small>' + score(r) + '</small>' + structureButton(r) + '</div>' +
    '<div class="aWorkerPhase"><small>Phase</small> <span>' + (phaseLabel(r) || 'Activity not reported') + '</span></div>' +
    '<p class="aWorkerActivity">' + esc(r.activity) + '</p>' +
    '<small class="aBottom">' + esc(r.variant) + '<span class="aReporterClock">Reported ' +
    when(r.at, now) + '</span></small></article>';
}

function tile(label: string, value: string, text: string, note: string, percent?: number): string {
  return '<div class="aTile"><small>' + label + '</small><b>' + value + '</b><span>' + text + '</span>' +
    (percent == null ? '' : '<div class="aBar"><i style="width:' + percent + '%"></i></div>') +
    '<small>' + note + '</small></div>';
}

function totals(v: AstraView): string {
  const { project: p, queue: q, now } = v;
  const active = v.workers.filter(r => !r.stale && r.status === 'running').length;
  const stale = v.workers.filter(r => r.stale).length;
  const unavailable = 'No snapshot yet';
  return '<div class="aSummary">' +
    tile('C++ main · exact functions', p ? fmt(p.count) + ' <em>/ ' + fmt(p.total) + '</em>' : '—',
      p ? percentOf(p.count, p.total) + ' of indexed functions' : unavailable,
      p ? 'Snapshot ' + when(p.at, now) : '', p ? 100 * p.count / p.total : undefined) +
    tile('C++ main · matched bytes', p ? fmt(p.bytes) : '—',
      p ? percentOf(p.bytes, p.totalBytes) + ' of ' + fmt(p.totalBytes) + ' bytes' : unavailable,
      p ? 'Revision ' + esc(p.head.slice(0, 8)) : '', p ? 100 * p.bytes / p.totalBytes : undefined) +
    tile('Indexed C++ functions remaining', p ? fmt(p.total - p.count) : '—',
      p ? fmt(p.totalBytes - p.bytes) + ' unmatched bytes' : unavailable,
      p ? 'Snapshot ' + when(p.at, now) + '<br>Includes SDK/linker rows, not a claim count' : '') +
    tile('Local · eligible for next PR', q ? fmt(q.count) + ' <em>/ ' + fmt(q.goal) + '</em>' : '—',
      q ? fmt(q.bytes) + ' verified bytes' : unavailable,
      q ? 'Staged ' + when(q.at, now) : '', q ? 100 * q.count / q.goal : undefined) +
    tile('Reporting workers', active + ' <em>/ ' + v.workers.length + ' active</em>',
      fmt(v.exact) + ' exact · ' + fmt(v.verifiedBytes) + ' B reported',
      fmt(v.count) + ' unique targets · ' + stale + ' stale') + '</div>' +
    upstreamNote(v) + (p?.userCount != null && p.userBytes != null ?
      '<div class="aMeta">Your matches on main <b>' + fmt(p.userCount) + '</b> · ' + fmt(p.userBytes) +
      ' known bytes' + (p.unsized ? ' (' + fmt(p.unsized) + ' unsized)' : '') +
      (p.userHead && p.userHead !== p.head ? ' <span>Author totals last verified at ' + esc(p.userHead.slice(0, 8)) + '</span>' : '') +
      (p.raw ? ' <span>All contributors: ' + fmt(p.raw) + ' matches.csv entries before index filters</span>' : '') +
      '</div>' : '');
}

function upstreamNote(v: AstraView): string {
  const s = v.upstream;
  if (!s) return '';
  const delayed = s.nextAt != null && v.now > s.nextAt + 60;
  const warning = s.state === 'retrying' || delayed;
  const same = s.head === v.project?.head && s.index === v.project?.index;
  const check = s.checkedAt == null ? '' : 'Last successful ref check ' + when(s.checkedAt, v.now);
  const state = s.state === 'retrying' ? 'Upstream check failed; retry scheduled.'
    : delayed ? 'Upstream refresher not reporting.'
    : !same ? 'Upstream snapshot is being read.'
    : s.state === 'unchanged' ? 'Main refs unchanged.' : 'Pinned upstream snapshot updated.';
  return '<div class="aMeta aUpstream' + (warning ? ' aUpstreamWarn' : '') + '">' + state +
    (check ? ' <span>' + check + '</span>' : '') +
    (same && v.project ? ' <span>C++ ' + esc(v.project.head.slice(0, 8)) + ' · Rust index ' +
      esc(v.project.index.slice(0, 8)) + '</span>' : '') + '</div>';
}

function activity(r: AstraReport, now: number): string {
  const detail = r.activity || phaseLabel(r) || r.variant || 'Status update';
  return '<li><div class="aLine"><div><b>' + esc(r.worker) + '</b> ' +
    (r.target ? '<code>' + esc(r.target) + '</code> ' + result(r) : '<small>' + esc(r.status) + '</small>') +
    '</div><small>' + (r.exact ? evidenceTime(r, now) : when(r.at, now)) + '</small></div><p>' + esc(detail) +
    (r.words ? '<small> · ' + score(r) + '</small>' : '') + '</p></li>';
}

function pull(r: Pull, now: number): string {
  return '<li><div class="aLine"><a target="_blank" rel="noopener noreferrer" href="' +
    'https://github.com/LSC4Team/large-steal-car-4-cpp/pull/' + r.number + '">PR #' + r.number + ' ↗</a>' +
    '<span class="aStatus a-' + esc(r.state) + '">' + esc(r.state) + '</span></div>' +
    '<p>' + fmt(r.count) + ' functions · ' + fmt(r.bytes) + ' bytes</p><small>' + when(r.at, now) + '</small></li>';
}

export function renderAstra(node: HTMLElement, view: AstraView | undefined): void {
  node.hidden = !view?.workers.length && !view?.project && !view?.queue && !view?.prs?.length && !view?.notes?.length;
  if (!view || node.hidden) return;
  // A report can change completely while the worker stays in the same roster slot.
  const ordered = [...view.workers].sort((a, b) => a.worker < b.worker ? -1 : a.worker > b.worker ? 1 : 0);
  const open = new Set([...node.querySelectorAll<HTMLDetailsElement>('details[id]')].filter(el => el.open).map(el => el.id));
  const scroll = [...node.querySelectorAll('.aScroll')].map(el => [el.scrollTop, el.scrollLeft] as const);
  const paneScroll = node.querySelector('#astraStructurePane')?.scrollTop ?? 0;
  const active = node.ownerDocument?.activeElement;
  const focusedControl = [...node.querySelectorAll('button[id]')].find(el => el === active)?.id;
  const focused = [...node.querySelectorAll('summary')].find(el => el === active)?.parentElement?.id;
  node.innerHTML = '<h2 id="astraTitle">Astra · Codex <small>Local reports · read only</small></h2>' + totals(view) + sizes(view) +
    (ordered.length ? workerLegend(view.staleAfter) : '') +
    '<div class="aCards">' + ordered.map(r => card(r, view.now)).join('') + '</div>' + structureHtml(view, when) + exacts(view) +
    '<div class="aPanels"><div><h3>Recent activity <small>Latest milestones</small></h3><ol class="aScroll">' +
    ((view.activity ?? []).map(r => activity(r, view.now)).join('') || '<li>Waiting for the first report.</li>') +
    '</ol></div><div><h3>Pull requests <small>Confirmed status</small></h3><ol class="aScroll">' +
    ((view.prs ?? []).map(p => pull(p, view.now)).join('') || '<li>No confirmed pull requests yet.</li>') +
    '</ol></div></div>' +
    '<details id="astraTargetHistory"><summary>Target history &amp; relocation checks (' + view.targets.length +
    ')</summary><div class="aHistory aScroll">' + view.targets.map(r =>
      '<div><code>' + esc(r.target) + '</code><span>' + result(r) + '</span><span>' + esc(r.worker) + '</span>' +
      '<span>' + score(r) + '</span><small>' + (r.relocs ? 'Relocations passed' : 'No relocation pass') +
      (r.audit ? ' · ' + esc(r.audit) : '') + '</small></div>').join('') + '</div></details>' +
    '<div class="aNote">Refreshes every 5s. Stale after ' + view.staleAfter / 60 +
    ' min. Only audited matcher passes count as exact. Reports, local staging and upstream totals are separate.' +
    (view.clipped ? ' Recent records only.' : '') + '</div>';
  node.querySelectorAll('.aScroll').forEach((el, i) => {
    const pos = scroll[i];
    if (pos) { el.scrollTop = pos[0]; el.scrollLeft = pos[1]; }
  });
  node.querySelectorAll<HTMLDetailsElement>('details[id]').forEach(el => {
    el.open = open.has(el.id);
    if (focused === el.id) el.querySelector('summary')?.focus({ preventScroll: true });
  });
  const pane = node.querySelector('#astraStructurePane');
  if (pane) pane.scrollTop = paneScroll;
  if (focusedControl) {
    [...node.querySelectorAll<HTMLButtonElement>('button[id]')].find(el => el.id === focusedControl)?.focus({ preventScroll: true });
  }
  bindStructure(node);
}
