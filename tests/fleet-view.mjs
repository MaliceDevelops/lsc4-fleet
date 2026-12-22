// Run after npm --prefix portal-src run build with node --test tests/fleet-view.mjs.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fleetRows, fleetEvents } from '../portal/js/agents/fleet-view.js';
import { donePercent, partsOf } from '../portal/js/agents/matched-so-far.js';
import { demoRequest } from '../portal/js/shared/demo.js';
import { defaultLabel, fieldDefaults, matchesDefault } from '../portal/js/settings/defaults.js';
import { ALPHA_WARNING, BETA_WARNING, chooseProfile, CONNECT_NAMES, harnessProfileHtml, newAgent } from '../portal/js/settings/agent-forms.js';
import { completed, MATCHED_TITLE, routeLabel, routeOrder, routingHtml, suggestedSizes } from '../portal/js/shared/routing.js';
import { columns, rowHtml, sortRows } from '../portal/js/agents/worker-display.js';
import { inTab, page, rowId } from '../portal/js/agents/state.js';

const base = { addr: '82001234', batch: 1 };
const regular = {
  agents: [{ name: 'alpha', mode: 'Standard' }, { name: 'beta', mode: 'Rolling' }],
  now: 20,
  rows: [
    { ...base, agent: 'alpha', state: 'running', start: 5 },
    { ...base, agent: 'beta', state: 'exact', best: [4, 4], pr: 12, draft: true, pushed: true, last: 19 },
  ],
};

test('Standard and Rolling use the same data', () => {
  const rows = fleetRows(regular, 10);
  assert.deepEqual(rows.map(r => r.status), ['Active', 'Exact']);
  assert.equal(rows[0].seconds, 15);
  assert.equal(rows[1].score, '4/4');
  assert.equal(rows[1].pr, 12);
  assert.deepEqual(fleetEvents(regular).map(e => e[3]), ['beta', 'alpha']);
});

test('routed work retains its owner and identifies both first tries and fallbacks', () => {
  const workers = {
    ...regular,
    rows: [...regular.rows,
      { ...base, agent: 'muse', state: 'running', route: { first: 'beta', miss: 'claude' }, path: ['beta', 'muse', 'claude'], start: 17 },
      { ...base, batch: 2, agent: 'muse', state: 'queued', route: { first: 'beta' } }],
  };
  const rows = fleetRows(workers, 10);
  assert.deepEqual(rows.map(r => r.model), ['alpha', 'beta', 'claude', 'beta']);
  assert.equal(rows[2].agent, 'muse');
  assert.equal(new Set(rows.map(rowId)).size, 4);
  assert.equal(fleetEvents(workers)[1][4], 'Routed from muse');
});

test('rolling refill replaces returned work without carrying over results', () => {
  const row = { ...base, agent: 'beta', state: 'missed', returned: true };
  assert.equal(fleetRows({ ...regular, rows: [row] }, 10)[0].status, 'Released');
  const fresh = { ...base, agent: 'beta', state: 'queued', batch: 2 };
  assert.equal(fleetRows({ ...regular, rows: [fresh] }, 15)[0].status, 'Queued');
});

test('a second Claude model has its own name, uses the same connection and gets its own suggested sizes', () => {
  const preset = { connect: 'claude-cli', api_model: 'claude-opus-5-5',
    size_defaults: [['opus', ['1025-2048']], ['fable', ['2049-4096', '4097+']], ['', ['513-1024']]] };
  const opus = newAgent('claude-cli', preset, new Set());
  const fable = newAgent('claude-cli', preset, new Set([opus.name]), 'claude-fable-5-2');
  assert.equal(opus.name, 'opus');
  assert.equal(fable.name, 'fable');
  assert.equal(fable.connect, opus.connect);
  assert.equal(fable.api_model, 'claude-fable-5-2');
  assert.deepEqual(opus.size_bands, ['1025-2048']);
  assert.deepEqual(fable.size_bands, ['2049-4096', '4097+']);
  assert.deepEqual(suggestedSizes(preset, 'NEW-FABLE'), fable.size_bands);
  assert.deepEqual(suggestedSizes(preset, 'new-id'), ['513-1024']);
  assert.equal(newAgent('claude-cli', preset, new Set(['fable']), fable.api_model).name, 'fable2');
  const models = { opus: opus.api_model, harder: fable.api_model };
  assert.equal(routeLabel('harder', models), 'harder (fable 5.2)');
  const html = routingHtml('opus', { '33-64': [33, 64, '33-64 B'] },
    { size_bands: ['33-64'], routes: { '33-64': { miss: 'harder' } } }, ['opus', 'harder'], true, models);
  assert.match(html, /value="harder" selected>harder \(fable 5.2\)/);
  assert.doesNotMatch(html, /value="opus"/);
});

test('another model on an extra Claude account stays on that account', () => {
  const preset = { connect: 'claude-cli', api_model: 'claude-opus-5-6' };
  const extra = newAgent('claude-cli', preset, new Set(), 'claude-sonnet-5-6', 'claude-work');
  assert.equal(extra.claude_alias, 'claude-work');
  assert.equal('claude_alias' in newAgent('claude-cli', preset, new Set()), false);
  assert.equal(fieldDefaults(extra, preset).claude_alias, '');
});

test('routing previews include the owner between the first try and escalation', () => {
  assert.deepEqual(routeOrder('opus', { first: 'fable' }), ['fable', 'opus']);
  assert.deepEqual(routeOrder('opus', { miss: 'fable' }), ['opus', 'fable']);
  assert.deepEqual(routeOrder('opus', { first: 'deepseek', miss: 'fable' }), ['deepseek', 'opus', 'fable']);
});

test('demo saves stay in this tab and cross between Settings and Agents without live requests', async t => {
  const storage = new Map();
  const original = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
  } });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'sessionStorage', original);
    else delete globalThis.sessionStorage;
  });
  const agent = { name: 'opus', demoId: 'opus', connect: 'claude-cli', api_model: 'old', size_bands: ['33-64'] };
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/demo.json');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.body, undefined);
    return { ok: true, json: async () => ({
      '/api/settings': { settings: { agents: [{ ...agent }] }, bands: { '33-64': [33, 64, '33-64 B'] }, jobs: {} },
      '/api/workers': { agents: [{ name: 'opus' }], rows: [{ agent: 'opus', path: ['opus'] }] },
      '/api/state': { batches: { opus: {} } },
    }) };
  });
  const { settings } = await demoRequest('/api/settings');
  Object.assign(settings.agents[0], { name: 'primary', api_model: 'new', rolling: true });
  settings.agents.push({ name: 'fable', connect: 'claude-cli', size_bands: [] });
  await demoRequest('/api/settings', settings);
  const { agents, rows } = await demoRequest('/api/workers');
  assert.deepEqual(agents.map(a => a.name), ['primary', 'fable']);
  assert.deepEqual([agents[0].model, agents[0].mode, rows[0].path], ['new', 'Rolling', ['primary']]);
  const routes = { '33-64': { first: 'fable' } };
  await demoRequest('/api/agents/routing', { agent: 'primary', size_bands: ['33-64'], routes });
  await assert.rejects(demoRequest('/api/agents/routing', { agent: 'primary', size_bands: [], routes }));
  assert.deepEqual((await demoRequest('/api/settings')).settings.agents[0].routes, routes);
  for (const path of ['/api/key', '/api/fleet', '/api/job', '/api/acl']) {
    await assert.rejects(demoRequest(path, {}), /disabled/);
  }
  storage.clear();
  assert.deepEqual((await demoRequest('/api/settings')).settings.agents, [agent]);
});

test('a range is complete only when all code has matched, including SDK exclusions', () => {
  assert.equal(MATCHED_TITLE, 'all functions matched');
  assert.equal(completed({ total: 10, matched: 10, sdk: 0 }), true);
  assert.equal(completed({ total: 10, matched: 9, sdk: 1 }), true);
  assert.equal(completed({ total: 10, matched: 8, sdk: 1, held: { open: 0, claimed: 1 } }), false);
  assert.equal(completed({ total: 0, matched: 0, sdk: 0 }), false);
});

test('the per-band percent counts SDK/linker as done, so "0 left" and the percent never disagree', () => {
  // The band the user hit: 7256 matched + 267 SDK = 7523 total, "0 left". Must read 100%, not 96.5%.
  assert.equal(donePercent({ matched: 7256, sdk: 267, total: 7523 }), '100.0%');
  assert.equal(donePercent({ matched: 8, sdk: 2, total: 10 }), '100.0%');
  // Partial progress keeps the SDK share in the numerator: 5 matched + 2 SDK out of 10 = 70%.
  assert.equal(donePercent({ matched: 5, sdk: 2, total: 10 }), '70.0%');
  assert.equal(donePercent({ matched: 0, sdk: 0, total: 10 }), '0.0%');
  assert.equal(donePercent({ matched: 0, sdk: 0, total: 0 }), '\u2014');
});

test('the model, connection and provider preset supply the displayed defaults', () => {
  const claude = { connect: 'claude-cli', api_model: 'claude-opus-5-5' };
  const opus = newAgent('claude-cli', claude, new Set());
  const fable = { ...opus, api_model: 'claude-fable-5-2', rolling: true };
  assert.equal(fieldDefaults(opus, claude).harness_profile, 'standard');
  assert.equal(fieldDefaults(opus, claude).cpu_preflight, true);
  assert.equal(fieldDefaults(opus, claude).cli_session, false);
  assert.equal(fieldDefaults(opus, claude).stack_search, 'standard');
  assert.equal(fieldDefaults(fable, claude).harness_profile, 'standard');
  assert.equal(fable.harness_profile, undefined);
  assert.equal(fieldDefaults(fable, claude).pr_rows, 20);
  assert.equal(fieldDefaults(opus, claude).pr_rows, 0);
  assert.equal(fieldDefaults(opus, claude).jobs, opus.jobs);
  const provider = { connect: 'direct', defaults: { jobs: 10, batch: 60, adaptive: true, max_tokens: 48000, stream: true } };
  const api = newAgent('example', provider, new Set());
  const defaults = fieldDefaults({ ...api, max_tokens: 12000 }, provider);
  assert.equal(defaults.jobs, api.jobs);
  assert.equal(defaults.batch, api.batch);
  assert.equal(defaultLabel(api, 'max_tokens', defaults.max_tokens), '48,000');
  assert.equal(defaultLabel(api, 'adaptive', defaults.adaptive), 'On');
});

test('the Harness profile dropdown shows beta only selected when saved for that agent', () => {
  const ordinary = harnessProfileHtml({});
  const beta = harnessProfileHtml({ harness_profile: 'combined-beta' });
  assert.match(ordinary, /<select[^>]*data-k="harness_profile"/);
  assert.match(ordinary, /<option value="standard" selected>Standard<\/option>/);
  assert.match(ordinary, /<option value="combined-beta" >Combined matching \(beta\)<\/option>/);
  assert.match(beta, /<option value="combined-beta" selected>Combined matching \(beta\)<\/option>/);
  assert.doesNotMatch(beta, /<option value="standard" selected>/);
});

test('an alpha profile is chosen only after a yes, and a no leaves the page unchanged', () => {
  function choose(before, value, answer) {
    const box = { value, dataset: { chosen: before } };
    const seen = { asked: [], stopped: false };
    chooseProfile({ stopPropagation: () => { seen.stopped = true; } }, box,
      question => { seen.asked.push(question); return answer; });
    assert.equal(box.dataset.chosen, box.value);
    return { ...seen, value: box.value };
  }
  for (const alpha of ['frontier', 'frontier-rust']) {
    assert.deepEqual(choose('standard-rust', alpha, false), { asked: [ALPHA_WARNING], stopped: true, value: 'standard-rust' });
    assert.deepEqual(choose('standard', alpha, true), { asked: [ALPHA_WARNING], stopped: false, value: alpha });
  }
  assert.deepEqual(choose('frontier', 'frontier-rust', false), { asked: [], stopped: false, value: 'frontier-rust' });
  assert.deepEqual(choose('frontier', 'standard', false), { asked: [], stopped: false, value: 'standard' });
  assert.deepEqual(choose('standard', 'combined-beta', true), { asked: [BETA_WARNING], stopped: false, value: 'combined-beta' });
  assert.deepEqual(choose('frontier', 'combined-beta', false), { asked: [BETA_WARNING], stopped: true, value: 'frontier' });
  assert.deepEqual(choose('combined-beta', 'standard', false), { asked: [], stopped: false, value: 'standard' });
  for (const part of ['increase your usage', 'not been intensively tested', '#contributors Discord channel']) {
    assert.ok(ALPHA_WARNING.includes(part), part);
  }
});

test('all connections start with near-miss sharing on and an 80% threshold', () => {
  for (const connect of Object.keys(CONNECT_NAMES)) {
    const preset = { connect };
    const agent = newAgent(connect, preset, new Set());
    assert.equal(agent.share_near, true);
    const defaults = fieldDefaults({ ...agent, share_near: false }, preset);
    assert.equal(defaults.share_near, true);
    assert.equal(agent.near_priority, 'near');
    assert.equal(defaults.near_priority, 'near');
    assert.equal(defaults.near_pct, 80);
    assert.equal(matchesDefault('share_near', false, String(defaults.share_near)), false);
  }
});

test('the run badge compares effective form values and recognizes restored defaults', () => {
  assert.equal(matchesDefault('jobs', '1', '1'), true);
  assert.equal(matchesDefault('jobs', '3', '1'), false);
  assert.equal(matchesDefault('rolling', true, 'false'), false);
  assert.equal(matchesDefault('rolling', false, 'false'), true);
  assert.equal(matchesDefault('max_tokens', '', '24000'), true);
  assert.equal(matchesDefault('max_tokens', '', '48000'), false);
  assert.equal(matchesDefault('loop', '', 'search'), false);
  assert.equal(matchesDefault('ramp', '0', '5'), false);
  assert.equal(matchesDefault('ramp', '', '5'), true);
  assert.equal(matchesDefault('close', '', '5'), false);
});

test('C++ progress counts unheld network work as open and PRs as held', () => {
  const size = { total: 30, matched: 10, sdk: 2 };
  const expected = { matched: 10, sdk: 2, yours: 3, open: 9, others: 6 };
  const held = { yours: 3, open: 9, claimed: 1, handout: 3, pr: 2 };
  assert.deepEqual(partsOf({ ...size, held }), expected);
  const old = { ...held, open: 4, network: 4, not_out: 1 };
  assert.deepEqual(partsOf({ ...size, held: old }), expected);
  assert.deepEqual(partsOf({ ...size, held: null }), { matched: 10, sdk: 2 });
});

test('Functions displays the worker log with compact times and separate sortable counters', t => {
  const snapshot = {
    now: 9000,
    rows: [{ ...base, agent: 'muse', worker: 'muse2', bytes: 312, state: 'running',
      phase: 'ask', since: 8880, last: 8880, start: 2280, best: [76, 78],
      compiles: 163, replies: 43, failed: 1, tok: [1600000, 100000] }],
  };
  const previous = { ...page };
  t.after(() => Object.assign(page, previous));
  Object.assign(page, { workers: snapshot, frozen: true, frozenAt: 10, sampledAt: 10 });
  const [row] = fleetRows(snapshot, 10);
  assert.deepEqual(columns.map(c => c.label), ['Function', 'Bytes', 'Worker', 'Now', 'Best match',
    'Compiles', 'Replies', 'Failed calls', 'Tokens', 'Time', 'Last step']);
  assert.deepEqual(columns.map(c => c.cell(row).replace(/<[^>]*>/g, '')), [
    base.addr, '312', 'muse2', 'Thinking 2 min', '76/78', '163', '43', '1', '1.7M', '1 h 52 min', '2 min ago',
  ]);
  assert.match(rowHtml(row), /class="failures">1/);
  row.workerRow.worker = '<unsafe>';
  assert.doesNotMatch(rowHtml(row), /<unsafe>/);
});

test('worker sorts use raw values and distinguish a missing log from zero failed calls', () => {
  const rows = fleetRows({ now: 20, rows: [
    { ...base, agent: 'alpha', state: 'queued' },
    { ...base, agent: 'beta', state: 'running', best: [5, 6], tok: [1100, 300], failed: 0 },
    { ...base, agent: 'gamma', state: 'running', best: [8, 12], tok: [900, 512], failed: 3 },
  ] }, 10);
  function first(label, ascending) {
    sortRows(rows, { column: columns.find(c => c.label === label), ascending });
    assert.equal(rows[2].agent, 'alpha');
    return rows[0].agent;
  }
  assert.equal(first('Failed calls', true), 'beta');
  assert.equal(first('Failed calls', false), 'gamma');
  assert.equal(first('Tokens', false), 'gamma');
  assert.equal(first('Best match', false), 'beta');
});

test('interrupted work and retries stay unfinished and retain their last logged time', () => {
  const rows = fleetRows({ now: 100, rows: ['stopped', 'error', 'handoff', 'released', 'missed']
    .map(state => ({ ...base, agent: 'alpha', state, start: 10, last: 40 })) }, 10);
  assert.deepEqual(rows.map(r => r.status), ['Stopped', 'Retry', 'Handoff', 'Released', 'Miss']);
  assert.deepEqual(rows.filter(r => inTab(r, 'Remaining')), rows.slice(0, 3));
  assert.equal(inTab(rows[0], 'Active'), true);
  assert.equal(rows[0].seconds, 30);
  assert.match(rowHtml(rows[0]), />Stopped</);
  assert.match(rowHtml(rows[1]), />Failed</);
});
