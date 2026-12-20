// The Update card: the channel (Stable: the latest GitHub release; Beta: main, Moonshot: moonshot), this copy's version against the newest
// on it, the changes in between, and Update now.
// The server runs the update as a job (lsc4fleet/portal/updater.py) that ends by restarting the portal from the new
// code; this page follows the job's log, then reloads once the new portal answers.

import type { SettingsView, UpdateChannel, UpdateView } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { callPortal, demo, messageOf } from '../shared/portal-api.js';
import { escapeHtml } from '../shared/text.js';

const button = byId('b-update', HTMLButtonElement);
const channel = byId('update-channel', HTMLSelectElement);
const log = byId('update-log', HTMLElement);
const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const short = (sha: string | null | undefined) => sha ? sha.slice(0, 7) : 'unknown';

function draw(view: UpdateView): void {
  const newest = view.newest;
  const fresh = newest !== undefined && view.current === newest.sha;
  channel.value = view.channel;
  const lines = [`This copy: <b class="mono">${escapeHtml(view.tag ?? short(view.current))}</b>` +
    (view.git ? ' (a git clone)' : '')];
  if (newest) {
    const titled = newest.title && newest.title !== newest.tag ? ` \u201c${newest.title}\u201d` : '';
    const name = newest.tag ? newest.tag + titled : short(newest.sha);
    lines.push(`Newest: <b class="mono">${escapeHtml(name)}</b>, ${new Date(newest.date).toLocaleString()}`);
  }
  if (view.note) lines.push(escapeHtml(view.note));
  else if (view.error) lines.push(`<span class="bad">${escapeHtml(view.error)}</span>`);
  else if (!view.current) lines.push("This copy's version wasn't recorded (unpacked from a zip): no list of changes.");
  byId('update-versions', HTMLElement).innerHTML = lines.join('<br>');
  const titles = view.commits.map(title => `<li>${escapeHtml(title)}</li>`);
  if (view.more > 0) titles.push(`<li class="muted">and ${view.more} more</li>`);
  byId('update-commits', HTMLElement).innerHTML = titles.join('');
  // a release's notes, shortened, when there is no list of commits to show
  byId('update-notes', HTMLElement).innerHTML = !fresh && !titles.length && newest?.notes
    ? escapeHtml(newest.notes).replace(/\n/g, '<br>') : '';
  const sum = byId('update-sum', HTMLElement);
  sum.className = `tag ${fresh ? 'MERGED' : newest ? 'OPEN' : ''}`;
  sum.textContent = fresh ? 'up to date' : newest ? 'update ready' : '';
  button.hidden = !newest || fresh;
  if (view.last.log && view.last.at && !log.textContent) {
    log.textContent = `Last update, ${new Date(view.last.at * 1000).toLocaleString()}:\n${view.last.log.join('\n')}`;
  }
}

async function check(): Promise<void> {
  byId('update-versions', HTMLElement).textContent = 'Asking GitHub for the newest version\u2026';
  try {
    draw(await callPortal<UpdateView>('/api/update'));
  } catch (error) {
    byId('update-versions', HTMLElement).textContent = `Couldn't check for updates: ${messageOf(error)}`;
  }
}

/** Update now: starts the job, shows its log, and reloads the page once the portal has restarted. */
async function updateNow(): Promise<void> {
  if (!confirm('Update now?\n\nThe workers stop (their running rows go back in their queue), this folder is updated, ' +
    'and the app starts again, with the workers if they were running.')) return;
  button.disabled = true;
  log.textContent = 'working…';
  try {
    await callPortal('/api/update', {});
  } catch (error) {
    log.textContent = messageOf(error);
    button.disabled = false;
    return;
  }
  for (;;) {   // the job's log, until it fails (the portal stays) or the portal goes to restart
    await sleep(1500);
    let view: SettingsView;
    try {
      view = await callPortal<SettingsView>('/api/settings');
    } catch {
      break;
    }
    const job = view.jobs.update;
    if (job) log.textContent = job.log.join('\n') || 'working…';
    if (job && !job.running) {
      button.disabled = false;
      return;
    }
  }
  log.textContent += '\nwaiting for the app to start again…';
  for (;;) {
    await sleep(2000);
    try {
      await callPortal('/api/settings');
    } catch {
      continue;
    }
    location.reload();
    return;
  }
}

/** A new channel: saved to settings.json at once (it changes only what this card shows), then checked again. */
async function changeChannel(): Promise<void> {
  const chosen: UpdateChannel = channel.value as UpdateChannel;
  try {
    await callPortal('/api/settings', { update_channel: chosen });
  } catch (error) {
    byId('update-versions', HTMLElement).textContent = `Couldn't save the channel: ${messageOf(error)}`;
    return;
  }
  log.textContent = '';
  await check();
}

export function setUpUpdate(): void {
  if (demo) {
    byId('update', HTMLElement).hidden = true;
    return;
  }
  button.addEventListener('click', () => void updateNow());
  channel.addEventListener('change', () => void changeChannel());
  void check();
}
