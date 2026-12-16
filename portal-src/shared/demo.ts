// Both pages edit the same tab-local sample. The only network request allowed here reads the static fixture.
import type { AgentNow, PortalState, Routing, Settings, SettingsView, WorkersView } from './api-types.js';

import { suggestedSizes } from './routing.js';

const KEY = 'lsc4-demo-settings-v1';
type Fixture = { '/api/settings': SettingsView; '/api/workers': WorkersView; '/api/state': PortalState };

export function setUpDemo(): void {
  const banner = document.getElementById('demo')!;
  banner.hidden = false;
  for (const link of document.querySelectorAll<HTMLAnchorElement>('nav a, #manage')) link.search = '?demo';
  banner.querySelector('button')!.onclick = () => {
    sessionStorage.removeItem(KEY);
    history.replaceState(null, '', location.pathname + '?demo');
    window.scrollTo(0, 0);
    location.reload();
  };
}

function validate(settings: Settings, view: SettingsView): void {
  const names = new Set<string>();
  for (const a of settings.agents) {
    if (!/^[a-z][a-z0-9]{0,15}$/.test(a.name) || names.has(a.name)) {
      throw new Error('Give each agent a unique name of up to 16 lowercase letters and digits, starting with a letter.');
    }
    names.add(a.name);
    if (a.helps) continue;
    for (const [band, route] of Object.entries(a.routes ?? {})) {
      const targets = Object.values(route);
      if (!view.bands[band] || !a.size_bands?.includes(band) || new Set(targets).size !== targets.length ||
          targets.some(target => !settings.agents.some(b => b !== a && !b.helps && b.name === target))) {
        throw new Error(`Check ${a.name}'s routing for ${band}. Choose distinct destinations that still exist.`);
      }
    }
  }
}

function updateSamples(data: Fixture, settings: Settings): void {
  const workers = data['/api/workers'];
  const view = data['/api/settings'];
  const state = data['/api/state'];
  view.settings = settings;
  const active = settings.agents.filter(a => a.enabled !== false && !a.helps);
  const names = new Map(active.filter(a => a.demoId).map(a => [a.demoId, a.name]));
  const rename = (name: string) => names.get(name) ?? name;
  workers.targets = view.running = active.map(a => a.name);
  if (view.jobs.check) {
    view.jobs.check.log = view.jobs.check.log.map(line =>
      line.startsWith('ok Agents  ') ? `ok Agents  ${settings.agents.length} configured` : line);
  }
  workers.agents = active.map((a): AgentNow => {
    const sample = workers.agents.find(old => old.name === a.demoId);
    return { ...sample, name: a.name, connect: a.connect, model: a.api_model || a.model || null, up: true,
      suggested: suggestedSizes(view.presets?.[a.connect], a.api_model),
      mode: a.rolling ? 'Rolling' : 'Standard', slots: Number(a.jobs) || 1, loop: a.loop || 'rounds',
      prRows: Number(a.pr_rows) || (a.rolling ? 20 : null), activity: sample?.activity ?? null,
      rules: { size_bands: a.size_bands ?? Object.keys(view.bands).slice(0, 5), routes: a.routes ?? {} } };
  });
  // Saved selections apply to new claims. The example rows keep the routes they started with.
  workers.rows = workers.rows.filter(row => names.has(row.agent));
  for (const row of workers.rows) {
    row.agent = rename(row.agent);
    if (row.worker) row.worker = rename(row.worker);
    if (row.path) row.path = row.path.map(rename);
    if (row.route?.first) row.route.first = rename(row.route.first);
    if (row.route?.miss) row.route.miss = rename(row.route.miss);
  }
  state.batches = Object.fromEntries(Object.entries(state.batches ?? {}).filter(([name]) => names.has(name))
    .map(([name, batch]) => [rename(name), batch]));
}

export async function demoRequest<T>(path: string, body?: unknown): Promise<T> {
  if (path.startsWith('/api/agents/source/') && body === undefined) return { sources: [] } as T;
  if (path !== '/api/settings' && path !== '/api/agents/routing' && path !== '/api/workers' && path !== '/api/state') {
    throw new Error('This action is disabled in the demo.');
  }
  const response = await fetch('/demo.json', { cache: 'no-store', credentials: 'omit' });
  if (!response.ok) throw new Error('Could not load the sample fleet.');
  const data: Fixture = await response.json();
  const view = data['/api/settings'];
  const stored = sessionStorage.getItem(KEY);
  let settings: Settings = stored ? JSON.parse(stored) : view.settings;
  if (body !== undefined) {
    let result: Routing | undefined;
    if (path === '/api/settings') {
      settings = body as Settings;
    } else if (path === '/api/agents/routing') {
      const { agent, size_bands, routes } = body as Routing & { agent: string };
      const owner = settings.agents.find(a => a.name === agent);
      if (!owner) throw new Error('Unknown sample agent.');
      result = { size_bands, routes };
      Object.assign(owner, result);
    } else {
      throw new Error('This action is disabled in the demo.');
    }
    validate(settings, view);
    sessionStorage.setItem(KEY, JSON.stringify(settings));
    if (result) return result as T;
  }
  if (path === '/api/agents/routing') throw new Error('Select an agent to edit.');
  updateSamples(data, settings);
  return data[path] as T;
}
