// Login state lives separately from the agent form, settings snapshots and job log.
import { byId } from '../shared/dom.js';
import { callPortal, messageOf } from '../shared/portal-api.js';

interface Login {
  state: string;
  id?: string;
  url?: string;
}

const details: Record<string, string> = {
  idle: 'Check whether Antigravity is signed in on this PC.',
  checking: 'Checking the local CLI and opening an isolated session without sending a prompt…',
  disconnected: 'Sign in once for all Antigravity agents running under this user account. Antigravity stores your credentials.',
  browser: 'Finish signing in with Google in your browser. If no window opens, cancel and use a sign-in code.',
  starting: 'Waiting for Antigravity to provide the Google sign-in link…',
  manual: 'Follow the link, then paste the one-time code here. The portal sends it directly to the CLI.',
  verifying: 'Verifying the sign-in with a fresh Antigravity session…',
  connected: 'The CLI is signed in and the isolated ACP session opened successfully. Usage limits still apply.',
  paused: 'Sign-in verified. Check the connection to clear a sign-in pause. Quota pauses still apply.',
  unverified: 'The CLI is signed in, but the isolated ACP session could not connect. Use Test on your agent to check generation.',
  busy: 'An Antigravity request is running. Wait for it to finish before checking the connection or signing in.',
  cancelling: 'Cancelling sign-in…',
  cancelled: 'Sign-in cancelled. Check the connection or try again.',
  disabled: 'Save an enabled Antigravity agent to connect it.',
  approval: 'Check that Antigravity is installed and review pending program changes above. Then check the connection again.',
  timeout: 'The request timed out. Start a new sign-in or check the connection.',
  failed: 'Antigravity could not complete the request. Check the installation or try the other sign-in method.',
};

const panel = byId('agy-auth', HTMLElement);
const status = byId('agy-state', HTMLElement);
const detail = byId('agy-detail', HTMLElement);
const manual = byId('agy-manual', HTMLElement);
const link = byId('agy-link', HTMLAnchorElement);
const code = byId('agy-code', HTMLInputElement);
const submit = byId('agy-submit', HTMLButtonElement);
const browser = byId('agy-browser', HTMLButtonElement);
const fallback = byId('agy-fallback', HTMLButtonElement);
const check = byId('agy-check', HTMLButtonElement);
const cancel = byId('agy-cancel', HTMLButtonElement);
let flow: string | undefined;
let timer: number | undefined;
let sequence = 0;

function render(reply: Login): void {
  const busy = !!reply.id;
  const connected = reply.state === 'connected' || reply.state === 'paused';
  const ready = reply.state === 'manual' && !!reply.url;
  if (!ready || reply.id !== flow) code.value = '';
  flow = reply.id;
  detail.textContent = details[reply.state] ?? details.failed!;
  status.textContent = reply.state === 'paused' ? 'Connected · paused' : connected ? 'Connected' : busy ? 'In progress' :
    reply.state === 'busy' ? 'CLI in use' : reply.state === 'unverified' ? 'CLI signed in' : reply.state === 'disconnected' ? 'Signed out' : 'Check connection';
  status.className = connected ? 'tag MERGED' : 'tag';
  check.hidden = busy;
  browser.hidden = fallback.hidden = busy || connected || reply.state === 'busy' || reply.state === 'approval' || reply.state === 'disabled';
  cancel.hidden = !busy || reply.state === 'cancelling';
  manual.hidden = !ready;
  if (ready && reply.url) link.href = reply.url;
  else link.removeAttribute('href');
  submit.disabled = !code.value.trim();
  if (busy) timer = window.setTimeout(() => void send('poll'), 1000);
}

async function send(action: string, value?: string): Promise<void> {
  window.clearTimeout(timer);
  const seq = ++sequence;
  try {
    const reply = await callPortal<Login>('/api/agy-auth', { action, id: flow, code: value });
    if (seq === sequence) render(reply);
  } catch (error) {
    if (seq !== sequence) return;
    render({ state: 'failed' });
    detail.textContent = messageOf(error);
  }
}

function submitCode(): void {
  const value = code.value.trim();
  if (!value || submit.disabled) return;
  code.value = '';
  submit.disabled = true;
  void send('code', value);
}

code.addEventListener('input', () => { submit.disabled = !code.value.trim(); });
code.addEventListener('keydown', event => { if (event.key === 'Enter') submitCode(); });
submit.addEventListener('click', submitCode);
browser.addEventListener('click', () => void send('browser'));
fallback.addEventListener('click', () => void send('manual'));
check.addEventListener('click', () => void send('check'));
cancel.addEventListener('click', () => void send('cancel'));

export function showAntigravity(enabled: boolean): void {
  if (enabled === !panel.hidden) return;
  panel.hidden = !enabled;
  if (enabled) {
    void send('inspect');
  } else {
    ++sequence;
    window.clearTimeout(timer);
    render({ state: 'idle' });
  }
}
