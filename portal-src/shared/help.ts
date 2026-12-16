import { escapeHtml } from './text.js';

/** A keyboard-focusable help target. Keep it separate from the field's accessible name. */
export function help(text: string): string {
  const safe = escapeHtml(text);
  return `<span class="fieldHelp" role="img" tabindex="0" aria-label="${safe}" data-help="${safe}">?</span>`;
}

/** One tooltip outside the scrolling cards. Delegation also covers newly added agents. */
export function setUpHelp(): void {
  const tip = document.createElement('div');
  tip.className = 'fieldTooltip';
  tip.setAttribute('role', 'tooltip');
  tip.hidden = true;
  document.body.append(tip);
  let active: HTMLElement | null = null;

  function hide(): void {
    active = null;
    tip.hidden = true;
  }
  function show(event: Event): void {
    const target = event.target;
    if (!(target instanceof HTMLElement) || !target.dataset.help) return;
    active = target;
    tip.textContent = target.dataset.help;
    tip.hidden = false;
    const rect = target.getBoundingClientRect();
    const left = rect.left + rect.width / 2 - tip.offsetWidth / 2;
    const above = rect.top - tip.offsetHeight - 8;
    tip.style.left = Math.max(10, Math.min(left, document.documentElement.clientWidth - tip.offsetWidth - 10)) + 'px';
    tip.style.top = (above >= 10 ? above : rect.bottom + 8) + 'px';
  }
  document.addEventListener('mouseover', show);
  document.addEventListener('focusin', show);
  for (const name of ['mouseout', 'focusout']) {
    document.addEventListener(name, event => { if (event.target === active) hide(); });
  }
  document.addEventListener('click', event => {
    if (event.target instanceof HTMLElement && event.target.dataset.help) {
      event.preventDefault();   // help inside a label or summary never toggles the setting
      show(event);
    } else hide();
  });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); });
  document.addEventListener('scroll', hide, true);
  document.defaultView?.addEventListener('resize', hide);
}
