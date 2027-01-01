import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { ApiError, createApi, parseAuthMe, parseLogoutResponse } from '../api.js';
import {
  clearConversationId,
  conversationStorageKey,
  getOrCreateConversationId,
} from '../core.js';
import { accountDisplayName, authErrorCopy, sanitizeAuthMessage } from '../view-models.js';
import { createDeferred, createFakeDocument, waitFor } from './fake_dom.mjs';

const webRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

class MemoryStorage {
  constructor(initial = {}) {
    this.values = new Map(Object.entries(initial));
  }
  getItem(key) {
    return this.values.has(key) ? this.values.get(key) : null;
  }
  setItem(key, value) {
    this.values.set(key, String(value));
  }
  removeItem(key) {
    this.values.delete(key);
  }
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function detailResponse(detail, status) {
  return jsonResponse({ detail }, status);
}

function sseFrame(event, data) {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

function sseResponse(frames, { status = 200 } = {}) {
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      for (const frame of frames) controller.enqueue(encoder.encode(frame));
      controller.close();
    },
  });
  return new Response(stream, {
    status,
    headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
  });
}

const anonymousMe = {
  authenticated: false,
  local_demo: false,
  role: null,
  customer: null,
  csrf_token: null,
  login_url: '/auth/login',
  auth_configured: true,
};

const unconfiguredMe = {
  authenticated: false,
  local_demo: false,
  role: null,
  customer: null,
  csrf_token: null,
  login_url: '/auth/login',
  auth_configured: false,
};

const customerMe = {
  authenticated: true,
  local_demo: false,
  role: 'customer',
  customer: { id: 2, name: 'Asha Rao' },
  csrf_token: 'csrf-cust-2-token',
  login_url: '/auth/login',
  auth_configured: true,
};

const staffMe = {
  authenticated: true,
  local_demo: false,
  role: 'staff',
  customer: { id: 9, name: 'Priya Staff' },
  csrf_token: 'csrf-staff-9-token',
  login_url: '/auth/login',
  auth_configured: true,
};

const localDemoMe = {
  authenticated: true,
  local_demo: true,
  role: 'staff',
  customer: { id: 1, name: 'Demo Customer' },
  csrf_token: null,
  login_url: '/auth/login',
  auth_configured: false,
};

const sampleOrder = {
  id: 2001,
  customer_id: 2,
  restaurant: 'Spice Route',
  status: 'delivered',
  delivery_fee: 30,
  total: 380,
  placed_at: '2026-12-31T09:00:00Z',
  eta: '2026-12-31T09:30:00Z',
  delivered_at: '2026-12-31T09:28:00Z',
  items: [{ id: 1, name: 'Masala Dosa', price: 175, qty: 2 }],
};

const sampleRefund = {
  id: 41,
  order_id: 2001,
  amount: 450,
  reason: 'wrong',
  status: 'pending',
  created_at: '2026-12-31T09:35:00Z',
};

const sampleTicket = {
  id: 14,
  customer_id: 2,
  customer_name: 'Aarav',
  order_id: 2001,
  summary: 'Escalated refund request.',
  status: 'open',
  created_at: '2026-12-31T09:36:00Z',
  origin_conversation_id: null,
  legacy_context: true,
  assigned_identity_id: null,
  assigned_at: null,
  assigned_to_me: false,
};

async function loadPage({ script, htmlFile, caseId, responder, storage }) {
  const html = await readFile(path.join(webRoot, htmlFile === 'index.html' ? 'tests/fixtures/customer-shell.html' : 'tests/fixtures/admin-shell.html'), 'utf8');
  const document = createFakeDocument(html);
  const calls = [];
  const localStorage = storage || new MemoryStorage();
  const fetchImpl = async (url, options = {}) => {
    const call = {
      url,
      method: options.method || 'GET',
      headers: options.headers || {},
      cache: options.cache,
      rawBody: options.body,
    };
    calls.push(call);
    const result = await responder(call, calls);
    if (result instanceof Error) throw result;
    return result;
  };
  globalThis.window = {
    fetch: fetchImpl,
    localStorage,
    matchMedia: () => ({ matches: false }),
  };
  globalThis.document = document;
  const moduleUrl = `${pathToFileURL(path.join(webRoot, 'tests/legacy', script)).href}?authcase=${caseId}`;
  await import(moduleUrl);
  return { document, calls, localStorage };
}

test('parseAuthMe strictly validates frozen contract states and invariants', () => {
  assert.deepEqual(parseAuthMe(anonymousMe), anonymousMe);
  assert.deepEqual(parseAuthMe(unconfiguredMe), unconfiguredMe);
  assert.deepEqual(parseAuthMe(customerMe), customerMe);
  assert.deepEqual(parseAuthMe(staffMe), staffMe);
  assert.deepEqual(parseAuthMe(localDemoMe), localDemoMe);
  assert.deepEqual(parseAuthMe({ ...staffMe, customer: null }), { ...staffMe, customer: null });

  const invalid = [
    null,
    [],
    { ...anonymousMe, role: 'customer' },
    { ...anonymousMe, customer: { id: 1, name: 'Leak' } },
    { ...anonymousMe, csrf_token: 'stray' },
    { ...anonymousMe, local_demo: true },
    { ...customerMe, role: 'admin' },
    { ...customerMe, role: null },
    { ...customerMe, customer: null },
    { ...customerMe, customer: { id: -1, name: 'Bad' } },
    { ...customerMe, csrf_token: null },
    { ...customerMe, csrf_token: '   ' },
    { ...customerMe, csrf_token: 'bad\r\ntoken' },
    { ...localDemoMe, csrf_token: 'unexpected-demo-token' },
    { ...customerMe, login_url: 'https://evil.example/login' },
    { ...customerMe, login_url: '//evil.example/login' },
    { ...customerMe, login_url: 'javascript:alert(1)' },
    { ...customerMe, login_url: '/other' },
    { ...customerMe, auth_configured: 'yes' },
  ];

  for (const candidate of invalid) {
    assert.throws(() => parseAuthMe(candidate), (error) => {
      assert.ok(error instanceof ApiError);
      assert.match(error.message, /unexpected response/);
      return true;
    });
  }

  assert.deepEqual(parseLogoutResponse({ ok: true }), { ok: true });
  assert.deepEqual(parseLogoutResponse({ ok: false }), { ok: false });
  assert.throws(() => parseLogoutResponse({ ok: 'true' }), /unexpected response/);
});

test('API client keeps CSRF in memory, attaches it to JSON/SSE/logout POSTs, and clears it on logout/401', async () => {
  const calls = [];
  let mode = 'authenticated';
  const api = createApi(async (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', headers: options.headers || {}, cache: options.cache });
    if (url === '/api/auth/me') return jsonResponse(staffMe);
    if (url === '/api/orders') {
      return mode === 'expired' ? detailResponse('Expired', 401) : jsonResponse([sampleOrder]);
    }
    if (url === '/api/chat') return jsonResponse({ reply: 'Hi', sources: [], actions: [] });
    if (url === '/api/chat/stream') {
      return sseResponse([sseFrame('result', { reply: 'Hi', sources: [], actions: [] })]);
    }
    if (url === '/api/admin/refunds/41') {
      return jsonResponse({ ok: true, message: 'Approved', data: {} });
    }
    if (url === '/api/auth/logout') return jsonResponse({ ok: true });
    return detailResponse('Not found', 404);
  });

  const me = await api.getMe();
  assert.equal(me.csrf_token, 'csrf-staff-9-token');
  assert.equal(calls[0].cache, 'no-store');

  await api.listOrders();
  assert.equal(calls[1].headers['X-CSRF-Token'], me.csrf_token, 'orders read is bound to this tab');

  await api.sendChat('conv-1', 'Hello');
  assert.equal(calls[2].headers['X-CSRF-Token'], 'csrf-staff-9-token');

  await api.streamChat('conv-1', 'Hello SSE');
  assert.equal(calls[3].headers['X-CSRF-Token'], 'csrf-staff-9-token');
  assert.equal(calls[3].headers.Accept, 'text/event-stream');

  await api.decideRefund(41, 'approved');
  assert.equal(calls[4].headers['X-CSRF-Token'], 'csrf-staff-9-token');

  await api.logout();
  assert.equal(calls[5].url, '/api/auth/logout');
  assert.equal(calls[5].method, 'POST');
  assert.equal(calls[5].headers['X-CSRF-Token'], 'csrf-staff-9-token');

  // After logout, CSRF token is cleared and not attached.
  await api.sendChat('conv-1', 'After logout');
  assert.equal(calls[6].headers['X-CSRF-Token'], undefined);

  // Re-authenticate, then verify 401 clears CSRF token automatically.
  await api.getMe();
  mode = 'expired';
  await assert.rejects(() => api.listOrders(), (error) => error.status === 401);
  await api.sendChat('conv-1', 'After expiry');
  assert.equal(calls[9].headers['X-CSRF-Token'], undefined);
});

test('local-demo auth leaves X-CSRF-Token omitted on unsafe calls', async () => {
  const calls = [];
  const api = createApi(async (url, options = {}) => {
    calls.push({ url, headers: options.headers || {} });
    if (url === '/api/auth/me') return jsonResponse(localDemoMe);
    if (url === '/api/chat/stream') {
      return sseResponse([sseFrame('result', { reply: 'Demo ok', sources: [], actions: [] })]);
    }
    return detailResponse('Not found', 404);
  });

  await api.getMe();
  await api.streamChat('conv-demo', 'Where is my order?');
  assert.equal(calls[1].headers['X-CSRF-Token'], undefined);
});

test('conversation storage keys isolate customers and clear stale keys on sign-out', () => {
  assert.equal(conversationStorageKey(anonymousMe), null);
  assert.equal(conversationStorageKey(localDemoMe), 'quickbite.conversation_id');
  assert.equal(conversationStorageKey(customerMe), 'quickbite.conversation_id.customer.2');
  assert.equal(conversationStorageKey(staffMe), 'quickbite.conversation_id.customer.9');
  assert.equal(conversationStorageKey({ ...staffMe, customer: null }), null);

  const storage = new MemoryStorage({
    'quickbite.conversation_id': 'other-users-legacy-chat',
    'quickbite.conversation_id.customer.5': 'customer-5-chat',
  });
  const key = conversationStorageKey(customerMe);
  const cust2Id = getOrCreateConversationId(storage, () => 'qb-cust-2-fresh', key);
  assert.equal(cust2Id, 'qb-cust-2-fresh');
  assert.equal(storage.getItem('quickbite.conversation_id.customer.5'), 'customer-5-chat');

  clearConversationId(storage, key);
  assert.equal(storage.getItem('quickbite.conversation_id.customer.2'), null);
  assert.equal(storage.getItem('quickbite.conversation_id'), null);
  assert.equal(storage.getItem('quickbite.conversation_id.customer.5'), 'customer-5-chat');
});

test('auth error copy sanitizes implementation variable names and jargon', () => {
  const leaky = new ApiError('Missing OIDC_ISSUER and CLIENT_SECRET env var for authlib', {
    status: 503,
  });
  assert.equal(
    authErrorCopy(leaky),
    'Sign-in is temporarily unavailable right now. Please try again later.'
  );
  assert.equal(
    sanitizeAuthMessage('DATABASE_URL connection failed', 'Fallback copy'),
    'Fallback copy'
  );
  assert.equal(
    authErrorCopy(new ApiError('Invalid CSRF token', { status: 403 })),
    'Your session security check failed. Refresh the session or sign in again before trying again.'
  );
  assert.equal(accountDisplayName({ ...customerMe, customer: { id: 2, name: '  <b>Asha</b>  ' } }), '<b>Asha</b>');
});

test('anonymous user sees sign-in state and never loads orders or chat history', async () => {
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'anon-chat',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'legacy-secret-conv' }),
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(anonymousMe);
      throw new Error(`Anonymous user must not call ${call.url}`);
    },
  });
  const { document, calls } = page;

  await waitFor(() => document.getElementById('auth-panel').hidden === false);
  assert.deepEqual(calls.map((call) => call.url), ['/api/auth/me']);
  assert.equal(document.getElementById('demo-chip').hidden, true);
  assert.equal(document.getElementById('admin-link').hidden, true);
  assert.equal(document.getElementById('account-name').hidden, true);
  assert.equal(document.getElementById('sign-out-button').hidden, true);
  assert.equal(document.getElementById('sign-in-link').hidden, false);
  assert.equal(document.getElementById('sign-in-link').getAttribute('href'), '/auth/login');
  assert.equal(document.getElementById('auth-panel-signin').hidden, false);
  assert.equal(document.getElementById('auth-panel-signin').getAttribute('href'), '/auth/login');
  assert.equal(document.getElementById('chat-input').disabled, true);
  assert.equal(document.getElementById('chat-send').disabled, true);
  assert.equal(document.getElementById('orders-refresh').disabled, true);
  for (const button of document.sampleButtons) assert.equal(button.disabled, true);
  assert.doesNotMatch(document.getElementById('site-footer-text').textContent, /local demo/i);
});

test('auth unavailable (auth_configured false or 503) hides jargon and provides retry', async () => {
  let attempt = 0;
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'unconfigured-chat',
    responder: (call) => {
      if (call.url === '/api/auth/me') {
        attempt += 1;
        if (attempt === 1) {
          return detailResponse('OIDC_CLIENT_ID and SESSION_SECRET are not set', 503);
        }
        return jsonResponse(unconfiguredMe);
      }
      throw new Error(`Unconfigured auth must not call ${call.url}`);
    },
  });
  const { document } = page;

  await waitFor(() => document.getElementById('auth-panel').hidden === false && attempt === 1);
  const message = document.getElementById('auth-panel-message').textContent;
  assert.doesNotMatch(message, /OIDC_CLIENT_ID|SESSION_SECRET/);
  assert.equal(document.getElementById('auth-panel-signin').hidden, true);
  assert.equal(document.getElementById('auth-panel-retry').hidden, false);
  assert.equal(document.getElementById('admin-link').hidden, true);

  await document.getElementById('auth-panel-retry').click();
  await waitFor(() => attempt === 2 && document.getElementById('auth-panel-title').textContent === 'Sign-in is unavailable');
  assert.equal(document.getElementById('auth-panel-signin').hidden, true);
  assert.equal(document.getElementById('chat-input').disabled, true);
});

test('authenticated customer hides admin link, isolates conversation ID, attaches CSRF, and clears data on logout', async () => {
  const storage = new MemoryStorage({
    'quickbite.conversation_id': 'other-users-conv-99',
  });
  const requestedUrls = [];
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'customer-lifecycle',
    storage,
    responder: (call) => {
      requestedUrls.push(call.url);
      if (call.url === '/api/auth/me') return jsonResponse(customerMe);
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url.startsWith('/api/chat/') && call.method === 'GET') return jsonResponse([]);
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        assert.equal(call.headers['X-CSRF-Token'], 'csrf-cust-2-token');
        return sseResponse([
          sseFrame('result', { reply: 'Your dosa order was delivered.', sources: [], actions: [] }),
        ]);
      }
      if (call.url === '/api/auth/logout' && call.method === 'POST') {
        assert.equal(call.headers['X-CSRF-Token'], 'csrf-cust-2-token');
        return jsonResponse({ ok: true });
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;

  await waitFor(
    () =>
      document.getElementById('chat-input').disabled === false &&
      document.getElementById('orders-list').textContent.includes('Order #2001'),
    'customer chat and orders'
  );

  // Must NOT reuse legacy unscoped conversation ID.
  assert.equal(requestedUrls.includes('/api/chat/other-users-conv-99'), false);
  const custHistoryCall = calls.find((call) => call.method === 'GET' && call.url.startsWith('/api/chat/'));
  assert.ok(custHistoryCall);
  assert.equal(document.getElementById('demo-chip').hidden, true);
  assert.equal(document.getElementById('admin-link').hidden, true);
  assert.equal(document.getElementById('account-name').hidden, false);
  assert.equal(document.getElementById('account-name').textContent, 'Asha Rao');
  assert.equal(document.getElementById('sign-out-button').hidden, false);
  assert.doesNotMatch(document.getElementById('site-footer-text').textContent, /local demo/i);

  // Never leak CSRF token into localStorage or DOM text.
  for (const [, value] of storage.values.entries()) {
    assert.equal(value.includes('csrf-cust-2-token'), false);
  }
  assert.equal(document.getElementById('account-name').textContent.includes('csrf-cust-2-token'), false);

  document.getElementById('chat-input').value = 'Status please';
  await document.getElementById('chat-form').requestSubmit();
  await waitFor(() => document.getElementById('chat-log').children.length === 2);

  // Sign out revokes session with CSRF and clears private rendered state and storage.
  document.getElementById('chat-input').value = 'Private unsent note';
  await document.getElementById('sign-out-button').click();
  await waitFor(
    () => document.getElementById('auth-panel-title').textContent === 'You have signed out',
    'logout completion'
  );
  assert.equal(document.getElementById('chat-log').children.length, 0);
  assert.equal(document.getElementById('chat-input').value, '');
  assert.equal(document.getElementById('chat-input').disabled, true);
  assert.equal(document.getElementById('orders-list').textContent.includes('Order #2001'), false);
  assert.equal(document.getElementById('account-name').hidden, true);
  assert.equal(document.getElementById('sign-out-button').hidden, true);
  assert.equal(document.getElementById('sign-in-link').hidden, false);
  assert.equal(storage.getItem('quickbite.conversation_id.customer.2'), null);
  assert.equal(storage.getItem('quickbite.conversation_id'), null);
});

test('chat session expiry (401) on SSE preserves draft, clears private data, and never retries POST', async () => {
  let streamCalls = 0;
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'chat-401-expiry',
    storage: new MemoryStorage({ 'quickbite.conversation_id.customer.9': 'staff-conv-9' }),
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(staffMe);
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url === '/api/chat/staff-conv-9') return jsonResponse([]);
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return detailResponse('Session expired', 401);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document } = page;

  await waitFor(
    () =>
      document.getElementById('chat-input').disabled === false &&
      document.getElementById('admin-link').hidden === false
  );
  document.getElementById('chat-input').value = 'Please cancel order 2001';
  await document.getElementById('chat-form').requestSubmit();

  await waitFor(() => document.getElementById('auth-panel').hidden === false);
  assert.equal(streamCalls, 1);
  assert.equal(document.getElementById('admin-link').hidden, true, 'stale staff link must be hidden');
  assert.equal(document.getElementById('account-name').hidden, true);
  assert.equal(document.getElementById('sign-out-button').hidden, true);
  assert.equal(document.getElementById('sign-in-link').hidden, false);
  assert.equal(document.getElementById('orders-list').textContent.includes('Order #2001'), false);
  assert.equal(document.getElementById('chat-input').value, 'Please cancel order 2001');
  assert.equal(document.getElementById('chat-input').disabled, true);
});

test('chat logout failure keeps session active and surfaces error without auto-retry', async () => {
  let logoutCalls = 0;
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'logout-failure',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(customerMe);
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url.startsWith('/api/chat/')) return jsonResponse([]);
      if (call.url === '/api/auth/logout') {
        logoutCalls += 1;
        return detailResponse('Logout unavailable', 503);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document } = page;

  await waitFor(() => document.getElementById('sign-out-button').hidden === false);
  await document.getElementById('sign-out-button').click();
  await waitFor(() => document.getElementById('auth-error').hidden === false);
  assert.equal(logoutCalls, 1);
  assert.equal(document.getElementById('sign-out-button').disabled, false);
  assert.equal(document.getElementById('account-name').textContent, 'Asha Rao');
  assert.equal(document.getElementById('orders-list').textContent.includes('Order #2001'), true);
});

test('admin page blocks non-staff customers and anonymous users without calling admin APIs', async () => {
  const anonPage = await loadPage({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-anon',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(anonymousMe);
      throw new Error(`Anonymous admin visitor must not call ${call.url}`);
    },
  });
  await waitFor(() => anonPage.document.getElementById('auth-panel').hidden === false);
  assert.equal(anonPage.document.getElementById('admin-grid').hidden, true);
  assert.equal(anonPage.document.getElementById('refresh-lists').disabled, true);
  assert.equal(anonPage.document.getElementById('auth-panel-signin').hidden, false);

  const custPage = await loadPage({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-customer',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(customerMe);
      throw new Error(`Non-staff customer must not call ${call.url}`);
    },
  });
  await waitFor(() => custPage.document.getElementById('auth-panel').hidden === false);
  assert.equal(custPage.document.getElementById('admin-grid').hidden, true);
  assert.equal(custPage.document.getElementById('refresh-lists').disabled, true);
  assert.equal(custPage.document.getElementById('account-name').textContent, 'Asha Rao');
  assert.equal(custPage.document.getElementById('sign-out-button').hidden, false);
  assert.equal(custPage.document.getElementById('auth-panel-title').textContent, 'Staff access required');
  assert.equal(custPage.document.getElementById('auth-panel-home').hidden, false);
});

test('admin staff attaches CSRF on decisions and clears stale staff controls on 401 expiry without refreshing', async () => {
  let decisionCalls = 0;
  let refundsGetCalls = 0;
  const page = await loadPage({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-staff-expiry',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(staffMe);
      if (call.url === '/api/admin/refunds' && call.method === 'GET') {
        refundsGetCalls += 1;
        return jsonResponse([sampleRefund]);
      }
      if (call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET') {
        return jsonResponse([sampleTicket]);
      }
      if (call.url === '/api/admin/refunds/41' && call.method === 'POST') {
        decisionCalls += 1;
        assert.equal(call.headers['X-CSRF-Token'], 'csrf-staff-9-token');
        return detailResponse('Session expired', 401);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document } = page;

  await waitFor(
    () =>
      document.getElementById('admin-grid').hidden === false &&
      document.getElementById('refunds-list').querySelectorAll('button').length === 2
  );
  assert.equal(document.getElementById('demo-chip').hidden, true);
  assert.equal(document.getElementById('account-name').textContent, 'Priya Staff');
  assert.equal(document.getElementById('sign-out-button').hidden, false);
  assert.doesNotMatch(document.getElementById('site-footer-text').textContent, /local demo/i);

  document.getElementById('refunds-list').querySelectorAll('button')[0].click();
  await waitFor(() => document.getElementById('auth-panel').hidden === false);
  assert.equal(decisionCalls, 1);
  assert.equal(refundsGetCalls, 1, 'must not spam refresh lists after 401 session expiry');
  assert.equal(document.getElementById('admin-grid').hidden, true);
  assert.equal(document.getElementById('refunds-list').querySelectorAll('button').length, 0);
  assert.equal(document.getElementById('tickets-list').children.length, 0);
  assert.equal(document.getElementById('refresh-lists').disabled, true);
  assert.equal(document.getElementById('sign-out-button').hidden, true);
  assert.equal(document.getElementById('sign-in-link').hidden, false);
});

test('missing CSRF token in non-demo bootstrap is rejected cleanly without enabling mutations', async () => {
  const brokenMe = { ...customerMe, csrf_token: null };
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'missing-csrf-bootstrap',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(brokenMe);
      throw new Error(`Must not call ${call.url} when CSRF token is missing`);
    },
  });
  const { document } = page;

  await waitFor(() => document.getElementById('auth-panel').hidden === false);
  assert.equal(document.getElementById('auth-panel-retry').hidden, false);
  assert.equal(document.getElementById('chat-input').disabled, true);
  assert.equal(document.getElementById('account-name').hidden, true);
});

test('admin in-flight logout ignores late list responses and clears private data', async () => {
  const pendingRefunds = createDeferred();
  const page = await loadPage({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-logout-race',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(staffMe);
      if (call.url === '/api/admin/refunds') return pendingRefunds.promise;
      if (call.url.startsWith('/api/admin/support/tickets')) return jsonResponse([sampleTicket]);
      if (call.url === '/api/auth/logout') {
        assert.equal(call.headers['X-CSRF-Token'], 'csrf-staff-9-token');
        return jsonResponse({ ok: true });
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document } = page;

  await waitFor(() => document.getElementById('sign-out-button').hidden === false);
  await document.getElementById('sign-out-button').click();
  await waitFor(() => document.getElementById('auth-panel-title').textContent === 'You have signed out');

  pendingRefunds.resolve(jsonResponse([sampleRefund]));
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.equal(document.getElementById('admin-grid').hidden, true);
  assert.equal(document.getElementById('refunds-list').textContent.includes('Refund #41'), false);
  assert.equal(document.getElementById('tickets-list').children.length, 0);
});

test('offline bootstrap error shows retry and recovers cleanly on retry', async () => {
  let attempt = 0;
  const page = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'offline-bootstrap-retry',
    responder: (call) => {
      if (call.url === '/api/auth/me') {
        attempt += 1;
        if (attempt === 1) return new TypeError('fetch failed');
        return jsonResponse(customerMe);
      }
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url.startsWith('/api/chat/')) return jsonResponse([]);
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document } = page;

  await waitFor(() => document.getElementById('auth-panel').hidden === false && attempt === 1);
  assert.equal(document.getElementById('auth-panel-title').textContent, 'Could not check your session');
  assert.match(document.getElementById('auth-panel-message').textContent, /Could not reach the server/);
  assert.equal(document.getElementById('auth-panel-retry').hidden, false);

  await document.getElementById('auth-panel-retry').click();
  await waitFor(
    () =>
      attempt === 2 &&
      document.getElementById('chat-input').disabled === false &&
      document.getElementById('orders-list').textContent.includes('Order #2001')
  );
  assert.equal(document.getElementById('auth-panel').hidden, true);
});

test('chat 403 CSRF error on SSE preserves draft without auto-retry and admin 403 clears staff controls', async () => {
  let streamCalls = 0;
  const chatPage = await loadPage({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'chat-403-csrf',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(customerMe);
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url.startsWith('/api/chat/') && call.method === 'GET') return jsonResponse([]);
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return detailResponse('CSRF token mismatch', 403);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  await waitFor(() => chatPage.document.getElementById('chat-input').disabled === false);
  chatPage.document.getElementById('chat-input').value = 'Keep this draft';
  await chatPage.document.getElementById('chat-form').requestSubmit();
  await waitFor(() => chatPage.document.getElementById('chat-error').hidden === false);
  assert.equal(streamCalls, 1);
  assert.equal(chatPage.document.getElementById('chat-input').value, 'Keep this draft');
  assert.match(chatPage.document.getElementById('chat-error').textContent, /security check failed/);

  let refundsGets = 0;
  const adminPage = await loadPage({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-403-role',
    responder: (call) => {
      if (call.url === '/api/auth/me') return jsonResponse(staffMe);
      if (call.url === '/api/admin/refunds' && call.method === 'GET') {
        refundsGets += 1;
        return jsonResponse([sampleRefund]);
      }
      if (call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET') {
        return jsonResponse([sampleTicket]);
      }
      if (call.url === '/api/admin/refunds/41' && call.method === 'POST') {
        return detailResponse('Staff access required', 403);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  await waitFor(() => adminPage.document.getElementById('refunds-list').querySelectorAll('button').length === 2);
  adminPage.document.getElementById('refunds-list').querySelectorAll('button')[0].click();
  await waitFor(() => adminPage.document.getElementById('auth-panel').hidden === false);
  assert.equal(refundsGets, 1);
  assert.equal(adminPage.document.getElementById('admin-grid').hidden, true);
  assert.equal(adminPage.document.getElementById('refresh-lists').disabled, true);
  assert.equal(adminPage.document.getElementById('auth-panel-title').textContent, 'Staff access required');
});

test('late logout 401 cannot clear a newly bootstrapped account', async () => {
  const logout = createDeferred();
  const tracking = createDeferred();
  let meCalls = 0;
  const page = await loadPage({ script: 'app.js', htmlFile: 'index.html', caseId: 'logout-new-account',
    responder(call) {
      if (call.url === '/api/auth/me') return jsonResponse(++meCalls === 1 ? customerMe : staffMe);
      if (call.url === '/api/orders' || call.url.startsWith('/api/chat/')) return jsonResponse([]);
      if (call.url === '/api/requests') return meCalls === 1 ? tracking.promise : jsonResponse({ items: [], next_cursor: null });
      if (call.url === '/api/auth/logout') return logout.promise;
      return detailResponse('Unexpected', 404);
    },
  });
  const el = id => page.document.getElementById(id);
  await waitFor(() => !el('chat-input').disabled);
  const signingOut = el('sign-out-button').click();
  tracking.resolve(detailResponse('Expired', 401));
  await waitFor(() => !el('auth-panel-retry').hidden);
  await el('auth-panel-retry').click();
  await waitFor(() => !el('chat-input').disabled && el('account-name').textContent.includes('Priya'));
  logout.resolve(detailResponse('Old session expired', 401));
  await signingOut;
  assert.equal(el('account-name').hidden, false);
  assert.match(el('account-name').textContent, /Priya/);
  assert.equal(el('chat-input').disabled, false);
});
