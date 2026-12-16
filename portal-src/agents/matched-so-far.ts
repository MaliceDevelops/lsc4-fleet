// The "Matched so far" card: your matches on C++ main, the whole project's matched functions and code, and every
// function size as a bar of who holds what (matched, SDK or linker, yours, open to you, held by others, not
// available), with Muse's record at that size, then every size together (all the functions left). The portal rereads
// these every 5 minutes (standing.py, holders.py).

import type { HolderKind, PortalState, SizeRow } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { sayWhy, showCard } from '../shared/loading.js';
import { escapeHtml, formatCount, percentOf } from '../shared/text.js';

/** The parts of a size's bar, in order: what each holds, its name, and what it means. */
type Part = 'matched' | 'sdk' | 'yours' | 'open' | 'others' | 'out';
const PARTS: [part: Part, name: string, meaning: string][] = [
  ['matched', 'Matched', 'Matched on C++ main'],
  ['sdk', 'SDK or linker', 'No C++ to write: the SDK libraries or the linker supply it (sdk_supplied.csv)'],
  ['yours', 'Yours now', 'A fleet batch runs it, a first-list queues it, or you claimed it'],
  ['open', 'Open to you', 'Free for you to claim now, tried before or not'],
  ['others', 'Held by others', "Someone else's live claim, or another manager's hand-out"],
  ['out', 'Not available', 'Network (not handed out yet), named in an open pull request, or not here yet'],
];

/** Bytes, short: 950 B, 12 KB, 1.25 MB. */
function bytesText(n: number): string {
  if (n >= 1e6) return (n / 1e6).toFixed(2) + ' MB';
  if (n >= 1e3) return Math.round(n / 1e3) + ' KB';
  return formatCount(n) + ' B';
}

/** A thin meter under a tile. */
function gaugeHtml(value: number, max: number, label: string): string {
  return `<div class="gauge" role="meter" aria-valuemin="0" aria-valuemax="${max}" aria-valuenow="${value}" ` +
    `aria-label="${escapeHtml(label)}"><i style="width:${max ? 100 * value / max : 0}%"></i></div>`;
}

function tileHtml(label: string, value: string, under: string, gauge = ''): string {
  return `<div class="stTile"><span>${label}</span><b>${value}</b><small>${under}</small>${gauge}</div>`;
}

/** How long ago a collector read, or why it couldn't. */
function readAge(state: PortalState, collector: string): string {
  const error = state.err[collector];
  if (error) return 'could not read: ' + error.slice(0, 90);
  const at = state.at[collector];
  return at ? `read ${Math.max(0, Math.round((state.now - at) / 60))}m ago` : 'reading…';
}

/** How many functions of a size each part of its bar holds; only `matched` and `sdk` until holders.py has been read. */
function partsOf(size: SizeRow): Partial<Record<Part, number>> {
  const held = size.held;
  if (!held) return { matched: size.matched, sdk: size.sdk };
  const count = (...kinds: HolderKind[]) => kinds.reduce((n, kind) => n + (held[kind] ?? 0), 0);
  return {
    matched: size.matched,
    sdk: size.sdk,
    yours: count('yours'),
    open: count('open'),
    others: count('handout', 'claimed'),
    out: count('network', 'pr', 'not_out'),
  };
}

/** Every size together, for the chart's last row: the counts added up. Who holds them only once every size knows. */
function allSizes(sizes: SizeRow[]): SizeRow {
  const sum = (part: (size: SizeRow) => number) => sizes.reduce((n, size) => n + part(size), 0);
  const kinds = [...new Set(sizes.flatMap(size => Object.keys(size.held ?? {})))] as HolderKind[];
  const tried = sum(size => size.muse?.tried ?? 0);
  return {
    label: 'All sizes', hi: null, total: sum(size => size.total), bytes: sum(size => size.bytes),
    matched: sum(size => size.matched), matched_bytes: sum(size => size.matched_bytes),
    sdk: sum(size => size.sdk), sdk_bytes: sum(size => size.sdk_bytes),
    held: sizes.every(size => size.held)
      ? Object.fromEntries(kinds.map(kind => [kind, sum(size => size.held?.[kind] ?? 0)])) : null,
    muse: tried ? { tried, exact: sum(size => size.muse?.exact ?? 0), compiles: 0, minutes: null } : null,
  };
}

/** One size's row: its bar, its share matched, what is left (with C++ to write), and Muse's record there. `all`: the
 *  every-size row, set apart, whose Muse figure has no typical compiles or minutes (they don't add up across sizes). */
function sizeRowHtml(size: SizeRow, all = false): string {
  const parts = partsOf(size);
  const sorted = Object.values(parts).reduce((n, v) => n + v, 0);
  const rest = Math.max(0, size.total - sorted);
  const segments: [kind: Part | 'rest', name: string, count: number][] = PARTS
    .map(([part, name]): [Part, string, number] => [part, name, parts[part] ?? 0])
    .filter(([, , count]) => count > 0);
  if (rest) segments.push(['rest', size.held ? 'Not sorted' : 'Who holds these is still loading', rest]);
  const bar = segments.map(([kind, name, count]) =>
    `<i class="seg s-${kind}" style="flex-grow:${count}" ` +
    `title="${escapeHtml(`${name}: ${formatCount(count)} of ${formatCount(size.total)} (${percentOf(count, size.total)})`)}"></i>`)
    .join('');
  const muse = size.muse;
  const museTitle = muse && !all
    ? `Latest try per row: ${formatCount(muse.exact)} exact of ${formatCount(muse.tried)} tried; typical ` +
      `${muse.compiles} compiles` + (muse.minutes === null ? '' : `, ${muse.minutes} min`)
    : '';
  const label = `${size.label}: ` + segments.map(([, name, count]) => `${name} ${formatCount(count)}`).join(', ');
  return `<div class="sizeRow${all ? ' all' : ''}"><b>${escapeHtml(size.label)}</b>` +
    `<div class="segbar" role="img" aria-label="${escapeHtml(label)}">${bar}</div>` +
    `<span class="pctv">${percentOf(size.matched, size.total)}</span>` +
    `<span class="sub">${formatCount(size.total - size.matched - size.sdk)} left` +
    (size.held ? ` · <b>${formatCount(parts.open ?? 0)}</b> open to you` : '') + '</span>' +
    `<span class="sub ovn" title="${escapeHtml(museTitle)}">` +
    (muse ? `Muse <b>${percentOf(muse.exact, muse.tried)}</b> of ${formatCount(muse.tried)} tried` : 'Muse: not tried') +
    '</span></div>';
}

/** Every size's numbers as a table, every column (the old Overview page's By size): name, each row's cell, and
 *  whether it is Overnight mode's (class ovn: the page can hide those while that mode has never run). */
const TABLE: [name: string, cell: (size: SizeRow) => string, ovn?: true][] = [
  ['Matched', size => percentOf(size.matched, size.total)],
  ['Done', size => formatCount(size.matched)],
  ['SDK or linker', size => formatCount(size.sdk)],
  ['Left', size => formatCount(size.total - size.matched - size.sdk)],
  ['Open to you', size => size.held ? `<b>${formatCount(size.held.open ?? 0)}</b>` : '…'],
  ['Yours now', size => size.held ? formatCount(size.held.yours ?? 0) : '…'],
  ['Network', size => size.held ? formatCount(size.held.network ?? 0) : '…'],
  ["Others' hand-outs", size => size.held ? formatCount(size.held.handout ?? 0) : '…'],
  ['Claimed by others', size => size.held ? formatCount(size.held.claimed ?? 0) : '…'],
  ['Other', size => size.held ? formatCount((size.held.pr ?? 0) + (size.held.not_out ?? 0)) : '…'],
  ['Total', size => formatCount(size.total)],
  ['Code matched', size => `${bytesText(size.matched_bytes)} of ${bytesText(size.bytes)}`],
  ['Muse tried', size => size.muse ? formatCount(size.muse.tried) : '–', true],
  ['Muse matched', size => size.muse ? percentOf(size.muse.exact, size.muse.tried) : '–', true],
  ['Typical compiles', size => size.muse?.compiles ? formatCount(size.muse.compiles) : '–', true],   // (All sizes: 0)
  ['Typical time a row', size => size.muse?.minutes != null ? `${size.muse.minutes} min` : '–', true],
];

function sizeTableHtml(sizes: SizeRow[]): string {
  const at = (ovn?: true) => ovn ? ' class="ovn"' : '';
  const head = TABLE.map(([name, , ovn]) => `<th${at(ovn)}>${escapeHtml(name)}</th>`).join('');
  const rows = sizes.map(size => `<tr><th>${escapeHtml(size.label)}</th>` +
    TABLE.map(([, cell, ovn]) => `<td${at(ovn)}>${cell(size)}</td>`).join('') + '</tr>');
  return `<table><thead><tr><th>Size</th>${head}</tr></thead><tbody>${rows.join('')}</tbody></table>`;
}

/** Redraws the card; until the sizes or your matches have been counted once, it says it is counting, or why it
 *  can't (no C++ clone yet: Set up repos on Settings). */
export function renderMatchedSoFar(state: PortalState): void {
  const card = byId('standing', HTMLElement);
  const sizes = state.sizes;
  const mine = state.mycpp;
  if (!(sizes?.length || mine)) {
    const why = state.err['mycpp'] ?? state.err['sizes'];
    sayWhy(card, why ? `No numbers yet: ${why}.` : "Counting matches on the C++ repo's main: " +
      'the first count after the portal starts takes a minute or two.', Boolean(why));
    return;
  }

  const all = allSizes(sizes ?? []);
  const { total: functions, matched, bytes: code, matched_bytes: matchedCode } = all;
  const holdersError = state.err['holders'];
  byId('standingAge', HTMLElement).textContent = `Sizes ${readAge(state, 'sizes')} · yours ${readAge(state, 'mycpp')}` +
    (holdersError ? ' · who holds rows could not be read: ' + holdersError.slice(0, 90) : '');

  byId('stTiles', HTMLElement).innerHTML =
    tileHtml('Your matches', mine ? formatCount(mine.fns) : '…',
      mine ? bytesText(mine.bytes) + ' of code' + (matched ? ` · ${percentOf(mine.fns, matched)} of all matches` : '')
        : 'reading…',
      mine && matched ? gaugeHtml(mine.fns, matched, 'Your share of all matched functions') : '') +
    tileHtml('Project functions matched', sizes ? percentOf(matched, functions) : '…',
      sizes ? `${formatCount(matched)} of ${formatCount(functions)} functions` : 'reading…',
      sizes ? gaugeHtml(matched, functions, 'Functions matched') : '') +
    tileHtml('Project code matched', sizes ? percentOf(matchedCode, code) : '…',
      sizes ? `${bytesText(matchedCode)} of ${bytesText(code)}` : 'reading…',
      sizes ? gaugeHtml(matchedCode, code, 'Code matched') : '');

  byId('sizeLegend', HTMLElement).innerHTML = PARTS.map(([part, name, meaning]) =>
    `<span title="${escapeHtml(meaning)}"><i class="sw s-${part}"></i>${name}</span>`).join('');
  byId('sizeRows', HTMLElement).innerHTML = (sizes ?? []).map(size => sizeRowHtml(size)).join('') +
    (sizes?.length ? sizeRowHtml(all, true) : '');
  byId('sizeTable', HTMLElement).innerHTML = sizes?.length ? sizeTableHtml([...sizes, all]) : '';
  showCard(card);
}
