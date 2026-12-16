// What changes on the settings page while it is open, without touching the form: the Fleet card (running or stopped,
// each agent's pill), each agent card's pill and Restart button, the Setup check card, and each agent's Test or
// Dry-run log. Redrawn from every settings answer, every few seconds while a job runs.

import type { Job, SettingsView } from '../shared/api-types.js';
import { byId, query, queryAll } from '../shared/dom.js';
import { escapeHtml } from '../shared/text.js';
import { agentPill } from './agent-forms.js';

/** The Fleet card: running or stopped, and each agent's pill. */
function drawFleetCard(view: SettingsView): void {
  const running = view.running.length > 0;
  const signal = byId('signal', HTMLElement);   // the header's line, as on the Agents page
  signal.className = running ? 'live' : '';
  signal.textContent = running ? 'Fleet running' : 'Fleet stopped';
  const state = byId('fleet-state', HTMLElement);
  state.className = `fleet-state ${running ? 'on' : 'off'}`;
  state.textContent = running ? 'Running' : 'Stopped';
  byId('b-up', HTMLButtonElement).classList.toggle('primary', !running);   // the button that matters now stands out
  byId('fleet-agents', HTMLElement).innerHTML =
    view.settings.agents.map(agent => `<span class="fa">${escapeHtml(agent.name)} ${agentPill(agent, view.running)}</span>`).join('') ||
    '<span class="muted small">No agents yet: add one below.</span>';
  byId('fleet-age', HTMLElement).textContent = `checked ${new Date().toLocaleTimeString()}`;
}

/** Each agent card's pill and Restart button, which follow the fleet without redrawing the form. */
function drawAgentCards(view: SettingsView): void {
  for (const form of queryAll('.agent-form', HTMLElement)) {
    const agent = view.settings.agents[Number(form.dataset.i)];
    if (!agent) continue;
    query('.pill', HTMLElement, form).outerHTML = agentPill(agent, view.running);
    query('[data-act="restart"]', HTMLButtonElement, form).hidden = !view.running.includes(agent.name);
  }
}

/** One line of a check's log. Check lines read "ok <item>  <detail>" or "NO <item>  <fix>"; the rest are plain. */
function checkLineHtml(line: string): string {
  const parts = /^(ok|NO) (.+?) {2}(.*)$/.exec(line);
  if (!parts) return `<div class="ck log ${line.startsWith('error') ? 'no' : ''}"><span>${escapeHtml(line)}</span></div>`;
  const [, verdict, item = '', detail = ''] = parts;
  const passed = verdict === 'ok';
  return `<div class="ck ${passed ? 'ok' : 'no'}"><i aria-label="${passed ? 'passed' : 'failed'}">${passed ? '✓' : '✕'}</i>` +
    `<b>${escapeHtml(item)}</b><span title="${escapeHtml(detail)}">${escapeHtml(detail)}</span></div>`;
}

/** The Setup check card: whichever of Check setup and Set up repos ran last, line by line, and its sum. */
function drawSetupCheck(jobs: Record<string, Job>): void {
  const { check, setup } = jobs;
  const kind = setup && (!check || setup.started > check.started) ? 'setup' : 'check';
  const job = kind === 'setup' ? setup : check;
  if (!job) return;
  const current = job.log.findLast(line => line.startsWith('… '));   // "… <item>": being checked now (the rest are done)
  byId('check', HTMLElement).innerHTML = job.log.filter(line => !line.startsWith('… ')).map(checkLineHtml).join('') +
    (job.running
      ? `<div class="ck log"><span class="doing">${current ? `checking ${escapeHtml(current.slice(2))}…` : 'working…'}</span></div>`
      : '');
  const failed = job.log.filter(line => /^NO |^error/.test(line)).length;
  const passed = job.log.filter(line => line.startsWith('ok ')).length;
  const sum = byId('check-sum', HTMLElement);
  sum.className = `tag ${job.running ? 'OPEN' : failed ? 'CLOSED' : 'MERGED'}`;
  sum.textContent = job.running ? 'checking'
    : failed ? `${failed} to fix`
    : kind === 'check' ? `all ${passed} pass`
    : 'repos ready';
}

/** Under each agent card: the log of its last Test or Dry-run claim. */
function drawAgentLogs(jobs: Record<string, Job>): void {
  for (const box of queryAll('[data-log]', HTMLElement)) {
    const agent = box.dataset.log ?? '';
    const last = [jobs[`test:${agent}`], jobs[`dryrun:${agent}`]]
      .filter((job): job is Job => job !== undefined)
      .sort((a, b) => b.started - a.started)[0];
    if (!last) continue;
    box.innerHTML = (last.running ? '<div class="doing">working…</div>' : '') + last.log.map(line => {
      const tone = /^answered|^DRY RUN/.test(line) ? 'ok' : /^REFUSED|^error/.test(line) ? 'bad' : '';
      return `<div class="${tone}">${escapeHtml(line)}</div>`;
    }).join('');
  }
}

/** Under the Downloads folder: Find files' lines, as it goes. */
function drawFindLog(jobs: Record<string, Job>): void {
  const job = jobs.find;
  if (!job) return;
  byId('find-log', HTMLElement).innerHTML = job.log.map(line => {
    const tone = /^error|^no /.test(line) ? 'bad' : /^XDK:|^game image:/.test(line) ? 'ok' : '';
    return `<div class="${tone}">${escapeHtml(line)}</div>`;
  }).join('') + (job.running ? '<div class="doing">working…</div>' : '');
}

/** Redraws everything that follows the fleet and the jobs, from a settings answer. */
export function drawFleetStatus(view: SettingsView): void {
  drawFleetCard(view);
  drawAgentCards(view);
  drawSetupCheck(view.jobs);
  drawAgentLogs(view.jobs);
  drawFindLog(view.jobs);
}

/** Whether a job (check, setup, test or dry-run) still runs. */
export function anyJobRunning(view: SettingsView): boolean {
  return Object.values(view.jobs).some(job => job.running);
}
