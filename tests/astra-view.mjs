// Run after the portal build: node --test tests/astra-view.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderAstra } from '../portal/js/agents/astra.js';

const worker = { worker: 'test', status: 'running', at: 500, target: '82001000',
  variant: 'var1', equal: 15, mine: 15, words: 15 };
const base = { workers: [worker], targets: [worker], now: 560, staleAfter: 300,
  count: 1, exact: 0, verifiedBytes: 0, clipped: false };

function render(data) {
  const node = {
    hidden: true, innerHTML: '', ownerDocument: { activeElement: null },
    querySelector: () => null, querySelectorAll: () => [],
  };
  renderAstra(node, data);
  return node;
}

test('absence of a feed leaves existing Agents controls alone', () => {
  assert.ok(render(undefined).hidden);
  assert.ok(render({ ...base, workers: [] }).hidden);
  const view = render(base);
  assert.equal(view.hidden, false);
  assert.match(view.innerHTML, /No snapshot yet/);
  assert.match(view.innerHTML, /Audit pending/);
  assert.doesNotMatch(view.innerHTML, /class="aExact"/);
});

test('escape all labels and mark stale workers inactive', () => {
  const row = { ...worker, stale: true, activity: '<img>', variant: "'&'", audit: '<script>' };
  const { innerHTML: html } = render({ ...base, workers: [row], activity: [row], targets: [row] });
  assert.match(html, /Stale/);
  assert.match(html, /0 <em>\/ 1 active/);
  assert.match(html, /1m ago/);
  assert.match(html, /&lt;img&gt;/);
  assert.match(html, /&#39;&amp;&#39;/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<img>|<script>/);
});

test('upstream, queue and workers are separate from milestone and PR history', () => {
  const row = { ...worker, exact: true, relocs: true, audit: 'checked.log' };
  const { innerHTML: html } = render({
    ...base, exact: 1, verifiedBytes: 60, workers: [row], activity: [row], targets: [row],
    project: { at: 300, count: 60, bytes: 600, total: 100, totalBytes: 800, head: 'a'.repeat(40) },
    queue: { at: 420, count: 5, goal: 20, bytes: 64 },
    prs: [{ at: 440, number: 1, state: 'merged', count: 3, bytes: 128 }],
  });
  assert.match(html, /60\.0% of indexed functions/);
  assert.match(html, /75\.0% of 800 bytes/);
  assert.match(html, /Indexed C\+\+ functions remaining<\/small><b>40<\/b>/);
  assert.match(html, /200 unmatched bytes/);
  assert.match(html, /Includes SDK\/linker rows, not a claim count/);
  assert.match(html, /5 <em>\/ 20/);
  assert.match(html, /64 verified bytes/);
  assert.match(html, /1 exact · 60 B reported/);
  assert.match(html, /Recent activity/);
  assert.match(html, /<time datetime="/);
  assert.match(html, /https:\/\/github.com\/LSC4Team\/large-steal-car-4-cpp\/pull\/1"/);
  assert.match(html, /3 functions · 128 bytes/);
  assert.match(html, /Relocations passed · checked.log/);
  assert.match(html, /class="aExact">Exact/);
  assert.ok(html.indexOf('C++ main') < html.indexOf('aCard'));
  assert.ok(html.indexOf('aCard') < html.indexOf('Recent activity'));
});

test('Fleet bands are genuine rows with an accessible table and no inferred eligibility', () => {
  const { innerHTML: html } = render({ ...base,
    project: { count: 1, total: 7, at: 100, bytes: 28, totalBytes: 256, head: 'a'.repeat(40),
      bands: [
        { label: 'up to 32 B', total: 6, matched: 1, sdk: 2, bytes: 256, matched_bytes: 28, sdk_bytes: 32, held: null },
        { label: 'Unknown size', total: 1, matched: 0, sdk: 0, bytes: 0, matched_bytes: 0, sdk_bytes: 0, held: null },
      ] },
  });
  assert.match(html, /C\+\+ matches by function size/);
  assert.match(html, /Unknown size/);
  assert.match(html, /<caption>C\+\+ functions and matched bytes per Fleet size band<\/caption>/);
  assert.match(html, /4 left/);
  assert.match(html, /does not indicate claim eligibility/);
  assert.doesNotMatch(html, /open to you/i);
  assert.ok(html.indexOf('C++ matches by function size') < html.indexOf('aCards'));
});

test('recent exacts show the local logged or verified clock and elapsed age', () => {
  const exact = { ...worker, at: 511, exact: true, target: '820000A0', verifiedAt: 430, audit: 'checked.log', relocs: true };
  const logged = { ...worker, at: 524, exact: true, target: '820000B0', audit: 'checked.log', relocs: true };
  const { innerHTML: html } = render({ ...base, exacts: [logged, exact] });
  assert.match(html, /Recent exact matches/);
  assert.match(html, /Logged <time datetime="1970-01-01T00:08:44.000Z"[^>]*>[^<]*36s ago/);
  assert.match(html, /Verified <time datetime="1970-01-01T00:07:10.000Z"[^>]*>[^<]*2m ago/);
});

test('last successful ref check stays separate from the project snapshot', () => {
  const project = { count: 1, total: 7, at: 100, bytes: 28, totalBytes: 256,
    head: 'a'.repeat(40), index: 'b'.repeat(40), userCount: 1, userBytes: 28, userHead: 'd'.repeat(40) };
  const upstream = { state: 'unchanged', attemptAt: 550, checkedAt: 550,
    nextAt: 640, head: project.head, index: project.index };
  const { innerHTML: html } = render({ ...base, project, upstream });
  assert.match(html, /Main refs unchanged\./);
  assert.match(html, /Last successful ref check <time datetime="1970-01-01T00:09:10.000Z"/);
  assert.match(html, /Snapshot <time datetime="1970-01-01T00:01:40.000Z"/);
  assert.match(html, /Author totals last verified at dddddddd/);
  const retry = render({ ...base, project, upstream: { ...upstream, state: 'retrying', attemptAt: 555 } }).innerHTML;
  assert.match(retry, /Upstream check failed; retry scheduled\./);
  assert.match(retry, /Last successful ref check <time datetime="1970-01-01T00:09:10.000Z"/);
});

test('worker cards show target bytes, not the emitted candidate size', () => {
  const target = { ...worker, target: '82001000', words: 2740, mine: 2737, equal: 1940 };
  const { innerHTML: html } = render({ ...base, workers: [target] });
  assert.match(html, /82001000<\/code><span class="aTargetSize" title="Full TU8 target size, not candidate size">· 10,960 B/);
  assert.match(html, /\(10\.70 KiB\)/);
  assert.match(html, /2,737 emitted/);
  const unknown = render({ ...base, workers: [{ ...target, words: undefined }] }).innerHTML;
  assert.doesNotMatch(unknown, /class="aTargetSize"/);
});

test('worker cards retain ID order and identity across target, status and score changes', () => {
  const roster = [
    { ...worker, worker: 'charlie', status: 'done', target: '82001000' },
    { ...worker, worker: 'alpha', stale: true, status: 'parked' },
    { ...worker, worker: 'bravo', status: 'running' },
  ];
  const node = render({ ...base, workers: roster });
  const order = () => Array.from(node.innerHTML.matchAll(/class="aCard" data-worker="([^"]+)"/g), m => m[1]);
  assert.deepEqual(order(), ['alpha', 'bravo', 'charlie']);
  renderAstra(node, { ...base, workers: [
    { ...roster[2], stale: true, status: 'blocked', words: 404, mine: 500, equal: 111 },
    { ...roster[0], status: 'parked', target: undefined },
    { ...roster[1], stale: false, status: 'running', target: '82003000', words: 1540, mine: 1511, equal: 48 },
  ] });
  assert.deepEqual(order(), ['alpha', 'bravo', 'charlie']);
  assert.match(node.innerHTML, /data-worker="alpha"[^]*?82003000/);
  assert.match(node.innerHTML, /data-worker="bravo"[^]*?Stale/);
});

const parserNote = { v: 1, target: '82001000', at: 400, label: 'Example parser', status: 'parked',
  steps: { map: 'checked', input: 'checked', rebuild: 'working', compare: 'working', verify: 'unchecked' },
  next: 'Review the shared read path.', evidence: '12 entries and 30 call destinations.',
  score: { equal: 2190, words: 2740, kind: 'rebound' } };

test('parked parser stays findable after worker pivots, with separate rebound checkpoint', () => {
  const v = { ...base, notes: [parserNote], workers: [{ ...worker, target: '82002000', words: 1810 }],
    targets: [{ ...worker, target: '82001000', status: 'parked', words: 2740, at: 475 }] };
  const { innerHTML: h } = render(v);
  assert.match(h, /What’s happening/);
  assert.match(h, /data-astra-open="82002000"/);
  assert.match(h, /Saved for later<\/small><button[^>]*data-astra-open="82001000"/);
  assert.match(h, /Example parser · 10,960 B/);
  assert.match(h, /2,190 \/ 2,740 words after resolving linker addresses/);
  assert.match(h, /Review the shared read path/);
  assert.match(h, /<time datetime="1970-01-01T00:06:40.000Z"[^>]*>[^<]*<\/time>/);
  assert.match(h, /Earlier worker report <time datetime="1970-01-01T00:07:55.000Z"/);
  assert.ok(h.indexOf('id="astraStructure"') > h.indexOf('class="aCards"'));
  assert.doesNotMatch(h, /type="checkbox"/);
});

test('fresh resume moves parser to matching, stale is labeled separately, worker order never changes', () => {
  const parser = { ...worker, worker: 'alpha', target: '82001000', words: 2740, equal: 2350, mine: 2741, at: 550 };
  const other = { ...worker, worker: 'bravo', target: '82004000', words: 1240 };
  const node = render({ ...base, workers: [other, parser], notes: [parserNote] });
  const order = () => Array.from(node.innerHTML.matchAll(/data-worker="([^"]+)"/g), m => m[1]);
  assert.match(node.innerHTML, /Featured checkpoint/);
  assert.match(node.innerHTML, /Worker is matching/);
  assert.doesNotMatch(node.innerHTML, /Saved for later/);
  assert.deepEqual(order(), ['alpha', 'bravo']);
  renderAstra(node, { ...base, workers: [{ ...parser, stale: true }, other], notes: [parserNote] });
  assert.match(node.innerHTML, /Worker report is stale/);
  assert.doesNotMatch(node.innerHTML, /Saved for later/);
  assert.deepEqual(order(), ['alpha', 'bravo']);
});

test('notes escape text and only an audited exact result can check final verification', () => {
  const note = { ...parserNote, label: '<img>', next: '<script>', steps: { ...parserNote.steps, verify: 'checked' } };
  const v = { ...base, notes: [note] };
  const proof = { ...worker, target: '82001000', words: 2740, mine: 2740, equal: 2740, exact: true };
  const partial = render({ ...v, targets: [proof] }).innerHTML;
  assert.match(partial, /&lt;img&gt;/);
  assert.match(partial, /&lt;script&gt;/);
  assert.doesNotMatch(partial, /<img>|<script>/);
  assert.match(partial, /Verify every byte and linker address<\/span><small>Unchecked/);
  const verified = render({ ...v, targets: [{ ...proof, relocs: true, audit: 'verified.log' }] }).innerHTML;
  assert.match(verified, /Verify every byte and linker address<\/span><small>Checked/);
  assert.match(verified, /No more matching needed/);
});


function cards(html) {
  return Array.from(html.matchAll(/<article class="aCard"[^]*?<\/article>/g), m => m[0]);
}

test('worker legend sits directly above the fixed roster, without inferring older free text', () => {
  const v = { ...base, workers: [{ ...worker, worker: 'zulu', status: 'parked', phase: 'paused' },
    { ...worker, worker: 'alpha', activity: 'Comparing blocks' },
    { ...worker, worker: 'bravo', status: 'idle', phase: '<script>' }] };
  const node = render(v);
  assert.match(node.innerHTML, /id="astraWorkerLegend"><summary><b>Worker legend<\/b>/);
  assert.match(node.innerHTML, /No update for 5 minutes. The worker may still be working./);
  assert.match(node.innerHTML, /Done does not mean a byte match/);
  assert.match(node.innerHTML, /<\/div><\/details><div class="aCards">/);
  const [alpha, bravo, zulu] = cards(node.innerHTML);
  assert.match(alpha, /data-worker="alpha"[^]*?Phase<\/small> <span>Activity not reported/);
  assert.match(bravo, /data-worker="bravo"[^]*?Phase<\/small> <span>Activity not reported/);
  assert.doesNotMatch(bravo, /<script>/);
  assert.match(zulu, /data-worker="zulu"[^]*?Phase<\/small> <span>Paused/);
});

test('phase, last reported state and freshness remain separate on the same card', () => {
  const a = { ...worker, worker: 'alpha', status: 'running', phase: 'comparing', stale: true };
  const b = { ...worker, worker: 'bravo', status: 'blocked', phase: 'verifying' };
  const [alpha, bravo] = cards(render({ ...base, workers: [b, a], now: 860 }).innerHTML);
  assert.match(alpha, /Last reported state: Running[^>]*>Running<\/span>/);
  assert.match(alpha, /class="aStatus a-Stale"[^>]*>Stale<\/span>/);
  assert.match(alpha, /Comparing blocks/);
  assert.match(alpha, /Reported <time[^>]*>6m ago/);
  assert.match(bravo, />Waiting<\/span>/);
  assert.match(bravo, /Checking bytes and linker addresses/);
  assert.doesNotMatch(bravo, /class="aStatus a-Stale"/);
});

test('exact phase does not earn an Exact badge without the same audited proof as before', () => {
  const candidate = { ...worker, phase: 'exact' };
  const [uncertain] = cards(render({ ...base, workers: [candidate] }).innerHTML);
  assert.match(uncertain, /Audit pending/);
  assert.doesNotMatch(uncertain, /Exact confirmed|class="aExact"/);
  const proof = { ...candidate, exact: true, relocs: true, audit: 'verified.log' };
  const [verified] = cards(render({ ...base, workers: [proof] }).innerHTML);
  assert.match(verified, /class="aExact">Exact/);
  assert.match(verified, /Exact confirmed/);
  const [older] = cards(render({ ...base, workers: [{ ...proof, phase: undefined }] }).innerHTML);
  assert.match(older, /class="aExact">Exact/);
  assert.match(older, /Activity not reported/);
});
