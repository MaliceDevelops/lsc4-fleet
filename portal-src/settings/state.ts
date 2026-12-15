// What the settings page's parts share: the last /api/settings answer, whether the form holds unsaved changes, and
// the one way they call the portal (which shows the portal's error at the page's top).

import type { SettingsView } from '../shared/api-types.js';
import { byId } from '../shared/dom.js';
import { callPortal, messageOf } from '../shared/portal-api.js';

export interface SettingsPageState {
  /** The last /api/settings answer (every settings POST answers with it too); null until the first one. */
  view: SettingsView | null;
  /** The form holds changes not saved yet. */
  dirty: boolean;
}

export const page: SettingsPageState = { view: null, dirty: false };

const errorBox = byId('err', HTMLElement);

/** Shows an error at the page's top; none hides it. */
export function showError(text: string): void {
  errorBox.hidden = !text;
  errorBox.textContent = text;
}

/**
 * Calls the portal as callPortal does, and shows its error at the page's top (or takes the last one away when the
 * call works). Still throws, so the caller can stop what it was doing.
 */
export async function call<T>(path: string, body?: object): Promise<T> {
  try {
    const answer = await callPortal<T>(path, body);
    showError('');
    return answer;
  } catch (error) {
    showError(messageOf(error));
    throw error;
  }
}

/** The last settings view: the page draws nothing before the first one, so its handlers can count on it. */
export function currentView(): SettingsView {
  if (!page.view) throw new Error('the settings have not been read yet');
  return page.view;
}
