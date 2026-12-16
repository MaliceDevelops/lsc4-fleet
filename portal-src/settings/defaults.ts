import type { AgentSettings, Connect, Preset } from '../shared/api-types.js';

/** The same initial values drive new cards and their default hints. */
export function initialFields(connect: Connect, preset?: Preset) {
  const cli = connect.endsWith('-cli');
  return { jobs: cli ? 1 : 3, batch: cli ? 20 : 60, enabled: true, share_near: true, ...preset?.defaults };
}

export function baseName(presetKey: string, model: string): string {
  const family = presetKey === 'claude-cli' ? model.match(/^claude-([a-z]+)/)?.[1]
    : presetKey === 'codex-cli' ? model.match(/^gpt-[\d.]+-([a-z]+)/)?.[1] : undefined;
  return family || presetKey.replace(/[^a-z0-9]/g, '');
}

/** Resolve Auto as config.harness_profile does, including models behind a LiteLLM route. */
export function automaticProfile(agent: AgentSettings): string {
  const id = (agent.connect === 'litellm' && agent.litellm_model) || agent.api_model || '';
  return /(?:^|[^a-z0-9])(?:astra|fable)(?![a-z0-9])/i.test(id) ? 'Frontier' : 'Standard';
}

export function fieldDefaults(agent: AgentSettings, preset?: Preset): Partial<AgentSettings> {
  const initial = initialFields(agent.connect, preset);
  return {
    name: baseName(agent.connect.endsWith('-cli') ? agent.connect : agent.preset ?? agent.connect, agent.api_model ?? ''),
    connect: preset?.connect ?? agent.connect, api_model: preset?.api_model ?? '', base_url: preset?.base_url ?? '',
    litellm_model: preset?.litellm_model ?? '', model: agent.api_model || agent.connect,
    helps: '', harness_profile: 'auto', effort: '', adaptive: false, rolling: false,
    ramp: 5, loop: '', runs: 0, early_stop: 0, near_pct: 80,
    stream: false, usd_per_hour: 0, max_tokens: 24000, close: 5, close_pct: 95, group: 5, turns: 10,
    keep: 20, keep_week: 10, pr_rows: agent.rolling ? 20 : 0,
    ...initial,
  };
}

export function defaultLabel(agent: AgentSettings, key: keyof AgentSettings, value: unknown, option?: string): string {
  if (key === 'harness_profile' && value === 'auto') return `Auto (${automaticProfile(agent)})`;
  if (key === 'effort' && !value) return 'Provider choice';
  if (key === 'api_model' && !value) return agent.connect.endsWith('-cli') ? 'CLI default' : 'Enter a model ID';
  if (option) return option;
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (key === 'runs' && !value) return 'By function size';
  if (key === 'early_stop' && !value) return 'Off';
  if (key === 'pr_rows' && !value) return 'One PR per batch';
  if (key === 'usd_per_hour') return value ? `$${value}` : 'No limit';
  if (key === 'max_tokens') return value ? Number(value).toLocaleString('en-US') : 'Provider choice';
  if (['near_pct', 'close_pct', 'keep', 'keep_week'].includes(key)) return `${value}%`;
  return String(value || 'None');
}

/** Blank numeric inputs use the runtime fallback. A provider preset can override that fallback. */
export function matchesDefault(key: string, value: string | boolean, expected: string): boolean {
  if (typeof value === 'boolean') return String(value) === expected;
  if (!value) {
    if (key === 'close') return false;  // clearing the threshold retries every miss
    if (key === 'max_tokens') return expected === '24000';
    if (key === 'usd_per_hour') return expected === '0';
    if (key === 'loop' || key === 'litellm_model') return !expected;
    return true;
  }
  return value === expected || (expected !== '' && Number(value) === Number(expected));
}
