'use strict';

const byId = (id) => document.getElementById(id);
const labels = {
  queued: 'Queued', claimed: 'Claimed', working: 'Working', exact: 'Exact',
  improved_miss: 'Improved near miss', unchanged_miss: 'Unchanged near miss',
  matching: 'Matching', idle: 'Idle', dashboard: 'Dashboard', blocked: 'Blocked',
  unclaimed: 'Unclaimed', pending_release: 'Release pending', released: 'Released',
  none: 'Not published', staged: 'Staged locally', open: 'Open', merged: 'Merged',
};
const number = new Intl.NumberFormat();
let view = null;
const set = (id, value) => { byId(id).textContent = value; };
const shown = (id, display) => { byId(id).hidden = !display; };
const label = (key) => labels[key] || key;
const element = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const pill = (key, text) => element('span', text || label(key), 'pill ' + key);
const age = (secs) => secs < 60 ? secs + 's ago' :
  secs < 3600 ? Math.floor(secs / 60) + 'm ago' : Math.floor(secs / 3600) + 'h ago';
const wordScore = (row) => {
  if (row.before === undefined) return number.format(row.after) + '/' + number.format(row.words) + ' words';
  const score = (value) => number.format(value) + '/' + number.format(row.words);
  return score(row.before) + ' → ' + score(row.after) + ' words';
};
const byPhase = {working: 0, claimed: 1, queued: 2, exact: 3, improved_miss: 4, unchanged_miss: 5};

function agentCard(data) {
  const card = element('article', undefined, 'agent' + (data.stale ? ' stale' : ''));
  const top = element('div', undefined, 'agentTop');
  top.append(element('strong', data.agent), pill(data.mode));
  const detail = element('div', data.current ? '0x' + data.current : 'No active target', data.current ? 'mono' : '');
  const updated = element('small', 'Updated ' + age(data.age_seconds));
  card.append(top, detail, updated);
  if (data.stale) card.append(pill('stale', 'Stale update'));
  return card;
}

function retryRow(data) {
  const li = element('li');
  const ref = element('span', '0x' + data.address, 'mono');
  const score = element('small', wordScore(data.result));
  li.append(ref, score);
  return li;
}

function matchesFilter(row, value) {
  if (value === 'all') return true;
  if (value === 'queued') return row.status === 'queued';
  if (value === 'active') return row.claim === 'claimed' && ['claimed', 'working', 'queued'].includes(row.status);
  if (value === 'exact') return row.result?.status === 'exact';
  if (value === 'miss') return row.result && row.result.status !== 'exact';
  if (value === 'pending') return row.pending;
  return row.retry_candidate;
}

function targetRow(data) {
  const tr = element('tr');
  const work = element('td');
  work.append(pill(data.pending ? 'pending' : data.status, data.pending ? 'Result reported' : label(data.status)));
  work.append(element('small', label(data.claim)));
  if (data.stale && data.status === 'working') work.append(pill('stale', 'Stale update'));

  const result = element('td');
  const receipt = data.submission || data.result;
  if (data.submission) {
    result.append(pill('pending', 'Awaiting verification'));
    result.append(element('small', label(data.submission.status) + ' reported · ' + wordScore(data.submission)));
    if (data.result) result.append(element('small', 'Prior verified: ' + wordScore(data.result)));
  } else if (data.result) {
    result.append(pill(data.result.status, label(data.result.status) + ' · verified'));
    const score = wordScore(data.result) +
      (data.result.runs === undefined ? '' : ' · ' + number.format(data.result.runs) + ' runs');
    result.append(element('small', score));
  } else {
    result.append(element('small', 'No verified result'));
  }

  const pr = element('td');
  if (receipt && receipt.pr_state !== 'none') {
    pr.append(pill(receipt.pr_state, label(receipt.pr_state) + (receipt.pr_number ? ' · #' + receipt.pr_number : '')));
  } else {
    pr.append(element('small', receipt ? 'Not published' : '—'));
  }
  tr.append(element('td', '0x' + data.address, 'mono'), element('td', data.publisher), work, result, pr);
  return tr;
}

function drawTargets() {
  if (!view) return;
  const search = byId('search').value.trim().replace(/^0x/i, '').toUpperCase();
  const filter = byId('filter').value;
  const rows = view.targets.filter((row) => row.address.includes(search) && matchesFilter(row, filter));
  rows.sort((left, right) => byPhase[left.status] - byPhase[right.status] || left.address.localeCompare(right.address));
  byId('targetRows').replaceChildren(...rows.map(targetRow));
  shown('targetEmpty', !rows.length);
  set('targetEmpty', view.targets.length ? 'No targets match this view.' : 'No target reports yet.');
  set('targetCount', number.format(rows.length) + ' of ' + number.format(view.targets.length));
}

function draw(data) {
  view = data;
  const summary = data.summary;
  set('exact', number.format(summary.exact));
  set('exactBytes', number.format(summary.exact_bytes) + ' bytes verified');
  set('merged', number.format(summary.merged_exact));
  set('mergedBytes', number.format(summary.merged_exact_bytes) + ' bytes merged');
  set('improved', number.format(summary.improved_miss));
  set('unchanged', number.format(summary.unchanged_miss) + ' unchanged');
  set('queued', number.format(summary.queued));
  set('active', number.format(summary.claimed) + ' active claims · ' + number.format(summary.working) + ' working');
  set('pending', number.format(summary.pending));
  const agents = data.agents;
  byId('agentGrid').replaceChildren(...agents.map(agentCard));
  shown('agentsEmpty', !agents.length);
  set('agentsCount', number.format(agents.length) + ' reported · ' + number.format(summary.stale_agents) + ' stale');
  const retries = data.targets.filter((target) => target.retry_candidate);
  byId('retryList').replaceChildren(...retries.map(retryRow));
  shown('retryEmpty', !retries.length);
  set('retryCount', number.format(retries.length));
  const notice = data.summaries_skipped ?
    number.format(data.summaries_skipped) + ' invalid or unreadable snapshots skipped.' : '';
  shown('notice', Boolean(notice));
  set('notice', notice);
  set('refreshTime', 'Updated ' + new Date(data.as_of).toLocaleTimeString());
  drawTargets();
}

async function refresh() {
  const signal = byId('signal');
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), 3500);
  try {
    const response = await fetch('/api/status', {cache: 'no-store', signal: timeout.signal});
    if (!response.ok) throw new Error('Status unavailable');
    draw(await response.json());
    set('signal', 'Local status connected');
    signal.className = 'connection ready';
  } catch {
    set('signal', 'Local status unavailable');
    signal.className = 'connection problem';
    set('notice', view ? 'Could not refresh. Showing the last report.' : 'Could not load local status.');
    shown('notice', true);
  } finally {
    clearTimeout(timer);
    setTimeout(refresh, 10000);
  }
}

byId('search').addEventListener('input', drawTargets);
byId('filter').addEventListener('change', drawTargets);
refresh();
