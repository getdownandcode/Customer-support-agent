import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { ApiError, createApi } from '../api.js';
import { createNotificationsUi } from './legacy/notifications-ui.js';
import { createDeferred, createFakeDocument } from './fake_dom.mjs';

const html = await readFile(new URL('./fixtures/customer-shell.html', import.meta.url), 'utf8');
const date = '2027-01-01T03:04:05Z';
const row = { id: 10, kind: 'ticket_reply', request_kind: 'ticket', request_id: 7,
  message: 'A new reply <script>', created_at: date, read_at: null };
const page = (items, unread = 1, next = null) => ({ items, unread_count: unread, next_cursor: next });

function setup(api, options = {}) {
  const doc = createFakeDocument(html), events = new Map(), timers = new Map();
  doc.addEventListener = (event, callback) => events.set(event, callback);
  const clock = { setInterval(fn, ms) { assert.equal(ms, 60000); timers.set(1, fn); return 1; },
    clearInterval(id) { timers.delete(id); } };
  const ui = createNotificationsUi(doc, { api, clock, onSessionExpired: () => ui.clear(), ...options });
  return { ui, timers, doc, el: (id) => doc.getElementById('notifications' + id),
    visibility(state) { doc.visibilityState = state; return events.get('visibilitychange')(); } };
}

test('loads when visible; hidden pages and signed-out sessions do not poll', async () => {
  let gets = 0;
  const s = setup({ listNotifications: async () => { gets++; return page([], 0); } });
  await s.visibility('hidden');
  await s.ui.start();
  assert.equal(gets, 0); assert.equal(s.timers.size, 0);
  await s.visibility('visible');
  assert.equal(gets, 1); assert.equal(s.timers.size, 1);
  s.timers.get(1)(); await Promise.resolve();
  assert.equal(gets, 2); assert.match(s.el('-status').textContent, /No updates/);
  await s.visibility('hidden'); assert.equal(s.timers.size, 0);
  s.ui.clear(); await s.visibility('visible');
  assert.equal(gets, 2); assert.equal(s.el('-toggle').hidden, true);
});

test('writes only on click; authoritative read state survives a fresh UI instance', async () => {
  let read = false, attempts = 0;
  const api = { listNotifications: async () => page([{ ...row, read_at: read ? date : null }], read ? 0 : 1),
    async markNotificationRead(id) {
      assert.equal(id, row.id); if (++attempts === 1) throw new Error('offline');
      read = true; return { id, read_at: date, unread_count: 0 };
    } };
  const s = setup(api); await s.ui.start(); await s.el('-toggle').click();
  assert.equal(s.el('').hidden, false);
  assert.equal(s.el('-badge').textContent, '1');
  assert.equal(s.el('-list').querySelectorAll('a')[0].getAttribute('href'), '#requests/ticket/7');
  assert.equal(s.el('-list').querySelectorAll('script').length, 0);
  await s.el('-list').querySelectorAll('button')[0].click(); assert.match(s.el('-status').textContent, /not be confirmed/);
  await s.visibility('hidden'); await s.visibility('visible');
  assert.equal(attempts, 1); assert.equal(s.el('-badge').textContent, '1');
  await s.el('-list').querySelectorAll('button')[0].click();
  assert.equal(s.el('-badge').hidden, true);
  assert.equal(s.el('-list').querySelectorAll('button').length, 0);
  s.ui.clear(); const fresh = setup(api); await fresh.ui.start();
  assert.equal(fresh.el('-list').querySelectorAll('button').length, 0); assert.equal(attempts, 2);
});

test('following an update preserves an unfinished request reply in its original tab', async () => {
  const s = setup({ listNotifications: async () => page([row]) }); await s.ui.start();
  const input = s.doc.createElement('textarea');
  input.value = 'Still writing my reply'; s.doc.getElementById('request-detail').appendChild(input);
  const link = s.el('-list').querySelectorAll('a')[0];
  await link.click(); assert.equal(link.getAttribute('target'), '_blank'); assert.equal(link.getAttribute('rel'), 'noopener');
  assert.equal(input.value, 'Still writing my reply'); assert.equal(link.getAttribute('href'), '#requests/ticket/7');
  input.value = ''; await link.click(); assert.equal(link.getAttribute('target'), null);
});

test('opening the current request explicitly navigates when the fragment is unchanged', async () => {
  const routes = [];
  let hash = '#requests/ticket/7';
  const s = setup({ listNotifications: async () => page([row]) },
    { currentHash: () => hash, onSameRoute: (target) => routes.push(target) });
  await s.ui.start();
  const link = s.el('-list').querySelectorAll('a')[0];
  await link.click();
  assert.deepEqual(routes, ['#requests/ticket/7']);
  await link.dispatchEvent({ type: 'click', metaKey: true });
  assert.equal(routes.length, 1);
  hash = '#requests';
  await link.click(); assert.equal(routes.length, 1);
  hash = '#requests/ticket/7';
  const input = s.doc.createElement('textarea');
  input.value = 'Unsent reply'; s.doc.getElementById('request-detail').appendChild(input);
  await link.click(); assert.equal(routes.length, 1); assert.equal(link.getAttribute('target'), '_blank');
  assert.equal(input.value, 'Unsent reply');
});

test('pagination keeps older items across polls; manual refresh recovers from offline reads', async () => {
  const refund = { ...row, id: 5, kind: 'refund_reviewed', request_kind: 'refund', request_id: 3 };
  let offline = true;
  const s = setup({ async listNotifications({ cursor }) {
    if (offline) throw Error('offline');
    return cursor === null ? page([row], 2, 'opaque') : page([refund], 2);
  } });
  await s.ui.start(); assert.match(s.el('-status').textContent, /Could not load/);
  offline = false; await s.el('-refresh').click(); await s.el('-more').click(); await s.visibility('visible');
  assert.equal(s.el('-list').querySelectorAll('a')[1].getAttribute('href'), '#requests/refund/3');
  assert.equal(s.el('-more').hidden, true);
});

test('paged polling reconciles visible read state and retains older items and cursor', async () => {
  const older = { ...row, id: 5, request_id: 4, read_at: date };
  const oldest = { ...older, id: 2, request_id: 3 };
  const newest = { ...row, id: 12, request_id: 8, read_at: date };
  const cursors = [];
  let readElsewhere = false;
  const s = setup({ async listNotifications({ cursor }) {
    cursors.push(cursor);
    if (cursor === 'from-first') return page([older], 1, 'from-second');
    if (cursor === 'from-second') return page([oldest], 0);
    return readElsewhere
      ? page([newest, { ...row, read_at: date }], 0, 'from-poll')
      : page([row], 1, 'from-first');
  } });
  const links = () => s.el('-list').querySelectorAll('a').map((link) => link.getAttribute('href'));
  await s.ui.start();
  await s.el('-more').click();
  assert.equal(s.el('-list').querySelectorAll('button').length, 1);

  readElsewhere = true;
  await s.visibility('visible');
  assert.equal(s.el('-badge').hidden, true);
  assert.equal(s.el('-list').querySelectorAll('button').length, 0);
  assert.doesNotMatch(s.el('-list').textContent, /Unread/);
  assert.deepEqual(links(), ['#requests/ticket/7', '#requests/ticket/4']);

  await s.el('-more').click();
  assert.deepEqual(cursors, [null, 'from-first', null, 'from-second']);
  assert.deepEqual(links(), ['#requests/ticket/7', '#requests/ticket/4', '#requests/ticket/3']);
});

for (const movesFocus of [false, true]) {
  test(movesFocus ? 'final notification page respects focus moved during loading' :
    'final notification page moves pager focus to the first new link', async () => {
    const pending = createDeferred();
    const older = { ...row, id: 5, request_id: 4 };
    const s = setup({ listNotifications: ({ cursor }) =>
      cursor ? pending.promise : Promise.resolve(page([row], 2, 'older')) });
    await s.ui.start();
    await s.el('-toggle').click();
    const more = s.el('-more');
    s.doc.activeElement = more;

    const request = more.click();
    assert.equal(more.disabled, false);
    assert.equal(more.getAttribute('aria-disabled'), 'true');
    if (movesFocus) s.doc.activeElement = s.el('-toggle');
    pending.resolve(page([older], 2));
    await request;

    assert.equal(more.hidden, true);
    assert.equal(s.el('-list').querySelectorAll('a')[1].focusCount, movesFocus ? 0 : 1);
  });
}

test('stale reads, marks and detached buttons cannot affect the next account', async () => {
  const pending = createDeferred(), writing = createDeferred();
  let reads = 0, writes = 0;
  const s = setup({ listNotifications: async () => ++reads === 2 ? pending.promise :
    (reads < 3 ? page([row]) : page([], 0)), markNotificationRead: () => { writes++; return writing.promise; } });
  await s.ui.start();
  const old = s.el('-list').querySelectorAll('button')[0];
  const late = s.visibility('visible'), mutation = old.click(); s.ui.clear(); await s.ui.start();
  pending.resolve(page([row])); writing.resolve({ id: row.id, read_at: date, unread_count: 66 });
  await Promise.all([mutation, late]); await old.dispatchEvent({ type: 'click' });
  assert.equal(writes, 1); assert.equal(s.el('-list').children.length, 0);
  assert.equal(s.el('-badge').textContent, '0');
});

test('API binds reads and writes to CSRF token, encodes cursor and rejects malformed state', async () => {
  const calls = [];
  const api = createApi(async (url, opts) => {
    calls.push({ url, opts });
    const data = url === '/api/auth/me' ? { authenticated: true, auth_configured: true,
      role: 'customer', local_demo: false, customer: { id: 1, name: 'A' },
      csrf_token: 'test-token', login_url: '/auth/login' } : opts.method === 'POST'
      ? { id: 10, read_at: date, unread_count: 0 } : url.includes('bad')
      ? page([{ ...row, request_kind: 'external' }]) : page([row]);
    return new Response(JSON.stringify(data));
  });
  await api.getMe();
  assert.deepEqual(await api.listNotifications({ cursor: 'a+/=' }), page([row]));
  await api.markNotificationRead(10);
  assert.equal(calls[1].url, '/api/notifications?limit=20&cursor=a%2B%2F%3D');
  assert.equal(calls[2].url, '/api/notifications/10/read'); assert.equal(calls[2].opts.method, 'POST');
  for (const { opts } of calls.slice(1)) { assert.equal(opts.cache, 'no-store'); assert.equal(opts.headers['X-CSRF-Token'], 'test-token'); }
  await assert.rejects(api.listNotifications({ cursor: 'bad' }), ApiError);
  await assert.rejects(api.markNotificationRead(-1), ApiError);
});
