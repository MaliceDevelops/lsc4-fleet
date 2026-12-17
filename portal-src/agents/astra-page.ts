import { renderAstra, type AstraView } from './astra.js';
import { callPortal, PortalError } from '../shared/portal-api.js';
import { byId } from '../shared/dom.js';

const root = byId('astra', HTMLElement);
const signal = byId('signal', HTMLElement);
const message = byId('connection', HTMLElement);

async function poll(): Promise<void> {
  try {
    const view = await callPortal<AstraView>('/api/astra');
    renderAstra(root, view);
    signal.textContent = 'Live · ' + new Date(view.now * 1000).toLocaleTimeString();
    signal.className = 'live';
    message.hidden = !root.hidden;
    message.textContent = 'Waiting for the first worker report.';
  } catch (error) {
    signal.textContent = 'Disconnected';
    signal.className = '';
    message.hidden = false;
    message.textContent = error instanceof PortalError && error.status === 403
      ? 'Open this page from Fleet with python -I scripts/astra_portal.py --open to connect.'
      : 'Worker reports are delayed. Retrying in 5 seconds.';
    root.hidden = true;
  }
  setTimeout(() => void poll(), 5000);
}
void poll();
