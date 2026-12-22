import type { AgentNow, Routing, WorkersView } from '../shared/api-types.js';
import { byId, query, queryAll } from '../shared/dom.js';
import { callPortal, demo, messageOf } from '../shared/portal-api.js';
import { readRouting, routeLabel, routingHtml, setUpEditors } from '../shared/routing.js';
import { escapeHtml as esc } from '../shared/text.js';
import { page } from './state.js';
import { renderProgress } from './batch-progress.js';

const panel = byId('routingPanel', HTMLElement);
let selected = '';
let signature = '';

function select(name: string): void {
  selected = name;
  for (const button of queryAll('[data-owner]', HTMLButtonElement, panel)) {
    button.setAttribute('aria-pressed', String(button.dataset.owner === name));
  }
  for (const form of queryAll('form', HTMLFormElement, panel)) form.hidden = form.dataset.agent !== name;
}

function models(view: WorkersView) {
  return Object.fromEntries(view.agents.map(a => [a.name, a.model]));
}

function agentForm(agent: AgentNow, view: WorkersView): string {
  const peers = view.agents.filter(a => a.connect === 'claude-cli' && a.name !== agent.name &&
    (a.account ?? '') === (agent.account ?? ''));
  const link = `settings.html${demo ? '?demo' : ''}#edit/${encodeURIComponent(agent.name)}`;
  const shared = agent.connect === 'claude-cli' && peers.length
    ? `<p class="sharedLogin">Shares the Claude CLI sign-in and subscription limits with ${esc(peers.map(a => a.name).join(', '))}.</p>` : '';
  return `<form data-agent="${esc(agent.name)}" hidden>` +
    `<div class="agentSettings">${shared}<a class="link" href="${link}">Edit model and settings &#8599;</a></div>` +
    routingHtml(agent.name, view.bands, agent.rules, view.targets, true, models(view), agent.suggested) +
    '<div class="routeSave"><span role="status">Applies to new claims. Existing work keeps its route.</span>' +
    '<button type="button" data-reset>Reset</button><button type="submit" disabled>Save routing</button></div></form>';
}

function bind(form: HTMLFormElement, agent: AgentNow): void {
  const status = query('[role="status"]', HTMLElement, form);
  const button = query('button[type="submit"]', HTMLButtonElement, form);
  const editor = query('fieldset', HTMLFieldSetElement, form);
  let previous = agent.rules;
  form.oninput = () => {
    button.disabled = false;
    status.textContent = 'Unsaved changes for ' + agent.name;
  };
  query('[data-reset]', HTMLButtonElement, form).onclick = () => {
    const view = page.workers;
    if (!view) return;
    const current = view.agents.find(a => a.name === agent.name);
    if (!current) return;
    const wrapper = document.createElement('div');
    wrapper.innerHTML = agentForm(current, view);
    const replacement = query('form', HTMLFormElement, wrapper);
    form.replaceWith(replacement);
    setUpEditors(replacement);
    bind(replacement, current);
    select(current.name);
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (button.disabled || page.frozen || !page.connected) return;
    const rules = readRouting(editor);
    const reset = query('[data-reset]', HTMLButtonElement, form);
    reset.disabled = button.disabled = editor.disabled = true;
    status.textContent = 'Saving…';
    try {
      previous = await callPortal<Routing>('/api/agents/routing', { agent: agent.name, previous, ...rules });
      const current = page.workers?.agents.find(a => a.name === agent.name);
      if (current) current.rules = previous;
      editor.querySelector('.legacy')?.remove();
      delete editor.dataset.edited;
      status.textContent = demo ? 'Updated in this demo only.' : 'Saved for new claims.';
      if (page.workers) {
        signature = key(page.workers);
        renderProgress();
      }
    } catch (error) {
      status.textContent = messageOf(error);
      button.disabled = false;
    } finally {
      reset.disabled = editor.disabled = false;
    }
  };
}

function key(view: WorkersView): string {
  return JSON.stringify([view.targets, view.agents.map(a => [a.name, a.mode, a.model, a.connect, a.rules])]);
}

export function renderRouting(view: WorkersView): void {
  const next = key(view);
  panel.inert = page.frozen || !page.connected;
  if (signature === next || panel.querySelector('[data-edited]')) return;
  signature = next;
  if (!view.agents.length) {
    panel.textContent = 'Enable a claiming agent in Settings to choose which functions to claim.';
    return;
  }
  panel.innerHTML = '<div class="routeAgents" role="group" aria-label="Choose an agent">' +
    view.agents.map(a => `<button data-owner="${esc(a.name)}">${esc(routeLabel(a.name, models(view)))} <small>${a.mode}</small></button>`).join('') +
    '</div>' + view.agents.map(a => agentForm(a, view)).join('');
  setUpEditors(panel);
  queryAll('form', HTMLFormElement, panel).forEach((form, i) => bind(form, view.agents[i]!));
  select(view.agents.find(a => a.name === selected)?.name ?? view.agents[0]!.name);
}

export function setUpRouting(): void {
  document.addEventListener('click', event => {
    const button = event.target instanceof Element ? event.target.closest('button') : null;
    if (button?.dataset.owner) select(button.dataset.owner);
    if (button?.dataset.routeAgent) {
      const controls = byId('controls', HTMLElement);
      if (controls.hidden) byId('configure', HTMLButtonElement).click();
      select(button.dataset.routeAgent);
      controls.scrollIntoView({ block: 'nearest' });
    }
  });
}
