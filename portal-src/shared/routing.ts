// One editor for both pages. Keep unchecked options in the DOM until save so toggling a range is reversible.
import type { Bands, Preset, Route, Routing, SizeRow } from './api-types.js';
import { help } from './help.js';
import { query, queryAll } from './dom.js';
import { escapeHtml as esc } from './text.js';

type Models = Record<string, string | null | undefined>;

/** The route contains stable agent names. Show a Claude model alongside ambiguous names such as claudecli2. */
export function routeLabel(name: string, models: Models): string {
  const id = models[name];
  const parts = id?.match(/^claude-([a-z]+)-(\d+)-(\d+)$/);
  if (!parts) return name;
  const family = parts[1]!;
  const version = parts[2] + '.' + parts[3];
  return name === family ? name + ' ' + version : name + ' (' + family + ' ' + version + ')';
}

export function routeOrder(owner: string, route?: Route): string[] {
  return [route?.first, owner, route?.miss].filter((agent): agent is string => !!agent);
}

// Same ordered list as function_sizes.suggested, available before a new card has been saved.
export function suggestedSizes(preset: Preset | undefined, model = ''): string[] | null {
  const id = model.toLowerCase();
  return preset?.size_defaults?.find(([part]) => id.includes(part))?.[1] ?? null;
}

function sizeSummary(bands: Bands, keys: string[]): string {
  const selected = Object.entries(bands).filter(([key]) => keys.includes(key)).map(([, band]) => band);
  if (!selected.length) return 'None';
  const start = selected[0]![0];
  const end = selected[selected.length - 1]![1];
  const contiguous = selected.every(([lo], i) => i === 0 || selected[i - 1]![1] === lo - 1);
  const bytes = (n: number) => n % 1024 === 0 ? `${n / 1024} KB` : `${n} B`;
  if (contiguous && start === 1) return end === null ? 'All sizes' : 'Up to ' + bytes(end);
  if (contiguous && end === null) return 'Over ' + bytes(start - 1);
  return selected.map(([, , label]) => label).join(', ');
}

export function routingHtml(owner: string, bands: Bands, rules: Routing, agents: string[], expand = false,
                            models: Models = {}, suggested?: string[] | null): string {
  const targets = agents.filter(name => name !== owner);
  const rows = Object.entries(bands);
  const partial = rows.some(([, [lo, hi]]) =>
    (rules.max_bytes && lo <= rules.max_bytes && (hi === null || rules.max_bytes < hi)) ||
    (rules.min_bytes && lo < rules.min_bytes && (hi === null || rules.min_bytes <= hi)));
  const initial = suggested ? sizeSummary(bands, suggested) : 'Up to 256 B';
  const columns = '<span>Size</span><span>Try first' +
    help('Give another agent the first attempt. On a miss, the owner takes over. The owner keeps the claim and PR.') +
    '</span><span>After a miss' + help('Give a different agent one last attempt after the owner misses.') + '</span>';
  const choices = rows.map(([id, [, hi, label]]) =>
    `<label class="sizeChoice" data-limit="${hi}"><input type="checkbox" value="${esc(id)}" ${rules.size_bands.includes(id) ? 'checked' : ''}>` +
    `<span>${esc(label)}</span></label>`).join('');
  const routes = rows.map(([id, [, hi, label]]) => {
    const route = rules.routes[id] ?? {};
    const select = (key: keyof Route, empty: string, title: string) => {
      const saved = route[key];
      const names = saved && !targets.includes(saved) ? [saved, ...targets] : targets;
      return `<select data-step="${key}" aria-label="${esc(title + ' for ' + label)}"><option value="">${esc(empty)}</option>` +
        names.map(name => `<option value="${esc(name)}" ${saved === name ? 'selected' : ''}>${esc(routeLabel(name, models))}` +
          (targets.includes(name) ? '' : ' (unavailable)') + '</option>').join('') + '</select>';
    };
    return `<div class="routeRow" data-limit="${hi}" data-band="${esc(id)}"><b>${esc(label)}</b>` +
      select('first', routeLabel(owner, models) || 'This agent', 'Try first') + select('miss', 'None', 'After a miss') +
      '<small class="routePath"></small></div>';
  }).join('');
  return `<fieldset class="routeEditor" data-claimant="${esc(owner)}" aria-label="Work routing for ${esc(owner)}">` +
    '<div class="routeTitle"><strong>Function sizes' +
    help('Choose which sizes this agent claims. None leaves the agent available for routed work only.') +
    '</strong><span class="sizeCount"></span>' +
    (suggested ? `<button type="button" data-suggested="${esc(suggested.join(','))}" ` +
      `title="${esc(suggested.map(k => bands[k]?.[2]).join(', '))}">Model defaults</button>` : '') +
    '<button type="button" data-all="yes">All</button><button type="button" data-all="no">None</button></div>' +
    `<div class="sizeChoices">${choices}</div><small class="sizeDefault">Default · ${esc(initial)}</small>` +
    (partial ? `<p class="legacy">Your limit of ${Number(rules.min_bytes || 1)}–${Number(rules.max_bytes || 256)} B ` +
      'stays in effect until you edit these rules. Saving an edit uses whole ranges.</p>' : '') +
    `<details class="routeDetails" ${expand || Object.keys(rules.routes).length ? 'open' : ''}>` +
    '<summary>Route to other agents' + help('Routes apply to new claims. Work already in progress keeps its current route.') +
    ' <span class="routeCount"></span></summary>' +
    `<p>Default · ${esc(owner || 'This agent')} tries first, with no fallback.</p>` +
    (targets.length ? '' : '<p>Enable another claiming agent in Settings to add a destination.</p>') +
    `<div class="routeGrid"><div class="routeHead">${columns}</div><div class="routeHead duplicate">${columns}</div>` +
    routes + '</div></details></fieldset>';
}

export function readRouting(editor: HTMLElement): Routing {
  const size_bands = queryAll('input:checked', HTMLInputElement, editor).map(box => box.value);
  const routes: Record<string, Route> = {};
  for (const row of queryAll('.routeRow', HTMLElement, editor)) {
    const id = row.dataset.band!;
    if (!size_bands.includes(id)) continue;
    const first = query('[data-step="first"]', HTMLSelectElement, row).value;
    const miss = query('[data-step="miss"]', HTMLSelectElement, row).value;
    if (first || miss) routes[id] = { ...(first ? { first } : {}), ...(miss ? { miss } : {}) };
  }
  return { size_bands, routes };
}

function refresh(editor: HTMLElement): void {
  const { size_bands } = readRouting(editor);
  const count = size_bands.length;
  query('.sizeCount', HTMLElement, editor).textContent = count ? `${count} selected` : 'New claims off';
  let routed = 0;
  query('.routeDetails', HTMLElement, editor).hidden = !count;
  for (const row of queryAll('.routeRow', HTMLElement, editor)) {
    row.hidden = !size_bands.includes(row.dataset.band!);
    const first = query('[data-step="first"]', HTMLSelectElement, row);
    const miss = query('[data-step="miss"]', HTMLSelectElement, row);
    for (const option of miss.options) option.disabled = !!first.value && option.value === first.value;
    if (first.value && first.value === miss.value) miss.value = '';
    const order = routeOrder(editor.dataset.claimant || 'This agent', { first: first.value, miss: miss.value });
    if (!row.hidden && order.length > 1) routed++;
    row.classList.toggle('hasRoute', order.length > 1);
    query('.routePath', HTMLElement, row).textContent = order.length > 1 ? order.join(' \u2192 ') : '';
  }
  query('.routeCount', HTMLElement, editor).textContent = routed ? `\u00b7 ${routed} routed` : '';
}

export const MATCHED_TITLE = 'all functions matched';

// A held function is still unfinished. Use the chart's "left" count.
export function completed(size: Pick<SizeRow, 'total' | 'matched' | 'sdk'>): boolean {
  return size.total > 0 && size.total === size.matched + size.sdk;
}

let finished = new Set<string>();

function markCompleted(root: ParentNode): void {
  for (const item of queryAll('.routeEditor [data-limit]', HTMLElement, root)) {
    const done = finished.has(item.dataset.limit!);
    item.classList.toggle('completed', done);
    if (done) item.title = MATCHED_TITLE;
    else item.removeAttribute('title');
    for (const input of item.querySelectorAll<HTMLInputElement | HTMLSelectElement>('input,select')) {
      input.disabled = done;
    }
  }
}

/** Refresh disabled controls in place so a progress update never discards pending edits or saved routes. */
export function setSizeProgress(sizes: SizeRow[] | undefined): void {
  if (!sizes) return;
  finished = new Set(sizes.filter(completed).map(row => String(row.hi)));
  markCompleted(document);
}

export function setUpEditors(root: HTMLElement): void {
  markCompleted(root);
  for (const editor of queryAll('.routeEditor', HTMLFieldSetElement, root)) {
    refresh(editor);
    editor.addEventListener('input', () => {
      editor.dataset.edited = 'true';
      refresh(editor);
    });
    for (const button of queryAll('[data-all], [data-suggested]', HTMLButtonElement, editor)) {
      button.onclick = () => {
        const defaults = button.dataset.suggested?.split(',');
        if (defaults && Object.keys(readRouting(editor).routes).some(k => !defaults.includes(k)) &&
            !confirm('Applying model defaults will clear routes outside the suggested sizes when saved. Continue?')) return;
        for (const box of queryAll('input', HTMLInputElement, editor)) {
          if (box.disabled && (button.dataset.all === 'yes' || defaults?.includes(box.value))) continue;
          box.checked = defaults ? defaults.includes(box.value) : button.dataset.all === 'yes';
        }
        editor.dispatchEvent(new Event('input', { bubbles: true }));
      };
    }
  }
}
