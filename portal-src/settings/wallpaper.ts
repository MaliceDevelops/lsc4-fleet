// The settings page's wallpaper: one of portal/walls/ (walls.json lists them). The choice made on the old Overview
// page stays in localStorage ('portal-wall'); without one, the first.

import { byId } from '../shared/dom.js';

/** The wallpapers' file names, as walls.json lists them (anything else in it counts as none). */
async function wallNames(): Promise<string[]> {
  const answer = await fetch('walls/walls.json');
  if (!answer.ok) return [];
  const names: unknown = await answer.json();
  return Array.isArray(names) ? names.filter((name): name is string => typeof name === 'string') : [];
}

/** Puts the wallpaper behind the page; resolves once the image has loaded (or failed to), never rejects. */
export async function showWallpaper(): Promise<void> {
  try {
    const names = await wallNames();
    const chosen = names[Number(localStorage.getItem('portal-wall') ?? 0) % names.length || 0];
    if (chosen === undefined) return;
    const url = `walls/${encodeURI(chosen)}`;
    byId('bg', HTMLElement).style.backgroundImage = `url("${url}")`;
    await new Promise<void>(done => {
      const image = new Image();
      image.onload = () => done();
      image.onerror = () => done();
      image.src = url;
    });
  } catch {
    // no wallpaper: the page's own background shows
  }
}
