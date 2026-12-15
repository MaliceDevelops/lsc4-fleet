'use strict';
// The settings page: reads /api/settings, saves with POSTs that carry X-Portal (server.py refuses any other). Keys go
// one way only: typed here, stored by the server, never sent back.
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const CONNECT = { direct: 'API key, direct', litellm: 'API key or cloud login, through LiteLLM', 'claude-cli': 'Claude subscription (claude CLI)', 'codex-cli': 'ChatGPT subscription (codex CLI)', 'opencode-cli': 'OpenCode free models (OpenCode app)', 'agy-cli': 'Google AI subscription (Antigravity CLI)' };
let V = null;   // the last /api/settings answer
let dirty = false;
let finding = false;   // Find files was running at the last poll

// this start's pass for the portal (start.cmd opens this page with it after '#'): kept for this portal's own pages only
const PASS = (h => { if (/^[\w-]{20,}$/.test(h)) { localStorage.setItem('portal-pass', h); history.replaceState(null, '', location.pathname + location.search); }
  return localStorage.getItem('portal-pass') || ''; })(location.hash.slice(1));
async function api(path, body) {
  const r = await fetch(path, body === undefined ? { cache: 'no-store', headers: { 'X-Portal-Token': PASS } } : {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Portal': '1', 'X-Portal-Token': PASS }, body: JSON.stringify(body) });
  const o = await r.json().catch(() => ({ error: 'the portal answered ' + r.status }));
  $('#err').hidden = !o.error;
  $('#err').textContent = o.error || '';
  if (o.error) throw new Error(o.error);
  return o;
}

const logo = p => p.logo ? `<div class="logo"><img src="${esc(p.logo)}" alt=""></div>` : `<div class="logo letter">${esc((p.label || '?')[0])}</div>`;
const field = (a, k, label, help, attrs = '') => `<label class="f"><span>${label}</span><input data-k="${k}" value="${esc(a[k] ?? '')}" ${attrs} spellcheck="false">${help ? `<small>${help}</small>` : ''}</label>`;
// a preset with a known model list (billy 12-15): a dropdown, the CLI's default and any id already saved kept as choices
const modelPick = (a, models) => { const ids = models.map(m => m[0]), cur = a.api_model || '';
  const opts = [['', "The CLI's default"], ...models, ...(cur && !ids.includes(cur) ? [[cur, cur]] : [])];
  return `<label class="f"><span>Model</span><select data-k="api_model">${opts.map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select><small>uses your plan's limits: Haiku uses the least</small></label>`; };
const pill = (on, off) => off ? '<span class="pill off">off</span>' : on ? '<span class="pill working"><span class="still"></span>running</span>' : '<span class="pill">stopped</span>';

// a helper runs inside the fleet of the agent it helps
const agentPill = (a, running) => a.helps && a.enabled !== false ? `<span class="pill ${running.includes(a.helps) ? 'working' : ''}">helps ${esc(a.helps)}</span>` : pill(running.includes(a.name), a.enabled === false);

// a helper's own few settings: the rest of the form says nothing about it
function helperFields(a) {
  const quota = ['codex-cli', 'agy-cli'].includes(a.connect);
  return [
    field(a, 'close', 'Close misses only: at most', 'this many instructions short, after all the tries of the agent it helps. Empty: every miss, one at a time', 'type="number" min="1" max="50"'),
    !a.close ? '' : field(a, 'close_pct', '... or at least matched (%)', 'a bigger function goes to it this much matched, however many instructions are left. Empty: 95. 0: only the count above', 'type="number" min="0" max="99"'),
    !a.close ? '' : field(a, 'group', 'Functions per conversation', 'Empty: 5', 'type="number" min="1" max="10"'),
    !a.close ? '' : field(a, 'turns', 'Replies per conversation', 'at most. It ends sooner when four in a row bring nothing closer. Empty: 10', 'type="number" min="1" max="30"'),
    !a.close || !quota ? '' : field(a, 'keep', 'Quota to keep, 5 hours (%)', 'no new conversation when this much or less is left. Empty: 20', 'type="number" min="0" max="95"'),
    !a.close || !quota ? '' : field(a, 'keep_week', 'Quota to keep, week (%)', 'the same for the week. Empty: 10', 'type="number" min="0" max="95"'),
  ].join('');
}

function agentForm(a, i) {
  const p = V.presets[a.preset] || {}, cli = a.connect.endsWith('-cli'), nokey = p.nokey || cli;
  const jobs = V.settings.agents.filter(x => x.name && x.name !== a.name && !x.helps).map(x => x.name);
  if (a.helps && !jobs.includes(a.helps)) jobs.push(a.helps);
  const effort = cli && a.connect !== 'codex-cli' ? '' : `<label class="f"><span>Reasoning effort</span><select data-k="effort">${['', 'low', 'medium', 'high', 'max'].map(k => `<option value="${k}" ${(a.effort || '') === k ? 'selected' : ''}>${k || 'not sent'}</option>`).join('')}</select>${a.helps || cli ? '' : '<small>the several-variants loop asks for max on near misses and low after an unusable reply</small>'}</label>`;
  const keys = (a.keys || []).map((k, n) => `<span class="chip ${k.set ? 'hi' : 'lo'}">key ${n + 1} ${k.set ? 'saved' : 'empty'}<button class="x" data-drop="${esc(k.name)}" title="Remove key ${n + 1}" aria-label="Remove key ${n + 1}">✕</button></span>`).join('');
  const more = [
    a.connect === 'litellm' ? field(a, 'litellm_model', 'LiteLLM model', 'provider/model, as LiteLLM names it') : '',
    a.connect === 'litellm' ? field(a, 'base_url', 'API address', 'empty unless the provider needs one') : '',
    field(a, 'model', 'Model in your Agent line', 'empty: the model id'),
    a.helps && a.close ? '' : `<label class="f"><span>Search loop</span><select data-k="loop">${[['', 'One file per reply'], ['search', 'Several variants per reply']].map(([k, v]) => `<option value="${k}" ${(a.loop || '') === k ? 'selected' : ''}>${v}</option>`).join('')}</select><small>several variants: more compiles per reply, best with the Docker sandbox's open containers</small></label>`,
    a.helps && a.close ? '' : field(a, 'runs', 'Tries per function', 'compiles of the model\'s code, with several variants per reply. Empty: 20, 24 or 30 by size. More tries hold a hard function\'s slot longer', 'type="number" min="1" max="1000"'),
    a.helps ? '' : field(a, 'early_stop', 'Stop early after', 'with several variants per reply: a function below 80% of its instructions right is released after this many tries without a better score, or after 100 tries in all (this many, if more), and any function after 5 hours. Empty: never', 'type="number" min="0" max="1000"'),
    a.helps ? '' : `<label class="f"><span>Share near misses</span><input type="checkbox" class="switch" data-k="share_near" ${a.share_near === true ? 'checked' : ''}><small>the best code for functions that used all their tries and got at least the percent below of the instructions right goes in the C++ repo\'s near-misses folder, with its PRs</small></label>`,
    a.helps ? '' : field(a, 'near_pct', 'Share near misses at or above', 'percent of instructions right a miss needs to be shared. Empty: 80', 'type="number" min="1" max="100" step="1"'),
    a.name === 'muse' && !a.helps ? `<label class="f"><span>Overnight mode</span><input type="checkbox" class="switch" data-k="overnight" ${a.overnight === true ? 'checked' : ''}><small>the Agents page runs this agent: rows sorted into tiers, and the hard ones handed to one Claude subscription (Sonnet, Opus) through the Claude CLI, after you confirm its usage credits are off. Off: the fleet\'s own loop, no Claude</small></label>` : '',
    a.helps ? '' : effort,
    cli ? '' : `<label class="f"><span>Stream replies</span><input type="checkbox" class="switch" data-k="stream" ${a.stream === true ? 'checked' : ''}><small>for a provider that drops long requests</small></label>`,
    p.usage_url ? field(a, 'usd_per_hour', 'Spending limit, dollars an hour', 'of the whole account, whoever uses it. 0: no limit', 'type="number" min="0" step="any"') : '',
    cli ? '' : field(a, 'max_tokens', 'Max tokens per reply', 'empty: 24000. Lower it if the provider refuses; 0 sends none', 'type="number" min="0"'),
  ].join('');
  return `<div class="agent agent-form${a.enabled === false ? ' offline' : ''}" data-i="${i}" data-name="${esc(a.name)}">
    <div class="a-head">${logo(p)}
      <div><div class="a-name">${esc(a.name || 'new agent')}</div><div class="a-model">${esc(a.api_model || p.label || 'Custom')}</div></div>
      ${agentPill(a, V.running)}
      <input type="checkbox" class="switch" data-k="enabled" ${a.enabled === false ? '' : 'checked'} title="Enabled" aria-label="${esc(a.name)} enabled"></div>
    <div class="fields">
      ${field(a, 'name', 'Name', 'Lowercase. Names your claims, branches and PRs.')}
      <label class="f"><span>How it connects</span><select data-k="connect">${Object.entries(CONNECT).map(([k, v]) => `<option value="${k}" ${a.connect === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      ${a.connect === 'direct' ? field(a, 'base_url', 'API address', 'base URL, before /chat/completions') : ''}
      ${p.models && a.connect === p.connect ? modelPick(a, p.models) : field(a, 'api_model', 'Model id', cli ? 'empty: the CLI\'s default' : 'exactly as the provider names it')}
      <label class="f"><span>Its job</span><select data-k="helps"><option value="">Claims functions of its own</option>${jobs.map(n => `<option value="${esc(n)}" ${a.helps === n ? 'selected' : ''}>Helps ${esc(n)}</option>`).join('')}</select><small>${a.helps ? `claims nothing: it takes over functions ${esc(a.helps)} missed, and its matches go in ${esc(a.helps)}'s PRs. Restart ${esc(a.helps)} after a change here` : 'or takes over functions another agent missed'}</small></label>
      ${a.helps ? effort + helperFields(a) : `${!cli && a.adaptive === true ? '' : field(a, 'jobs', 'Functions it works on at once', cli ? 'each function gets its own separate Claude session (one claude -p run, no sub-agents). This many run at the same time, each on a different function. All of them use your one plan\'s limits' : (a.keys || []).length > 1 ? `side by side, for each key: with your ${a.keys.length} keys, up to ${a.keys.length} times as many` : 'side by side, for each key. More keys: more at once', 'type="number" min="1" max="16"')}
      ${field(a, 'ramp', 'Ramp up on start, minutes', `after a start or restart, functions at the same time rise evenly to the full number over this many minutes${cli ? '' : ', on every key alike'}${(a.keys || []).length > 1 ? ` (your ${a.keys.length} keys each ramp their own share)` : ''}. Every function recompiles and asks the provider at once after a restart: with many at the same time that burst alone runs into rate limits (429s). 0: all at once. Empty: 5`, 'type="number" min="0" max="60"')}
      ${cli ? '' : `<label class="f"><span>As many as the provider keeps up with</span><input type="checkbox" class="switch" data-k="adaptive" ${a.adaptive === true ? 'checked' : ''}><small>${a.adaptive === true ? 'on: functions at the same time rise while more of them bring more output, and drop when the provider refuses' : 'sets the functions at the same time by itself, from the replies that come back'}</small></label>`}
      <label class="f"><span>Rolling claims</span><input type="checkbox" class="switch" data-k="rolling" ${a.rolling === true ? 'checked' : ''}><small>${a.rolling === true ? 'on: free slots get new functions while slow ones keep running' : 'off: a whole batch per claim, once half the slots are free. On: free slots get new functions while slow ones keep running. Ask the repo manager first: more, smaller claims'}</small></label>
      ${a.rolling === true ? '' : field(a, 'batch', 'Functions per claim', a.pr_rows ? 'claimed together, as one batch' : 'claimed together, as one batch with one PR', 'type="number" min="1" max="200"')}
      ${field(a, 'pr_rows', 'Matches per PR', `a PR goes out for review at this many matches, while slow functions run on in a draft. It grows past that while your other open PRs reach the PR limit. Empty: ${a.rolling === true ? '20' : 'one PR per batch'}`, 'type="number" min="1" max="200"')}
      ${field(a, 'max_bytes', 'Biggest function, bytes', 'the agent claims none bigger, and the smallest first. Empty: 256. Bigger ones match less often and make longer prompts', 'type="number" min="1" max="100000"')}`}
    </div>
    <details class="more"><summary>More options</summary><div class="fields">${more}</div></details>
    <div class="row">${nokey ? `<span class="small muted">${a.connect === 'opencode-cli' ? 'No key: OpenCode\'s free models, through the OpenCode app on this PC. Its daily free limit applies. Its agent can\'t run commands, edit files, fetch web pages or read your files here, and none of your own OpenCode settings, plugins or MCP servers load.' : cli ? 'Uses the subscription the CLI is signed in to on this PC; its usage limits apply.' : 'No key: it signs in with <span class="mono">aws login</span>.'}</span>`
      : `<div class="keys">${keys || '<span class="chip lo">no key yet</span>'}</div>
         <div class="keyrow"><input type="password" class="newkey" placeholder="Paste an API key" autocomplete="off" aria-label="New API key for ${esc(a.name)}"><button data-act="key">Add key</button></div>`}</div>
    <div class="a-foot"><button data-act="test" title="One tiny request through the same code the fleet uses">Test</button>
      <button data-act="dryrun" ${a.helps ? 'hidden' : ''} title="nextbatch picks rows for this agent and posts nothing">Dry-run claim</button>
      <button data-act="restart" ${V.running.includes(a.name) ? '' : 'hidden'}>Restart</button>
      <button data-act="remove" class="quiet">Remove</button></div>
    <div class="joblog" data-log="${esc(a.name)}"></div></div>`;
}

function addTile(o) {
  return `<div class="add-agent"><h3>Add an agent</h3><p class="muted small">Pick what you have. Each API key runs as its own worker.</p>
    <div class="providers">${Object.entries(o.presets).map(([k, p]) => `<button class="prov" data-preset="${k}">${logo(p)}<span>${esc(p.label)}</span></button>`).join('')}</div></div>`;
}

function readForm() {
  const s = { ...V.settings };
  for (const k of ['files', 'xdk', 'image', 'cpp_repo', 'rust_repo', 'portal_port', 'max_prs']) s[k] = $('#' + k).value;
  s.report_to_map = $('#report_to_map').checked;
  s.agents = [...document.querySelectorAll('.agent-form')].map(el => {
    const a = { ...V.settings.agents[+el.dataset.i] };
    for (const inp of el.querySelectorAll('[data-k]')) a[inp.dataset.k] = inp.type === 'checkbox' ? inp.checked : inp.value.trim();
    if (!a.model) delete a.model;
    return a;
  });
  return s;
}

function draw(o) {
  V = o;
  const s = o.settings;
  $('#me').innerHTML = o.me ? `<span class="dot on"></span> ${esc(o.me)}${o.push == null ? '' : ` <span class="small muted">· pushing to ${o.push ? `your fork <span class="mono">${esc(o.push)}</span>` : 'the C++ repo'}</span>`}` : '<span class="bad">not signed in: run <span class="mono">gh auth login</span></span>';
  for (const k of ['files', 'xdk', 'image', 'cpp_repo', 'rust_repo', 'portal_port', 'max_prs']) $('#' + k).value = s[k] ?? '';
  $('#report_to_map').checked = !!s.report_to_map;
  $('#agents').innerHTML = s.agents.map(agentForm).join('') + addTile(o);
  drawLive(o);
}

function lines(l) {   // check lines are "ok <item>  <detail>" / "NO <item>  <fix>"; the rest are plain log lines
  const m = /^(ok|NO) (.+?) {2}(.*)$/.exec(l);
  return m ? `<div class="ck ${m[1] === 'ok' ? 'ok' : 'no'}"><i aria-label="${m[1] === 'ok' ? 'passed' : 'failed'}">${m[1] === 'ok' ? '✓' : '✕'}</i><b>${esc(m[2])}</b><span title="${esc(m[3])}">${esc(m[3])}</span></div>`
    : `<div class="ck log ${/^error/.test(l) ? 'no' : ''}"><span>${esc(l)}</span></div>`;
}

let waitWas = '';
// what the LSC4 map asked for that could send the work elsewhere or run something here: done only once you OK it here
const ASKS = {
  repo: (n, x) => `<b>The LSC4 map asks this PC to work in the GitHub repo <span class="mono">${esc(x.value)}</span> (${n === 'cpp_repo' ? 'C++ repo' : 'Rust repo'}).</b>
    The fleet runs that repo's own tools on this PC. OK it only if you typed that repo on the map yourself.`,
  path: (n, x) => `<b>The LSC4 map asks to set this PC's ${n === 'path_xdk' ? 'XDK folder' : 'game image'} to <span class="mono">${esc(x.value)}</span>.</b>
    ${n === 'path_xdk' ? "The fleet runs that folder's compiler on this PC." : 'The fleet shows the AI words from that file.'} OK it only if you typed that path on the map yourself.`,
  add: (n, x) => `<b>The LSC4 map asks to add ${esc(x.label)}: an AI app that runs on this PC.</b> OK it only if you pressed that on the map yourself.`,
  lm: (n, x) => `<b>The LSC4 map asks to ${x.connect ? `switch ${esc(n.slice(3))} to LiteLLM, sending its work` : `send ${esc(n.slice(3))}'s work through LiteLLM`}
    as <span class="mono">${esc(('route' in x ? x.route : x.litellm_model) || '(none)')}</span>.</b>
    That name picks the provider it goes to. OK it only if you typed it on the map yourself.`,
  pair: (n, x) => `<b>Another PC was paired with the map as you at ${esc(new Date(x.at * 1000).toLocaleString())}.</b> It gets nothing until you OK it here.
    ${x.fp ? `Its lock reads <span class="mono">${esc(x.fp)}</span>: the new PC's own settings page shows its lock under <b>Show my board on the LSC4 map</b>. OK it only if
    they're the same and you just paired that PC yourself.` : 'It sent no lock to compare. OK it only if you just paired another PC of yours yourself.'} If you didn't, press No, and press <b>Sign out</b> on the map's board: someone has a copy of your sign-in there.`,
  cli: (n, x) => `<b>The LSC4 map asks to switch ${esc(n.slice(4))} to ${esc(CONNECT[x.connect] || x.connect)}: an AI app that runs on this PC.</b>
    OK it only if you chose that on the map yourself.`,
  drop: (n, x) => `<b>The LSC4 map asks to remove ${esc(x.agent)}'s key ${esc(x.key)}.</b> It is gone for good from this PC once removed.
    OK it only if you pressed that on the map yourself.`,
  port: (n, x) => `<b>The LSC4 map asks to move this settings page to port <span class="mono">${esc(x.value)}</span>.</b> start.cmd opens it there, with its pass.
    OK it only if you set that port on the map yourself.`,
  addkey: (n, x) => `<b>The LSC4 map sent a new API key for ${esc(x.agent)}, to be used with the model <span class="mono">${esc(x.model || '(none)')}</span>
    at <span class="mono">${esc(x.to)}</span>.</b> It stays locked until you OK it. A copy of your sign-in could add a key of its own, so that ${esc(x.agent)}'s work
    goes on its account: OK it only if you typed that key on the map yourself.`,
  model: (n, x) => `<b>The LSC4 map asks to switch ${esc(n.slice(6))}, which has keys, from the model <span class="mono">${esc(x.was || '(none)')}</span>
    to <span class="mono">${esc(x.api_model || '(none)')}</span>.</b> Its keys are spent on that model. OK it only if you chose it on the map yourself.`,
  url: (n, x) => `<b>The LSC4 map asks to send ${esc(n)}'s work to <span class="mono">${esc(x.base_url)}</span>.</b> Everything ${esc(n)} is asked goes there.
    OK it only if you typed that address on the map yourself.`,
};
const askKind = n => /^(cpp|rust)_repo$/.test(n) ? 'repo' : n === 'portal_port' ? 'port' : n.startsWith('addkey_') ? 'addkey' : n.startsWith('model_') ? 'model' : n.startsWith('path_') ? 'path' : n.startsWith('add_') ? 'add' : n.startsWith('pair_') ? 'pair' : n.startsWith('lm_') ? 'lm' : n.startsWith('cli_') ? 'cli' : n.startsWith('drop_') ? 'drop' : 'url';
function drawWait(w) {
  const k = JSON.stringify(w || {});
  if (k === waitWas) return;
  waitWas = k;
  $('#mapwait').hidden = !Object.keys(w || {}).length;
  $('#mapwait').innerHTML = Object.entries(w || {}).map(([n, x]) => `<div class="warn mapwait">${ASKS[askKind(n)](n, x)}
    <span class="btns"><button class="primary" data-wait="${esc(n)}" data-seen="${esc(JSON.stringify(x))}" data-ok="1">OK, use it</button><button data-wait="${esc(n)}">No</button></span></div>`).join('');
}
let toolsWas = '';
// the team changed a repo's tools/ since you OK'd it: the fleet runs those tools on this PC, so it claims and compiles
// nothing until you OK them here (the map can't)
function drawTools(t) {
  const k = JSON.stringify(t || {});
  if (k === toolsWas) return;
  toolsWas = k;
  const held = Object.entries(t || {});
  $('#toolswait').hidden = !held.length;
  $('#toolswait').innerHTML = held.length ? `<div class="warn mapwait"><b>The fleet has stopped claiming and compiling.</b> ${held.map(([w, x]) =>
    `The ${w === 'cpp' ? 'C++' : 'Rust'} repo's ${x.flags_only ? 'matches.csv' : 'tools/ folder or HOW-TO-MATCH.md'} ${x.since ? `changed since you OK'd ${x.flags_only ? 'it' : 'them'}` : 'is not OK\'d on this PC yet'}${x.commits.length ? ':' : '.'}
    ${x.commits.length ? `<ul>${x.commits.map(c => `<li><a href="https://github.com/${esc(x.repo || '')}/commit/${esc(c[0])}" target="_blank" rel="noopener"><span class="mono">${esc(c[0])}</span></a>
      ${esc(c[1])} ${esc(c[2])}</li>`).join('')}${x.commits.length >= 5 ? '<li>and maybe more</li>' : ''}</ul>` : ''}
    ${x.odd.length ? `<p>${x.flags_only ? 'It' : 'Its matches.csv also'} has ${x.odd.length} row${x.odd.length > 1 ? 's' : ''} whose compiler flags aren't /O1, /O2 or /O2 /GR.
      match.py puts a row's flags on cl's command line on this PC. Every one, exactly as the file has it (the OK is for these):</p>
      <ul class="oddrows">${x.odd.map(([a, f]) => `<li class="mono">${esc(a)} ${esc(JSON.stringify(f))}</li>`).join('')}</ul>` : ''}
    ${x.never.length ? `<p><b>Its matches.csv has ${x.never.length} row${x.never.length > 1 ? 's' : ''} no OK can pass</b> (the team has to fix ${x.never.length > 1 ? 'them' : 'it'}):</p>
      <ul class="oddrows">${x.never.map(([a, f, why]) => `<li><span class="mono">${esc(a)} ${esc(JSON.stringify(f))}</span>: ${esc(why)}</li>`).join('')}</ul>` : ''}`).join(' ')}
    The fleet runs those tools on this PC and tells the AI what HOW-TO-MATCH.md says: look at the changes on GitHub, and OK them only if they're the team's own work.
    ${held.some(([, x]) => x.never.length) ? '' : `<span class="btns"><button class="primary" data-tools="${esc(JSON.stringify(Object.fromEntries(held.map(([w, x]) => [w, x.tree]))))}">${held.every(([, x]) => x.flags_only) ? 'OK, use these flags' : 'OK, run the new tools'}</button></span>`}</div>` : '';
}
let aclWas = '', aclShown = [], aclKeys = {};
function drawAcl(a) {   // this app's folder, code or keys that other accounts on this PC can change (read only: you fix it)
  const k = JSON.stringify(a || {});
  if (k === aclWas) return;
  aclWas = k;
  aclShown = a?.open || [];   // what an OK is for: the server refuses it if the list changed since
  aclKeys = a?.keys || {};   // what each box said, as shown: Hide and Show go with it (kept on this PC, until it changes)
  const hid = new Set(a?.hidden || []), fold = (box, text) => `<p class="muted small fold">${text} <a href="#" data-show="${box}">Show</a></p>`;
  const o = a?.open || [], who = [...new Set(o.flatMap(x => x[1]).filter(w => !w.startsWith('(')).map(w => w.replace(/ \((owner|may make it: .*)\)$/, '')))];
  const changed = o.some(x => x[1].some(w => w.startsWith('(')));   // a program or compiler file whose hash changed
  const pol = Object.entries(a?.policy || {});   // Codex's or OpenCode's settings folder (an admin's step) or files there (your OK),
  $('#aclwarn').hidden = !o.length && !pol.length;   // each only while an enabled agent uses it
  $('#aclwarn').innerHTML = pol.map(([n, w]) => {
    const name = { codex: 'Codex', opencode: 'OpenCode', agy: 'The Antigravity CLI' }[n], [why, ...fix] = w.split('\n');
    return hid.has(n) ? fold(n, `${name} stays off on this PC until an admin runs lock-ai-settings.cmd.`) : `<div class="warn mapwait">
    <b>${name} won't run on this PC yet:</b> ${/haven't OK'd/.test(why) ? 'its machine-wide settings folder holds files you haven\'t OK\'d.' : 'other accounts on this PC could change the settings it obeys.'}
    <details class="fix"><summary>Show the fix</summary><p>${esc(why)}</p><p>${esc(fix.join(' '))}
      <a href="/lock-ai-settings.cmd" target="_blank" rel="noopener">Read what lock-ai-settings.cmd does</a></p></details>
    <span class="btns"><button data-hide="${n}">Hide</button></span></div>`; }).join('') + (!o.length ? '' : hid.has('acl')
    ? fold('acl', who.length ? 'You OK\'d running while other accounts can change this app.' : 'You OK\'d the changed programs.')
    : `<div class="warn mapwait"><b>${who.length ? 'Other accounts on this PC can change this app' : 'A program the fleet runs changed'}${a.ok ? '' : who.length ? ': the fleet won\'t start or run checks until that\'s fixed or you OK it' : ': the fleet won\'t run it, or compile, until you OK it'}.</b>
    Anyone who signs in to this PC could then change what the fleet runs, read your keys, or change what it goes by (settings, state/,
    the Python it runs on, the XDK's compiler and headers, the game image, the programs it starts from PATH). A folder above one counts too:
    whoever may rename it can put a folder of their own, with their own files, in its place. Every one, and who may change it${a.ok ? '' : ' (the OK is for these)'}:
    <ul class="oddrows">${o.map(([p, w]) => `<li><span class="mono">${esc(p)}</span>: ${esc(w.join(', '))}</li>`).join('')}</ul>
    ${who.length ? `<b>Fix:</b> press <b>Fix it for me</b>. It shows what it will change and asks first, then takes write access to these away from
    ${esc(who.join(' and '))} and makes you the owner where another account is. The permissions as they were are saved first, so they can be put back.
    <details class="fix"><summary>Or by hand</summary><p>Move this app's folder under your own profile, for example <span class="mono">${esc(a.home + '\\lsc4-fleet')}</span>, and run start.cmd from
    there; for the rest, in each folder's Properties &gt; Security, take Modify and Write away from those accounts, and make yourself the owner where an owner is listed.</p></details>` : ''}
    ${changed ? 'A program or compiler file marked changed: if you updated it yourself, OK it, and the fleet runs it as it is now.' : ''} This page checks again by itself.
    ${a.ok ? '<span class="muted">You OK\'d starting anyway.</span> <span class="btns"><button data-hide="acl">Hide</button></span>' : `<span class="btns">${who.length ? '<button data-aclfix class="primary">Fix it for me</button>' : ''}<button data-acl>OK, start anyway (asks once)</button></span>`}</div>`);
}
$('#aclwarn').onclick = async e => {
  const h = e.target.closest('[data-hide], [data-show]');
  if (h) {   // hide a box, or show it again: kept on this PC for what it says now (a box that changed shows again by itself)
    e.preventDefault();
    const box = h.dataset.hide || h.dataset.show;
    return draw(await api('/api/hide', { box, key: aclKeys[box], hide: !!h.dataset.hide }).catch(() => V));
  }
  if (e.target.closest('button[data-aclfix]')) {   // the plan first, in words; the fix only on your OK to it
    try {
      const plan = (await api('/api/acl-fix', { seen: aclShown })).fix;
      if (!plan.length) throw Error('Nothing here that Fix it for me can change: what is left needs OK, start anyway.');
      if (!confirm('Fix it for me will change these (the permissions as they are now are saved first):\n\n' + plan.join('\n'))) return;
      const o = await api('/api/acl-fix', { seen: aclShown, apply: true });
      $('#aclfix-log').textContent = o.fix.join('\n');
      draw(o);
    } catch (err) {
      const o = await api('/api/settings').catch(() => null);
      if (o) drawAcl(o.acl);
      $('#err').hidden = false;
      $('#err').textContent = err.message;
    }
    return;
  }
  if (!e.target.closest('button[data-acl]')) return;
  try {
    draw(await api('/api/acl-ok', { seen: aclShown }));
  } catch (err) {   // refused: the list changed since it was shown. The list as it is now, with why, to look at again
    const o = await api('/api/settings').catch(() => null);
    if (o) drawAcl(o.acl);
    $('#err').hidden = false;
    $('#err').textContent = err.message;
  }
};
$('#toolswait').onclick = async e => {
  const b = e.target.closest('button[data-tools]');
  if (b) draw(await api('/api/tools-ok', { trees: JSON.parse(b.dataset.tools) }).catch(() => V));
};
$('#mapwait').onclick = async e => {
  const b = e.target.closest('button[data-wait]');
  // the ask as this page showed it goes with the OK: if the map changed it since, the OK is refused
  if (b) draw(await api('/api/map-wait', { agent: b.dataset.wait, ok: !!b.dataset.ok, seen: b.dataset.seen ? JSON.parse(b.dataset.seen) : null }).catch(() => V));
};

let signWas = '';
function drawSign(m) {   // this PC's sign-in to the map: its own token, from a one-time code; gh's token never leaves here
  const k = JSON.stringify(m || {});
  if (!m || k === signWas || document.activeElement?.id === 'paircode') return;
  signWas = k;
  $('#mapsign').innerHTML = (m.paired && m.waiting
    ? `<span class="bad">This PC is paired with the map${m.login ? ' as ' + esc(m.login) : ''}, but you have another PC paired there: this one sends and gets
       nothing until you press OK for it on that PC's own settings page (within a day). That page shows this PC's lock, below: check they're the same.
       Can't get to that PC? Press <b>Sign out all my PCs</b> on the map's board, then pair this one again: with no other PC paired, it counts at once.</span> <button data-sign="out">Sign this PC out</button>`
    : m.paired
    ? `<span class="muted">This PC is paired with the map${m.login ? ' as ' + esc(m.login) : ''}: it has its own token there, and gh's token stays here.</span>
       <button data-sign="out" title="Its token stops working on the map, and it sends nothing until you pair it again">Sign this PC out</button>`
    : `<span class="${m.out ? 'bad' : 'muted'}">${m.out ? `This PC is signed out of the map (${esc(m.out)}).` : 'This PC is not paired with the map yet.'}
       On the map's Fleet board press <b>Pair a PC</b>, then type its code here.</span>
       <span class="keyrow"><input id="paircode" placeholder="K7QF-3XPM" maxlength="12" spellcheck="false" autocomplete="off" aria-label="Pairing code from the map"><button data-sign="pair">Pair</button></span>`) +
    `<div class="muted">This PC's lock for keys typed on the map:</div><div class="lockfp mono" aria-label="This PC's lock">${esc(m.fp)}</div>
     <div class="muted">The first time a browser sees it, the map's board asks for all 20 characters: type them from here only, group by group.</div>`;
}
$('#mapsign').onclick = async e => {
  const b = e.target.closest('button[data-sign]');
  if (!b) return;
  b.disabled = true;
  signWas = '';
  drawLive(await api('/api/map-pc', b.dataset.sign === 'pair' ? { action: 'pair', code: $('#paircode').value } : { action: 'out' }).catch(() => V));
};

function drawLive(o) {
  drawWait(o.wait);
  drawTools(o.tools);
  drawAcl(o.acl);
  drawSign(o.map);
  V.running = o.running;
  V.jobs = o.jobs;
  const on = o.running.length > 0;
  $('#pulse').className = 'dot ' + (on ? 'on' : '');
  $('#fleet-state').className = 'fleet-state ' + (on ? 'on' : 'off');
  $('#fleet-state').textContent = on ? 'Running' : 'Stopped';
  $('#b-up').classList.toggle('primary', !on);   // the button that matters now stands out
  $('#fleet-agents').innerHTML = V.settings.agents.map(a => `<span class="fa">${esc(a.name)} ${agentPill(a, o.running)}</span>`).join('')
    || '<span class="muted small">No agents yet: add one below.</span>';
  $('#fleet-age').textContent = 'checked ' + new Date().toLocaleTimeString();
  for (const el of document.querySelectorAll('.agent-form')) {   // pills and Restart follow the fleet without redrawing the forms
    const a = V.settings.agents[+el.dataset.i], run = o.running.includes(a.name);
    el.querySelector('.pill').outerHTML = agentPill(a, o.running);
    el.querySelector('[data-act="restart"]').hidden = !run;
  }
  // the setup card shows whichever of Check setup / Set up repos ran last
  const k = o.jobs.setup && (!o.jobs.check || o.jobs.setup.started > o.jobs.check.started) ? 'setup' : 'check', j = o.jobs[k];
  if (j) {
    const now = j.log.findLast(l => l.startsWith('… '));   // "… <item>": the check started on it (the rest are done)
    $('#check').innerHTML = j.log.filter(l => !l.startsWith('… ')).map(lines).join('') +
      (j.running ? `<div class="ck log"><span class="doing">${now ? `checking ${esc(now.slice(2))}…` : 'working…'}</span></div>` : '');
    const bad = j.log.filter(l => /^NO |^error/.test(l)).length, good = j.log.filter(l => /^ok /.test(l)).length;
    $('#check-sum').className = 'tag ' + (j.running ? 'OPEN' : bad ? 'CLOSED' : 'MERGED');
    $('#check-sum').textContent = j.running ? 'checking' : bad ? `${bad} to fix` : k === 'check' ? `all ${good} pass` : 'repos ready';
  }
  const fj = o.jobs.find;   // Find files: its lines, and the boxes it filled in once it's done
  if (fj) $('#find-log').innerHTML = fj.log.map(l => `<div class="${/^error|^no /.test(l) ? 'bad' : /^XDK:|^game image:/.test(l) ? 'ok' : ''}">${esc(l)}</div>`).join('') +
    (fj.running ? '<div class="doing">working…</div>' : '');
  if (fj && finding && !fj.running && !dirty) draw(o);
  finding = !!fj?.running;
  for (const el of document.querySelectorAll('[data-log]')) {
    const a = el.dataset.log, last = ['test', 'dryrun'].map(k => k + ':' + a).filter(k => o.jobs[k]).sort((x, y) => o.jobs[y].started - o.jobs[x].started)[0];
    const lj = last && o.jobs[last];
    if (lj) el.innerHTML = (lj.running ? '<div class="doing">working…</div>' : '') + lj.log.map(l =>
      `<div class="${/^answered|^DRY RUN/.test(l) ? 'ok' : /^REFUSED|^error/.test(l) ? 'bad' : ''}">${esc(l)}</div>`).join('');
  }
}

function setDirty(d) {
  dirty = d;
  $('#saved').textContent = d ? 'Unsaved changes' : 'All changes saved';
  $('#saved').className = 'small ' + (d ? 'mid' : 'muted');
}

async function save() {
  const o = await api('/api/settings', readForm());
  draw(o);
  setDirty(false);
  return o;
}

async function job(kind, agent) {
  if (dirty) await save();
  drawLive(await api('/api/job', { kind, agent }));
  poll();
}

let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    for (;;) {
      await new Promise(r => setTimeout(r, 1500));
      const o = await api('/api/settings');
      drawLive(o);
      if (!Object.values(o.jobs).some(j => j.running)) break;
    }
  } finally { polling = false; }
}

$('#b-save').onclick = () => save().catch(() => {});
$('#b-check').onclick = () => job('check').catch(() => {});
$('#b-setup').onclick = () => job('setup').catch(() => {});
$('#b-find').onclick = () => job('find').catch(() => {});
document.querySelector('main').addEventListener('input', e => { if (!e.target.classList.contains('newkey')) setDirty(true); });
$('#agents').onclick = async e => {
  const t = e.target.closest('button');
  if (!t) return;
  if (t.dataset.preset) {   // a provider tile: a new agent with that provider's defaults
    const k = t.dataset.preset, p = V.presets[k], s = readForm(), taken = new Set(s.agents.map(a => a.name));
    let name = k.replace(/[^a-z0-9]/g, '');
    for (let n = 2; taken.has(name); n++) name = k.replace(/[^a-z0-9]/g, '') + n;
    s.agents.push({ name, preset: k, connect: p.connect, base_url: p.base_url || '', api_model: p.api_model || '', litellm_model: p.litellm_model,
      litellm_params: p.litellm_params, jobs: p.connect.endsWith('-cli') ? 1 : 3, batch: p.connect.endsWith('-cli') ? 20 : 60, enabled: true, keys: [], ...(p.defaults || {}) });
    V.settings = s;
    draw(V);
    setDirty(true);
    document.querySelectorAll('.agent-form')[s.agents.length - 1].querySelector('[data-k="name"]').focus();
    return;
  }
  const el = t.closest('.agent-form');
  if (!el) return;
  const a = V.settings.agents[+el.dataset.i], act = t.dataset.act, drop = t.dataset.drop;
  const name = () => el.querySelector('[data-k="name"]').value.trim().toLowerCase();
  try {
    if (drop) { await save(); draw(await api('/api/key', { agent: a.name, drop })); }
    else if (act === 'key') {
      const v = el.querySelector('.newkey').value;
      if (!v.trim()) return;
      const n = name();
      await save();
      draw(await api('/api/key', { agent: n, value: v }));
    } else if (act === 'remove') {
      if (!confirm(`Remove ${a.name}? Its keys stay in keys.json until you remove them.`)) return;
      V.settings = readForm(); V.settings.agents.splice(+el.dataset.i, 1); draw(V); await save();
    } else if (act === 'test' || act === 'dryrun') await job(act, name());
    else if (act === 'restart') { await save(); $('#fleet-out').textContent = (await api('/api/fleet', { action: 'restart', agent: a.name })).output; }
  } catch (err) { /* shown in #err */ }
};
// a change of connection shows that connection's fields
$('#agents').onchange = e => {
  const k = e.target.dataset.k, i = e.target.closest('.agent-form')?.dataset.i;
  if (!['connect', 'adaptive', 'helps', 'close', 'rolling', 'pr_rows'].includes(k)) return;
  V.settings = readForm();
  if (k === 'helps' && e.target.value && V.settings.agents[+i].close === undefined) V.settings.agents[+i].close = 5;   // a new helper: close misses
  draw(V);
};
const fleet = action => async () => {
  try {
    if (dirty) await save();
    $('#fleet-out').textContent = 'working…';
    const o = await api('/api/fleet', { action });
    $('#fleet-out').textContent = o.output;
    drawLive(o);
  } catch (err) { $('#fleet-out').textContent = ''; }
};
$('#b-up').onclick = fleet('up');
$('#b-stop').onclick = fleet('stop');

// the loader covers the page until the settings are drawn, so it all appears at once; a failed load lifts it too, to
// show the error
api('/api/settings').then(o => {
  draw(o);
  if (!o.jobs.check && !o.jobs.setup) job('check').catch(() => {});   // the checklist fills itself the first time
  else if (Object.values(o.jobs).some(j => j.running)) poll();
}).finally(() => $('#loader').classList.add('done'));
// a setup agent (or another tab) changed the settings: show them, unless this page holds unsaved edits of its own
setInterval(() => api('/api/settings').then(o => !dirty && JSON.stringify(o.settings) !== JSON.stringify(V.settings) ? draw(o) : drawLive(o))
  .catch(() => {}), 10000);
