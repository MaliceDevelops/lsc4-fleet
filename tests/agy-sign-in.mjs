// Run after building the portal. No browser, CLI, or Google account is involved.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

test('Antigravity sign-in follows a single flow and clears its code and link', async () => {
  const elements = new Map();
  const html = readFileSync(new URL('../portal/settings.html', import.meta.url), 'utf8');
  class Element extends EventTarget {
    hidden = true;
    value = '';
    removeAttribute(name) { delete this[name]; }
  }
  for (const [, id] of html.matchAll(/id="(agy-[^"]+)"/g)) elements.set(id, new Element());
  for (const kind of ['HTMLElement', 'HTMLAnchorElement', 'HTMLInputElement', 'HTMLButtonElement']) {
    globalThis[kind] = Element;
  }
  globalThis.document = { getElementById: id => elements.get(id) };
  globalThis.location = new URL('http://localhost/settings.html');
  Object.defineProperty(globalThis, 'localStorage', { value: { getItem: () => 'test-pass' }, configurable: true });
  let poll;
  globalThis.window = { setTimeout: fn => { poll = fn; return 1; }, clearTimeout: () => { poll = undefined; } };
  const states = [
    { state: 'busy' },
    { state: 'disconnected' },
    { state: 'manual', id: 'flow', url: 'https://accounts.google.com/o/oauth2/auth?test' },
    { state: 'verifying', id: 'flow' },
    { state: 'connected' },
  ];
  const calls = [];
  globalThis.fetch = async (path, request) => {
    assert.equal(path, '/api/agy-auth');
    assert.equal(request.method, 'POST');
    assert.equal(request.headers['X-Portal-Token'], 'test-pass');
    calls.push(JSON.parse(request.body));
    return Response.json(states.shift());
  };
  const { showAntigravity } = await import('../portal/js/settings/agy-sign-in.js');
  const tick = () => new Promise(resolve => setImmediate(resolve));
  const get = key => elements.get('agy-' + key);
  showAntigravity(false);
  assert.equal(calls.length, 0);
  showAntigravity(true);
  await tick();
  assert.equal(get('state').textContent, 'CLI in use');
  assert.equal(get('browser').hidden, true);
  assert.equal(get('fallback').hidden, true);
  assert.equal(get('check').hidden, false);
  get('check').dispatchEvent(new Event('click'));
  await tick();
  assert.equal(get('browser').hidden, false);
  get('fallback').dispatchEvent(new Event('click'));
  await tick();
  assert.equal(get('manual').hidden, false);
  assert.equal(get('link').href, 'https://accounts.google.com/o/oauth2/auth?test');
  get('code').value = 'one-time';
  get('code').dispatchEvent(new Event('input'));
  get('submit').dispatchEvent(new Event('click'));
  assert.equal(get('code').value, '');
  await tick();
  assert.equal(get('link').href, undefined);
  assert.equal(get('manual').hidden, true);
  poll();
  await tick();
  assert.equal(get('state').textContent, 'Connected');
  assert.equal(poll, undefined);
  assert.deepEqual(calls, [
    { action: 'inspect' }, { action: 'check' }, { action: 'manual' }, { action: 'code', id: 'flow', code: 'one-time' },
    { action: 'poll', id: 'flow' },
  ]);
});
