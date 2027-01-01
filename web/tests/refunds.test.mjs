import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import { ApiError, createApi, parseRefundConfirm, parseRefundPreview } from '../api.js';
import { createRefundUi } from './legacy/refund-ui.js';
import { createDeferred, createFakeDocument, waitFor } from './fake_dom.mjs';

const token = 'x'.repeat(43);
const makePreview = (overrides = {}) => ({
  order_id: 1004, reason: 'wrong', item_ids: [10041], outcome: 'eligible',
  amount: 180, refund_status: 'approved', message: 'Server explanation: Rs 180 eligible.',
  proposal: { token, expires_at: '2027-01-01T10:00:00Z' }, ...overrides,
});
const makeConfirm = (overrides = {}) => ({ proposal_status: 'consumed', replayed: false,
  result: { ok: true, message: 'Refund of Rs 180 approved.',
    data: { order_id: 1004, refund_id: 9, amount: 180, refund_status: 'approved' } }, ...overrides });
const orders = [{ id: 1004, restaurant: '<img src=x onerror=alert(1)>',
  items: [{ id: 10041, name: '<script>literal</script>', price: 180, qty: 2 },
    { id: 10042, name: 'Pizza', price: 450, qty: 1 }] },
{ id: 1001, restaurant: 'Other restaurant', items: [] }];
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });

function setup(overrides = {}) {
  const doc = createFakeDocument('<div id="support-workspace"></div><div id="refund-dialog-root" hidden></div><button id="orders-refresh"></button>');
  const root = doc.getElementById('refund-dialog-root');
  const calls = [];
  let refreshes = 0;
  let expiries = 0;
  const api = {
    previewRefund: async (body) => { calls.push(['preview', body]); return makePreview(); },
    confirmRefund: async (value) => { calls.push(['confirm', value]); return makeConfirm(); },
    ...overrides,
  };
  const ui = createRefundUi(doc, { api, getOrders: () => orders,
    onCommitted: async () => { refreshes += 1; return true; },
    onSessionExpired: () => { expiries += 1; ui.clear(); },
  });
  const trigger = doc.createElement('button');
  const button = (text) => root.querySelectorAll('button').find((node) => node.textContent === text);
  const input = (id) => root.querySelectorAll('input').find((node) => node.getAttribute('id') === id);
  const select = () => root.querySelectorAll('select')[0];
  const pick = async (id = 'refund-item-10041') => {
    const checkbox = input(id); checkbox.checked = true;
    await checkbox.dispatchEvent({ type: 'change' });
  };
  const check = async () => { await button('Check eligibility').click(); };
  ui.open(1004, trigger);
  return { doc, root, ui, calls, api, button, input, select, pick, check, trigger,
    get refreshes() { return refreshes; }, get expiries() { return expiries; } };
}

test('preview and confirm parsing reject malformed or contradictory success payloads', () => {
  assert.equal(parseRefundPreview(makePreview()).amount, 180);
  for (const mutation of [ { amount: '180' }, { proposal: null }, { outcome: 'made_up' },
    { amount: null }, { refund_status: null }, { proposal: { token: 'bad', expires_at: 'today' } },
    { outcome: 'handoff', amount: 180 }, { outcome: 'ineligible' } ]) {
    assert.throws(() => parseRefundPreview(makePreview(mutation)), ApiError);
  }
  assert.equal(parseRefundConfirm(makeConfirm()).result.data.refund_id, 9);
  for (const mutation of [ { replayed: 'true' }, { proposal_status: 'open' },
    { result: { ok: true, message: 'Fake', data: {} } },
    { result: { ok: false, message: 'Fake', data: { order_id: 1004 } } } ]) {
    assert.throws(() => parseRefundConfirm(makeConfirm(mutation)), ApiError);
  }
});

test('API sends only selection/token, session CSRF, no-store, and marks lost/malformed confirmation ambiguous', async () => {
  const calls = [];
  const api = createApi(async (url, options) => {
    calls.push([url, options]);
    if (url === '/api/auth/me') return json({ authenticated: true, local_demo: false,
      role: 'customer', customer: { id: 1, name: 'A' }, csrf_token: 'secret-csrf',
      login_url: '/auth/login', auth_configured: true });
    return json(url.endsWith('preview') ? makePreview() : makeConfirm());
  });
  await api.getMe();
  await api.previewRefund({ order_id: 1004, reason: 'wrong', item_ids: [10041], amount: 999 });
  await api.confirmRefund(token);
  assert.deepEqual(JSON.parse(calls[1][1].body), { order_id: 1004, reason: 'wrong', item_ids: [10041] });
  assert.deepEqual(JSON.parse(calls[2][1].body), { proposal_token: token });
  for (const [, options] of calls.slice(1)) {
    assert.equal(options.headers['X-CSRF-Token'], 'secret-csrf'); assert.equal(options.cache, 'no-store');
  }
  for (const response of [async () => json({}), async () => { throw new Error('offline'); },
    async () => new Response('bad JSON')]) {
    await assert.rejects(createApi(response).confirmRefund(token), (error) => error.ambiguous === true);
  }
});

test('local demo omits CSRF', async () => {
  const calls = [];
  const api = createApi(async (url, options) => {
    calls.push([url, options]);
    if (url.endsWith('/me')) return json({ authenticated: true, local_demo: true, role: 'staff',
      customer: { id: 1, name: 'A' }, csrf_token: null, login_url: '/auth/login', auth_configured: false });
    return json(makePreview());
  });
  await api.getMe(); await api.previewRefund({ order_id: 1004, reason: 'cold', item_ids: [] });
  assert.equal(calls[1][1].headers['X-CSRF-Token'], undefined);
});

test('open, select, preview and dismiss never confirm; selection change invalidates proposal', async () => {
  const h = setup();
  assert.deepEqual(h.calls, []);
  assert.equal(h.root.querySelectorAll('section')[0].getAttribute('aria-modal'), 'true');
  assert.equal(h.doc.getElementById('support-workspace').inert, true);
  await h.pick(); await h.check();
  assert.deepEqual(h.calls, [['preview', { order_id: 1004, reason: 'wrong', item_ids: [10041] }]]);
  assert.match(h.root.textContent, /Rs 180/);
  assert.ok(h.button('Confirm refund request'));
  h.select().value = '1001'; await h.select().dispatchEvent({ type: 'change' });
  assert.equal(h.button('Confirm refund request'), undefined);
  await h.button('Close').click();
  assert.equal(h.root.hidden, true); assert.equal(h.trigger.focusCount, 1);
  assert.equal(h.doc.getElementById('support-workspace').inert, false);
  assert.equal(h.calls.length, 1);
});

for (const [amount, status, title] of [[180, 'approved', 'Eligible for approval'],
  [450, 'pending', 'Pending team review'], [50, 'approved', 'Eligible for approval']]) {
  test(`renders server Rs ${amount} preview and committed status; refreshes after confirmation`, async () => {
    const h = setup({ previewRefund: async () => makePreview({ amount, refund_status: status }),
      confirmRefund: async () => makeConfirm({ result: { ok: true,
        message: `Server committed Rs ${amount}.`,
        data: { order_id: 1004, refund_id: 9, amount, refund_status: status } } }) });
    await h.check();
    assert.match(h.root.textContent, new RegExp(`Rs ${amount}`));
    assert.ok(h.root.textContent.includes(title));
    await h.button('Confirm refund request').click();
    assert.match(h.root.textContent, /Server committed/);
    assert.equal(h.refreshes, 1); assert.equal(h.button('Confirm refund request'), undefined);
    assert.ok(h.root.textContent.includes(status === 'pending' ? 'Pending review' : 'Refund approved'));
  });
}

test('handoff and ineligible previews use server explanation without invented refund', async () => {
  const h = setup({ previewRefund: async () => makePreview({ outcome: 'handoff', amount: null,
    refund_status: null, message: 'Team needs to investigate.' }),
  confirmRefund: async () => makeConfirm({ result: { ok: false, message: 'Ticket raised.',
    data: { order_id: 1004, handoff: true, ticket_id: 5 } } }) });
  await h.check(); assert.ok(h.button('Raise ticket for team'));
  await h.button('Raise ticket for team').click(); assert.match(h.root.textContent, /Ticket #5/);
  assert.doesNotMatch(h.root.textContent, /Refund approved/);
  const refused = setup({ previewRefund: async () => makePreview({ outcome: 'ineligible',
    amount: null, refund_status: null, proposal: null, message: 'Outside 24 hours.' }) });
  await refused.check(); assert.match(refused.root.textContent, /Outside 24 hours/);
  assert.equal(refused.button('Confirm refund request'), undefined);
});

test('double-click confirms once and ambiguous retry uses exact token, even after close/reopen', async () => {
  const pending = createDeferred(); const tokens = [];
  const h = setup({ confirmRefund: async (value) => { tokens.push(value);
    return tokens.length === 1 ? pending.promise : makeConfirm({ replayed: true }); } });
  await h.check();
  const confirm = h.button('Confirm refund request');
  const first = confirm.click(); const second = confirm.click();
  await waitFor(() => tokens.length === 1);
  pending.reject(new ApiError('Lost response', { ambiguous: true }));
  await Promise.all([first, second]);
  assert.match(h.root.textContent, /could not confirm the outcome/);
  assert.equal(h.refreshes, 0); assert.ok(h.button('Check eligibility again').disabled);
  await h.button('Close').click(); h.ui.open(1001, h.trigger);
  assert.match(h.root.textContent, /Order #1004/);
  await h.button('Retry confirmation').click();
  assert.deepEqual(tokens, [token, token]); assert.equal(h.refreshes, 1);
});

for (const status of [404, 409, 410, 401, 403]) {
  test(`confirmation ${status} has recoverable UI without invented success`, async () => {
    const h = setup({ confirmRefund: async () => { throw new ApiError('Request failed', { status }); } });
    await h.check(); await h.button('Confirm refund request').click();
    assert.equal(h.refreshes, 0);
    if (status === 401) { assert.equal(h.expiries, 1); assert.equal(h.root.hidden, true); }
    else if (status === 403) assert.match(h.root.textContent, /Request failed/);
    else { assert.match(h.root.textContent, /Check eligibility again/);
      assert.equal(h.button('Confirm refund request'), undefined);
      assert.ok(!h.button('Check eligibility').disabled); }
  });
}

test('stale response after ambiguity clears retry lock; auth clear ignores in-flight confirmation', async () => {
  let attempts = 0;
  const h = setup({ confirmRefund: async () => { attempts += 1;
    throw new ApiError('failed', attempts === 1 ? { ambiguous: true } : { status: 410 }); } });
  await h.check(); await h.button('Confirm refund request').click();
  await h.button('Retry confirmation').click();
  assert.ok(!h.button('Check eligibility').disabled);
  const pending = createDeferred();
  const other = setup({ confirmRefund: () => pending.promise });
  await other.check(); const confirming = other.button('Confirm refund request').click();
  other.ui.clear(); pending.resolve(makeConfirm()); await confirming;
  assert.equal(other.root.hidden, true); assert.equal(other.refreshes, 0);
  assert.equal(other.root.textContent, '');
});

test('preview errors recover, late dismissed responses stay hidden, and XSS stays literal', async () => {
  const pending = createDeferred();
  const h = setup({ previewRefund: () => pending.promise });
  const check = h.check(); await h.button('Close').click();
  pending.resolve(makePreview()); await check;
  assert.equal(h.root.hidden, true);
  h.ui.open(1004, h.trigger);
  assert.equal(h.button('Confirm refund request'), undefined);
  assert.match(h.root.textContent, /<script>literal<\/script>/);
  assert.equal(h.root.querySelectorAll('script').length, 0);
  assert.equal(h.root.querySelectorAll('img').length, 0);
  h.api.previewRefund = async () => { throw new ApiError('Offline'); };
  await h.check(); assert.match(h.root.textContent, /Offline/);
  assert.ok(!h.button('Check eligibility').disabled);
});

test('keyboard escape closes and tab wraps within enabled dialog controls', async () => {
  const h = setup(); let prevented = 0;
  h.doc.activeElement = h.button('Check eligibility');
  await h.root.dispatchEvent({ type: 'keydown', key: 'Tab', preventDefault() { prevented += 1; } });
  assert.equal(h.button('Close').focusCount, 2);
  h.doc.activeElement = h.button('Close');
  await h.root.dispatchEvent({ type: 'keydown', key: 'Tab', shiftKey: true,
    preventDefault() { prevented += 1; } });
  assert.equal(h.button('Check eligibility').focusCount, 1); assert.equal(prevented, 2);
  await h.root.dispatchEvent({ type: 'keydown', key: 'Escape' }); assert.equal(h.root.hidden, true);
});

test('committed outcome survives order refresh failure', async () => {
  const doc = createFakeDocument('<div id="refund-dialog-root" hidden></div>');
  const root = doc.getElementById('refund-dialog-root');
  const ui = createRefundUi(doc, { api: { previewRefund: async () => makePreview(),
    confirmRefund: async () => makeConfirm() }, getOrders: () => orders,
    onCommitted: async () => { throw new Error('offline'); }, onSessionExpired() {} });
  ui.open(1004);
  const button = (text) => root.querySelectorAll('button').find((node) => node.textContent === text);
  await button('Check eligibility').click(); await button('Confirm refund request').click();
  assert.match(root.textContent, /Refund approved/); assert.match(root.textContent, /could not refresh/);
});

test('dialog uses local CSS with narrow-screen layout and focus styles', async () => {
  const css = await readFile(new URL('../styles.css', import.meta.url), 'utf8');
  assert.match(css, /\.refund-dialog :focus-visible/);
  assert.match(css, /@media \(max-width: 600px\)/);
});


test('401 confirmation clears API CSRF; no later request carries the old token', async () => {
  const calls = [];
  const api = createApi(async (url, options) => {
    calls.push([url, options]);
    if (url.endsWith('/me')) return json({ authenticated: true, local_demo: false, role: 'customer',
      customer: { id: 1, name: 'A' }, csrf_token: 'old-csrf', login_url: '/auth/login', auth_configured: true });
    if (url.endsWith('/confirm')) return json({ detail: 'Session expired.' }, 401);
    return json(makePreview());
  });
  await api.getMe();
  await assert.rejects(api.confirmRefund(token), (error) => error.status === 401);
  await api.previewRefund({ order_id: 1004, reason: 'cold', item_ids: [] });
  assert.equal(calls[1][1].headers['X-CSRF-Token'], 'old-csrf');
  assert.equal(calls[2][1].headers['X-CSRF-Token'], undefined);
});

test('changing complaint/item clears preview and sends only the latest item selection', async () => {
  const h = setup();
  await h.pick(); await h.check();
  const checkbox = h.input('refund-item-10042'); checkbox.checked = true;
  await checkbox.dispatchEvent({ type: 'change' });
  assert.equal(h.button('Confirm refund request'), undefined);
  await h.check();
  assert.deepEqual(h.calls.at(-1)[1].item_ids, [10041, 10042]);
  await h.input('refund-reason-cold').dispatchEvent({ type: 'change' });
  assert.equal(h.button('Confirm refund request'), undefined);
  await h.check();
  assert.deepEqual(h.calls.at(-1)[1], { order_id: 1004, reason: 'cold', item_ids: [] });
});

test('order-card trigger opens flow and sign-out clears private dialog state', async () => {
  const doc = createFakeDocument(await readFile(new URL('./fixtures/customer-shell.html', import.meta.url), 'utf8'));
  const stored = new Map();
  const calls = [];
  const order = { ...orders[0], customer_id: 1, status: 'delivered', total: 630, delivery_fee: 0,
    placed_at: '2027-01-01T00:00:00Z', eta: '2027-01-01T00:30:00Z', delivered_at: '2027-01-01T00:40:00Z' };
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: true }),
    localStorage: { getItem: (key) => stored.get(key), setItem: (key, value) => stored.set(key, value),
      removeItem: (key) => stored.delete(key) },
    fetch: async (url, options) => {
      calls.push([url, options]);
      if (url === '/api/auth/me') return json({ authenticated: true, local_demo: false,
        role: 'customer', customer: { id: 1, name: 'A' }, csrf_token: 'csrf', login_url: '/auth/login',
        auth_configured: true });
      if (url === '/api/orders') return json([order]);
      if (url.startsWith('/api/chat/')) return json([]);
      if (url === '/api/refunds/preview') return json(makePreview());
      if (url === '/api/auth/logout') return json({ ok: true });
      throw new Error(`Unexpected ${url}`);
    } };
  await import('./legacy/app.js?refund-integration');
  const list = doc.getElementById('orders-list');
  await waitFor(() => list.querySelectorAll('button').length === 1);
  await list.querySelectorAll('button')[0].click();
  const root = doc.getElementById('refund-dialog-root');
  assert.equal(root.hidden, false);
  const check = root.querySelectorAll('button').find((node) => node.textContent === 'Check eligibility');
  await check.click();
  assert.ok(root.textContent.includes('Server explanation'));
  await doc.getElementById('sign-out-button').click();
  await waitFor(() => root.hidden && root.textContent === '');
  assert.equal(calls.filter(([url]) => url === '/api/refunds/confirm').length, 0);
  assert.ok(![...stored.values()].includes(token));
});
