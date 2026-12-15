// Typed ways to find the page's elements.
//
// Each lookup checks the element's kind as the page runs, so a renamed id or a changed tag fails at the line that
// needs it, with the id in the message, instead of as "cannot read properties of null" somewhere later.

/** An element class, such as HTMLButtonElement, as `instanceof` takes it. */
export type ElementType<T extends Element> = abstract new (...args: never[]) => T;

/** The element with this id, which the page must have, of this kind. */
export function byId<T extends HTMLElement>(id: string, type: ElementType<T>): T {
  const element = document.getElementById(id);
  if (!(element instanceof type)) {
    throw new Error(`#${id} is missing from the page, or is not a ${type.name}`);
  }
  return element;
}

/** The first element under `root` that matches the selector, which must be there, of this kind. */
export function query<T extends Element>(selector: string, type: ElementType<T>, root: ParentNode = document): T {
  const element = root.querySelector(selector);
  if (!(element instanceof type)) {
    throw new Error(`${selector} is missing from the page, or is not a ${type.name}`);
  }
  return element;
}

/** Every element under `root` that matches the selector and is of this kind. */
export function queryAll<T extends Element>(selector: string, type: ElementType<T>, root: ParentNode = document): T[] {
  return [...root.querySelectorAll(selector)].filter((element): element is T => element instanceof type);
}

/**
 * The element an event happened on, or its nearest ancestor, that matches the selector and is of this kind; null
 * when there is none. One listener on a container handles the clicks of everything drawn inside it this way.
 */
export function eventTarget<T extends Element>(event: Event, selector: string, type: ElementType<T>): T | null {
  const target = event.target;
  if (!(target instanceof Element)) return null;
  const found = target.closest(selector);
  return found instanceof type ? found : null;
}

/** The data-`name` value of the element that has the keyboard focus: kept across a redraw that replaces it. */
export function focusedData(name: string): string | undefined {
  const focused = document.activeElement;
  return focused instanceof HTMLElement ? focused.dataset[name] : undefined;
}

/** Gives the keyboard focus back to the element whose data-`name` is `value`, without scrolling; none when it's gone. */
export function refocus(name: string, value: string | undefined): void {
  if (value === undefined) return;
  const attribute = name.replace(/[A-Z]/g, letter => '-' + letter.toLowerCase());   // dataset's name -> data-* name
  const element = document.querySelector(`[data-${attribute}="${CSS.escape(value)}"]`);
  if (element instanceof HTMLElement) element.focus({ preventScroll: true });
}

/** Replaces the element's HTML only when it differs, so a redraw every few seconds keeps text selections and hovers. */
export function setHtml(element: Element, html: string): void {
  if (element.innerHTML !== html) element.innerHTML = html;
}
