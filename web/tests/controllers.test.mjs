import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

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
      for (const frame of frames) {
        controller.enqueue(encoder.encode(frame));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status,
    headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
  });
}

function parseBody(call) {
  return call.rawBody ? JSON.parse(call.rawBody) : null;
}

const localDemoAuthMe = {
  authenticated: true,
  local_demo: true,
  role: 'staff',
  customer: { id: 1, name: 'Demo Customer' },
  csrf_token: null,
  login_url: '/auth/login',
  auth_configured: false,
};

async function loadController({
  script,
  htmlFile,
  caseId,
  responder,
  storage,
  storageThrows = false,
  authMe = localDemoAuthMe,
}) {
  const html = await readFile(path.join(webRoot, htmlFile === 'index.html' ? 'tests/fixtures/customer-shell.html' : 'tests/fixtures/admin-shell.html'), 'utf8');
  const document = createFakeDocument(html);
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    const call = {
      url,
      method: options.method || 'GET',
      headers: options.headers || {},
      rawBody: options.body,
      cache: options.cache,
    };
    calls.push(call);
    if (url === '/api/notifications?limit=20') return jsonResponse({ items: [], next_cursor: null, unread_count: 0 });
    if (url === '/api/requests') return jsonResponse({ items: [], next_cursor: null });
    if (url === '/api/auth/me' && authMe !== undefined) {
      return jsonResponse(authMe);
    }
    const result = await responder(call, calls);
    if (result instanceof Error) throw result;
    return result;
  };
  const localStorage = storage || new MemoryStorage();
  const window = {
    fetch: fetchImpl,
    matchMedia: () => ({ matches: false }),
  };
  if (storageThrows) {
    Object.defineProperty(window, 'localStorage', {
      get() {
        throw new Error('Storage is blocked');
      },
    });
  } else {
    window.localStorage = localStorage;
  }
  globalThis.window = window;
  globalThis.document = document;
  const moduleUrl = `${pathToFileURL(path.join(webRoot, 'tests/legacy', script)).href}?controller=${caseId}`;
  await import(moduleUrl);
  return { document, calls, localStorage };
}

const sampleSource = {
  source: 'refunds.md',
  section: 'Cold food',
  content: 'Cold food gets a flat **Rs 50** refund.',
  score: 0.9,
};

const sampleOrder = {
  id: 1003,
  customer_id: 1,
  restaurant: 'Spice Route',
  status: 'placed',
  delivery_fee: 30,
  total: 420,
  placed_at: '2026-12-31T09:00:00Z',
  eta: '2026-12-31T09:45:00Z',
  delivered_at: null,
  items: [
    { id: 1, name: 'Paneer Tikka', price: 180, qty: 2 },
    { id: 2, name: 'Garlic Naan', price: 30, qty: 2 },
  ],
};

const sampleRefund = {
  id: 12,
  order_id: 1004,
  amount: 450,
  reason: 'cold',
  status: 'pending',
  created_at: '2026-12-31T09:02:00Z',
};

const sampleTicket = {
  id: 4,
  customer_id: 1,
  customer_name: 'Aarav',
  order_id: 1003,
  summary: 'Customer asked for a human.',
  status: 'open',
  created_at: '2026-12-31T09:03:00Z',
  origin_conversation_id: null,
  legacy_context: true,
  assigned_identity_id: null,
  assigned_at: null,
  assigned_to_me: false,
};

function resultBody(ok, message, data = {}) {
  return { ok, message, data };
}

test('orders drawer starts closed, opens and closes with accessible state and focus restoration', async () => {
  const { document } = await loadController({
    script: 'app.js', htmlFile: 'index.html', caseId: 'orders-drawer',
    responder: (call) => jsonResponse(call.url === '/api/orders' ? [] : []),
  });
  const toggle = document.getElementById('orders-toggle');
  const drawer = document.getElementById('orders-drawer');
  const close = document.getElementById('orders-close');
  const main = document.getElementById('support-main');
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(drawer.getAttribute('aria-hidden'), 'true');
  assert.notEqual(drawer.getAttribute('inert'), null);
  await toggle.click();
  assert.equal(main.getAttribute('data-orders-open'), 'true');
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(drawer.getAttribute('aria-hidden'), 'false');
  assert.equal(drawer.getAttribute('inert'), null);
  assert.equal(close.focusCount, 1);
  await drawer.dispatchEvent({ type: 'keydown', key: 'Escape' });
  assert.equal(main.getAttribute('data-orders-open'), 'false');
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.notEqual(drawer.getAttribute('inert'), null);
  assert.equal(toggle.focusCount, 1);
  await toggle.click();
  await close.click();
  assert.equal(drawer.getAttribute('aria-hidden'), 'true');
  assert.equal(toggle.focusCount, 2);
});

test('compact suggestion label submits its original full question', async () => {
  const { document, calls } = await loadController({
    script: 'app.js', htmlFile: 'index.html', caseId: 'compact-suggestion',
    responder: (call) => call.url === '/api/chat/stream'
      ? sseResponse([sseFrame('result', { reply: 'Delivery fees depend on the order value.', sources: [], actions: [] })])
      : jsonResponse([]),
  });
  await waitFor(() => !document.getElementById('chat-input').disabled);
  const button = document.sampleButtons.find((item) => item.textContent === 'Delivery fee');
  assert.ok(button);
  await button.click();
  await waitFor(() => calls.some((call) => call.url === '/api/chat/stream'));
  assert.equal(parseBody(calls.find((call) => call.url === '/api/chat/stream')).message,
    'Why was I charged a delivery fee?');
});

test('chat controller restores history with formatted Markdown, literal user text, sources and orders', async () => {
  const hostile = '<img src=x onerror=alert(1)>';
  const history = [
    {
      id: 1,
      conversation_id: 'conv-ui-1',
      role: 'user',
      content: '**Not bold** for user input',
      meta_json: {},
      created_at: '2026-12-31T09:00:00Z',
    },
    {
      id: 2,
      conversation_id: 'conv-ui-1',
      role: 'assistant',
      content: [
        `Reply with markup ${hostile}`,
        '',
        '1. **Order #1003** — Placed',
        '2. **Order #1004** — Delivered',
      ].join('\n'),
      meta_json: {
        sources: [
          sampleSource,
          { ...sampleSource, source: 'delivery.md', section: 'Delivery fee <b>rules</b>' },
        ],
        actions: [
          {
            tool: 'request_refund',
            result: resultBody(true, 'Refund request created and pending review.', {
              order_id: 1004,
              refund_id: 12,
              amount: 450,
              refund_status: 'pending',
            }),
          },
        ],
      },
      created_at: '2026-12-31T09:01:00Z',
    },
  ];

  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'history',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-ui-1' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url === '/api/chat/conv-ui-1') return jsonResponse(history);
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;

  await waitFor(
    () =>
      document.getElementById('chat-log').children.length === 2 &&
      document.getElementById('orders-list').textContent.includes('Order #1003') &&
      document.getElementById('chat-input').disabled === false,
    'history and orders to load'
  );

  assert.deepEqual(
    calls.map((call) => call.url).sort(),
    ['/api/auth/me', '/api/chat/conv-ui-1', '/api/notifications?limit=20', '/api/orders', '/api/requests']
  );
  assert.equal(document.getElementById('demo-chip').hidden, false);
  assert.equal(document.getElementById('admin-link').hidden, false);
  assert.equal(document.getElementById('sign-out-button').hidden, true);
  const log = document.getElementById('chat-log');
  // User message stays literal plain text (no <strong> element).
  assert.equal(log.children[0].querySelectorAll('strong').length, 0);
  assert.match(log.children[0].textContent, /\*\*Not bold\*\* for user input/);

  const assistantNode = log.children[1];
  const assistantText = assistantNode.textContent;
  assert.match(assistantText, /Reply with markup <img src=x onerror=alert\(1\)>/);
  assert.equal(assistantNode.querySelectorAll('img').length, 0);
  assert.equal(assistantNode.querySelectorAll('ol').length, 1);
  assert.equal(assistantNode.querySelectorAll('ol')[0].querySelectorAll('li').length, 2);
  assert.ok(assistantNode.querySelectorAll('strong').some((el) => el.textContent === 'Order #1003'));
  assert.ok(assistantNode.querySelectorAll('strong').some((el) => el.textContent === 'Rs 50'));
  const sourceDisclosure = assistantNode.querySelectorAll('details').find((el) => el.className === 'message__sources');
  assert.ok(sourceDisclosure, 'sources remain accessible inside a native disclosure');
  assert.equal(sourceDisclosure.getAttribute('open'), null, 'sources start collapsed');
  assert.match(sourceDisclosure.querySelectorAll('summary')[0].textContent, /Sources \(2\)/);
  assert.match(assistantText, /refunds\.md · Cold food/);
  assert.match(assistantText, /delivery\.md · Delivery fee <b>rules<\/b>/);
  assert.match(assistantText, /Refund request/);
  assert.match(assistantText, /Pending review/);
  assert.match(assistantText, /Refund #12/);
  assert.equal(assistantNode.querySelectorAll('a').find((link) => link.textContent === 'Track refund #12').getAttribute('href'), '#requests/refund/12');
  assert.match(assistantText, /Amount Rs 450/);
  assert.match(assistantText, /Refund status: Pending/);
  assert.match(assistantText, /Refund request created and pending review\./);
  assert.equal(assistantNode._innerHTMLTouched, false);

  assert.equal(document.getElementById('chat-empty').hidden, true);
  assert.equal(document.getElementById('chat-input').disabled, false);
  // Send button stays disabled while the composer is empty.
  assert.equal(document.getElementById('chat-send').disabled, true);
  for (const button of document.sampleButtons) assert.equal(button.disabled, false);

  document.getElementById('chat-input').value = 'Where is my order?';
  await document.getElementById('chat-input').dispatchEvent({ type: 'input' });
  assert.equal(document.getElementById('chat-send').disabled, false);

  const ordersText = document.getElementById('orders-list').textContent;
  assert.match(ordersText, /Placed/);
  assert.match(ordersText, /Rs 420/);
  assert.match(ordersText, /Rs 30/);
  assert.match(ordersText, /2 × Paneer Tikka/);
  assert.equal(document.getElementById('orders-list').getAttribute('aria-busy'), 'false');
});

test('blocked localStorage getter still initializes chat with an in-page conversation ID', async () => {
  let streamRequests = 0;
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'blocked-storage',
    storageThrows: true,
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url.startsWith('/api/chat/') && call.url !== '/api/chat/stream' && call.method === 'GET') {
        return jsonResponse([]);
      }
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamRequests += 1;
        return sseResponse([
          sseFrame('status', { message: 'Checking your orders…' }),
          sseFrame('result', {
            reply: '1. **Order #1003** is placed.',
            sources: [],
            actions: [],
          }),
        ]);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;

  await waitFor(
    () =>
      document.getElementById('chat-empty').hidden === false &&
      document.getElementById('chat-input').disabled === false &&
      calls.some((call) => call.method === 'GET' && call.url.startsWith('/api/chat/')),
    'chat to initialize without storage'
  );

  const historyCall = calls.find((call) => call.method === 'GET' && call.url.startsWith('/api/chat/'));
  const conversationId = decodeURIComponent(historyCall.url.slice('/api/chat/'.length));
  assert.match(conversationId, /^qb-[a-z0-9-]+$/);
  assert.equal(document.getElementById('chat-log').children.length, 0);
  assert.match(document.getElementById('chat-empty').textContent, /No messages yet/);

  document.getElementById('chat-input').value = 'Hello';
  await document.getElementById('chat-form').requestSubmit();
  await waitFor(() => streamRequests === 1 && document.getElementById('chat-log').children.length === 2);
  const post = calls.find((call) => call.method === 'POST' && call.url === '/api/chat/stream');
  assert.equal(parseBody(post).conversation_id, conversationId);
  assert.equal(parseBody(post).message, 'Hello');
  const assistant = document.getElementById('chat-log').children[1];
  assert.equal(assistant.querySelectorAll('ol').length, 1);
  assert.equal(assistant.querySelectorAll('strong')[0].textContent, 'Order #1003');
  assert.equal(document.getElementById('chat-input').value, '');
  assert.equal(document.getElementById('chat-input').disabled, false);
});

test('chat submit uses SSE progress statuses, blocks duplicates and refreshes orders after action', async () => {
  let currentOrders = [sampleOrder];
  let streamCalls = 0;
  const pendingStream = createDeferred();
  const encoder = new TextEncoder();
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'duplicate-submit',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-dupe' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse(currentOrders);
      if (call.url === '/api/chat/conv-dupe' && call.method === 'GET') return jsonResponse([]);
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(': keep-alive\n\n'));
              controller.enqueue(
                encoder.encode(sseFrame('status', { message: 'Checking your order…' }))
              );
              pendingStream.promise.then((payload) => {
                controller.enqueue(
                  encoder.encode(sseFrame('status', { message: 'Running cancel_order tool' }))
                );
                controller.enqueue(encoder.encode(sseFrame('result', payload)));
                controller.close();
              });
            },
          }),
          { status: 200, headers: { 'Content-Type': 'text/event-stream' } }
        );
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const send = document.getElementById('chat-send');
  const statusLine = document.getElementById('chat-status');

  await waitFor(
    () =>
      input.disabled === false &&
      calls.filter((call) => call.url === '/api/orders').length === 1 &&
      document.getElementById('orders-list').textContent.includes('Order #1003'),
    'initial page load'
  );
  input.value = 'Cancel my latest order';
  const firstSubmit = form.requestSubmit();
  await waitFor(
    () =>
      streamCalls === 1 &&
      input.disabled === true &&
      send.disabled === true &&
      statusLine.textContent === 'Checking your order…',
    'first SSE submission to emit status'
  );
  assert.equal(statusLine.getAttribute('data-active'), 'true');

  await form.requestSubmit();
  document.sampleButtons[0].click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(streamCalls, 1, 'duplicate submissions must not call POST /api/chat/stream');
  assert.equal(document.getElementById('chat-log').children.length, 0);
  assert.equal(document.getElementById('chat-input').value, 'Cancel my latest order');

  currentOrders = [{ ...sampleOrder, status: 'cancelled', delivered_at: null }];
  pendingStream.resolve({
    reply: 'Your latest order has been **cancelled**. A full refund was approved.',
    sources: [sampleSource],
    actions: [
      {
        tool: 'cancel_order',
        result: resultBody(true, 'Order 1003 cancelled. Full refund approved.', {
          order_id: 1003,
          refund_id: 21,
          amount: 420,
          refund_status: 'approved',
        }),
      },
    ],
  });
  await firstSubmit;
  await waitFor(
    () =>
      calls.filter((call) => call.url === '/api/orders').length === 2 &&
      document.getElementById('orders-list').textContent.includes('Cancelled'),
    'orders refresh after successful action'
  );

  assert.equal(streamCalls, 1);
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);
  const post = calls.find((call) => call.method === 'POST' && call.url === '/api/chat/stream');
  assert.deepEqual(parseBody(post), {
    conversation_id: 'conv-dupe',
    message: 'Cancel my latest order',
  });
  assert.equal(input.value, '');
  assert.equal(input.disabled, false);
  assert.equal(send.disabled, true);
  assert.equal(statusLine.textContent, 'Reply received.');
  assert.equal(statusLine.getAttribute('data-active'), null);
  for (const button of document.sampleButtons) assert.equal(button.disabled, false);
  const logText = document.getElementById('chat-log').textContent;
  assert.match(logText, /refunds\.md · Cold food/);
  assert.match(logText, /Cancel order/);
  assert.match(logText, /Done/);
  assert.match(logText, /Refund #21/);
  assert.match(logText, /Amount Rs 420/);
  assert.match(logText, /Refund status: Approved/);
  assert.equal(
    document.getElementById('chat-log').children[1].querySelectorAll('strong')[0].textContent,
    'cancelled'
  );
  assert.equal(document.getElementById('chat-log').children.length, 2);
  assert.equal(document.getElementById('orders-list').getAttribute('aria-busy'), 'false');
  assert.equal(document.getElementById('orders-refresh').disabled, false);
});

test('chat draft is preserved on SSE error event and never auto-resubmitted', async () => {
  let streamCalls = 0;
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'draft-retry',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-retry' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([]);
      if (call.url === '/api/chat/conv-retry' && call.method === 'GET') return jsonResponse([]);
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        if (streamCalls === 1) {
          return sseResponse([
            sseFrame('status', { message: 'Checking your request…' }),
            sseFrame('error', { detail: 'Agent unavailable', status: 503, retry_after: 12 }),
          ]);
        }
        return sseResponse([
          sseFrame('result', { reply: 'Which order was cold?', sources: [], actions: [] }),
        ]);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const errorBox = document.getElementById('chat-error');

  await waitFor(() => input.disabled === false && document.getElementById('orders-list').children.length > 0);

  input.value = 'My food arrived cold';
  await form.requestSubmit();

  assert.equal(streamCalls, 1, 'must never auto-resubmit on SSE error');
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);
  assert.equal(input.value, 'My food arrived cold');
  assert.equal(input.disabled, false);
  assert.equal(errorBox.hidden, false);
  assert.match(errorBox.textContent, /Agent unavailable/);
  assert.match(errorBox.textContent, /12 seconds/);
  assert.equal(document.getElementById('chat-log').children.length, 0);
  assert.equal(document.getElementById('chat-status').textContent, 'Message not sent.');
  assert.ok(input.focusCount > 0);

  await form.requestSubmit();
  await waitFor(
    () => streamCalls === 2 && document.getElementById('chat-log').children.length === 2,
    'manual retry succeeds'
  );
  const posts = calls.filter((call) => call.method === 'POST' && call.url === '/api/chat/stream');
  assert.equal(posts.length, 2);
  for (const post of posts) {
    assert.deepEqual(parseBody(post), {
      conversation_id: 'conv-retry',
      message: 'My food arrived cold',
    });
  }
  assert.equal(input.value, '');
  assert.equal(errorBox.hidden, true);
  assert.match(document.getElementById('chat-log').textContent, /Which order was cold\?/);
  assert.equal(document.getElementById('chat-status').textContent, 'Reply received.');
  assert.equal(input.disabled, false);
});

test('ambiguous SSE disconnect recovers committed reply from history without duplicate bubble or resubmit', async () => {
  let historyCalls = 0;
  let streamCalls = 0;
  const committedHistory = [
    {
      id: 10,
      conversation_id: 'conv-recover',
      role: 'user',
      content: 'Cancel my latest order',
      meta_json: {},
      created_at: '2026-12-31T09:00:00Z',
    },
    {
      id: 11,
      conversation_id: 'conv-recover',
      role: 'assistant',
      content: 'Order **#1003** has been cancelled.',
      meta_json: { sources: [sampleSource], actions: [] },
      created_at: '2026-12-31T09:00:05Z',
    },
  ];
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'recover-committed',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-recover' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url === '/api/chat/conv-recover' && call.method === 'GET') {
        historyCalls += 1;
        return jsonResponse(historyCalls === 1 ? [] : committedHistory);
      }
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        // Disconnect mid-stream with no terminal result event.
        return sseResponse([sseFrame('status', { message: 'Checking your order…' })]);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const input = document.getElementById('chat-input');

  await waitFor(() => input.disabled === false);
  input.value = 'Cancel my latest order';
  await document.getElementById('chat-form').requestSubmit();

  await waitFor(
    () =>
      historyCalls === 2 &&
      document.getElementById('chat-log').children.length === 2 &&
      document.getElementById('chat-status').textContent === 'Reply recovered from conversation history.',
    'recovered history render'
  );

  assert.equal(streamCalls, 1, 'must never resubmit POST on ambiguous disconnect');
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);
  assert.equal(input.value, '');
  assert.equal(document.getElementById('chat-error').hidden, true);
  assert.equal(
    calls.filter((call) => call.url === '/api/orders').length,
    2,
    'must refresh orders after recovering a committed turn'
  );
  assert.equal(
    document.getElementById('chat-log').children[1].querySelectorAll('strong')[0].textContent,
    '#1003'
  );
});

test('ambiguous SSE disconnect with unchanged history preserves draft and never resubmits', async () => {
  let historyCalls = 0;
  let streamCalls = 0;
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'recover-unchanged',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-unchanged' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([]);
      if (call.url === '/api/chat/conv-unchanged' && call.method === 'GET') {
        historyCalls += 1;
        return jsonResponse([]);
      }
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return new TypeError('connection dropped');
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const input = document.getElementById('chat-input');

  await waitFor(() => input.disabled === false);
  input.value = 'My coupon did not work';
  await document.getElementById('chat-form').requestSubmit();

  await waitFor(() => historyCalls === 2 && document.getElementById('chat-error').hidden === false);
  assert.equal(streamCalls, 1);
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);
  assert.equal(input.value, 'My coupon did not work');
  assert.match(document.getElementById('chat-error').textContent, /No new reply was saved/);
  assert.equal(document.getElementById('chat-log').children.length, 0);
});

test('ambiguous SSE disconnect holds single-flight gate during delayed history check', async () => {
  let historyCalls = 0;
  let streamCalls = 0;
  const pendingRecoveryHistory = createDeferred();
  const committedHistory = [
    {
      id: 20,
      conversation_id: 'conv-race',
      role: 'user',
      content: 'Yes, cancel my order',
      meta_json: {},
      created_at: '2026-12-31T09:00:00Z',
    },
    {
      id: 21,
      conversation_id: 'conv-race',
      role: 'assistant',
      content: 'Order #1003 has been cancelled.',
      meta_json: { sources: [], actions: [] },
      created_at: '2026-12-31T09:00:02Z',
    },
  ];
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'recover-race',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-race' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url === '/api/chat/conv-race' && call.method === 'GET') {
        historyCalls += 1;
        if (historyCalls === 1) return jsonResponse([]);
        return pendingRecoveryHistory.promise;
      }
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return sseResponse([sseFrame('status', { message: 'Checking your order…' })]);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const send = document.getElementById('chat-send');

  await waitFor(() => input.disabled === false);
  input.value = 'Yes, cancel my order';
  const firstSubmit = form.requestSubmit();

  await waitFor(
    () =>
      historyCalls === 2 &&
      document.getElementById('chat-status').textContent === 'Checking whether your message was saved…',
    'delayed recovery history check in flight'
  );

  // Composer, send button, and samples must stay disabled while recovery resolves.
  assert.equal(input.disabled, true);
  assert.equal(send.disabled, true);
  for (const button of document.sampleButtons) assert.equal(button.disabled, true);
  assert.equal(form.getAttribute('aria-busy'), 'true');

  // Attempt a duplicate resubmit during unresolved history check.
  await form.requestSubmit();
  document.sampleButtons[0].click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(streamCalls, 1, 'must NOT issue a second POST while recovery is in flight');
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);

  pendingRecoveryHistory.resolve(jsonResponse(committedHistory));
  await firstSubmit;

  await waitFor(
    () =>
      document.getElementById('chat-log').children.length === 2 &&
      input.disabled === false &&
      input.value === '',
    'committed recovery completes'
  );
  assert.equal(send.disabled, true);
  assert.equal(document.getElementById('chat-load-error').hidden, true);
  assert.equal(streamCalls, 1);
});

test('ambiguous SSE disconnect with failed history recovery locks composer until reload succeeds', async () => {
  let historyCalls = 0;
  let streamCalls = 0;
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'recover-history-fail',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-rec-fail' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([]);
      if (call.url === '/api/chat/conv-rec-fail' && call.method === 'GET') {
        historyCalls += 1;
        if (historyCalls === 1) return jsonResponse([]);
        if (historyCalls === 2) return detailResponse('History unavailable', 503);
        return jsonResponse([]);
      }
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return sseResponse([': keep-alive\n\n']);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const send = document.getElementById('chat-send');
  const reloadButton = document.getElementById('chat-retry');

  await waitFor(() => input.disabled === false);
  input.value = 'Refund my cold biryani';
  await form.requestSubmit();

  await waitFor(() => historyCalls === 2 && document.getElementById('chat-error').hidden === false);
  assert.equal(streamCalls, 1);
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);
  assert.equal(input.value, 'Refund my cold biryani');
  assert.equal(input.disabled, true);
  assert.equal(send.disabled, true);
  for (const button of document.sampleButtons) assert.equal(button.disabled, true);
  assert.equal(document.getElementById('chat-load-error').hidden, false);
  assert.equal(reloadButton.textContent, 'Reload conversation');
  assert.match(document.getElementById('chat-error').textContent, /Reload the conversation before sending again/);

  // Attempting to submit while locked must not POST.
  await form.requestSubmit();
  assert.equal(streamCalls, 1);

  // Reloading conversation resolves the lock and preserves the draft.
  reloadButton.click();
  await waitFor(
    () =>
      historyCalls === 3 &&
      input.disabled === false &&
      document.getElementById('chat-load-error').hidden === true,
    'reload unlocks composer'
  );
  assert.equal(input.value, 'Refund my cold biryani');
  assert.equal(send.disabled, false);
  assert.equal(document.getElementById('chat-error').hidden, true);
});

test('ambiguous SSE disconnect with partial history locks composer until reload succeeds', async () => {
  let historyCalls = 0;
  let streamCalls = 0;
  const partialHistory = [
    {
      id: 30,
      conversation_id: 'conv-partial',
      role: 'user',
      content: 'Cancel order 1003',
      meta_json: {},
      created_at: '2026-12-31T09:00:00Z',
    },
  ];
  const fullHistory = [
    ...partialHistory,
    {
      id: 31,
      conversation_id: 'conv-partial',
      role: 'assistant',
      content: 'Order #1003 is now cancelled.',
      meta_json: { sources: [], actions: [] },
      created_at: '2026-12-31T09:00:05Z',
    },
  ];
  const page = await loadController({
    script: 'app.js',
    htmlFile: 'index.html',
    caseId: 'recover-partial',
    storage: new MemoryStorage({ 'quickbite.conversation_id': 'conv-partial' }),
    responder: (call) => {
      if (call.url === '/api/orders') return jsonResponse([sampleOrder]);
      if (call.url === '/api/chat/conv-partial' && call.method === 'GET') {
        historyCalls += 1;
        if (historyCalls === 1) return jsonResponse([]);
        if (historyCalls === 2) return jsonResponse(partialHistory);
        return jsonResponse(fullHistory);
      }
      if (call.url === '/api/chat/stream' && call.method === 'POST') {
        streamCalls += 1;
        return sseResponse([sseFrame('status', { message: 'Checking your order…' })]);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const send = document.getElementById('chat-send');
  const reloadButton = document.getElementById('chat-retry');

  await waitFor(() => input.disabled === false);
  input.value = 'Cancel order 1003';
  await form.requestSubmit();

  await waitFor(
    () =>
      historyCalls === 2 &&
      document.getElementById('chat-status').textContent === 'Reply did not finish.',
    'partial history lock'
  );
  assert.equal(streamCalls, 1);
  assert.equal(calls.filter((call) => call.url === '/api/chat').length, 0);
  assert.equal(input.disabled, true);
  assert.equal(send.disabled, true);
  assert.equal(document.getElementById('chat-load-error').hidden, false);
  assert.equal(reloadButton.textContent, 'Reload conversation');
  assert.equal(document.getElementById('chat-log').children.length, 1);

  await form.requestSubmit();
  assert.equal(streamCalls, 1, 'must NOT allow resubmit on partial history');

  reloadButton.click();
  await waitFor(
    () =>
      historyCalls === 3 &&
      document.getElementById('chat-log').children.length === 2 &&
      input.disabled === false,
    'reload restores full conversation and unlocks composer'
  );
  assert.equal(document.getElementById('chat-load-error').hidden, true);
});

for (const includeMatchingTurn of [false, true]) {
  test(`ambiguous recovery preserves draft and locks sends for ${includeMatchingTurn ? 'concurrent' : 'unrelated'} history`, async () => {
    const conversationId = `conv-attribution-${includeMatchingTurn}`;
    const sentMessage = 'Cancel order 1003';
    const rows = [
      ...(includeMatchingTurn ? [['user', sentMessage], ['assistant', 'Please confirm.']] : []),
      ['user', 'Explain delivery fees'],
      ['assistant', 'The delivery fee is Rs 40.'],
    ];
    const changedHistory = rows.map(([role, content], index) => ({
      id: 100 + index, conversation_id: conversationId, role, content,
      meta_json: {}, created_at: '2026-12-31T09:00:00Z',
    }));
    let historyCalls = 0;
    let streamCalls = 0;
    const page = await loadController({
      script: 'app.js', htmlFile: 'index.html', caseId: conversationId,
      storage: new MemoryStorage({ 'quickbite.conversation_id': conversationId }),
      responder: (call) => {
        if (call.url === '/api/orders') return jsonResponse([]);
        if (call.url === `/api/chat/${conversationId}` && call.method === 'GET') {
          historyCalls += 1;
          return jsonResponse(historyCalls === 1 ? [] : changedHistory);
        }
        if (call.url === '/api/chat/stream' && call.method === 'POST') {
          streamCalls += 1;
          return sseResponse([sseFrame('status', { message: 'Checking your order…' })]);
        }
        return detailResponse('Unexpected route', 404);
      },
    });
    const { document } = page;
    const input = document.getElementById('chat-input');
    const form = document.getElementById('chat-form');
    await waitFor(() => input.disabled === false);
    input.value = sentMessage;
    await form.requestSubmit();
    assert.equal(input.value, sentMessage);
    assert.equal(input.disabled, true);
    assert.equal(document.getElementById('chat-send').disabled, true);
    assert.match(document.getElementById('chat-error').textContent, /could not match a reply/);
    assert.equal(document.getElementById('chat-load-error').hidden, false);
    await form.requestSubmit();
    await document.sampleButtons[0].click();
    assert.equal(streamCalls, 1, 'uncertain attribution must not allow another POST');
    await document.getElementById('chat-retry').click();
    await waitFor(() => historyCalls === 3 && input.disabled === false);
    assert.equal(input.value, sentMessage, 'an explicit reload must preserve the draft too');
    assert.equal(streamCalls, 1);
  });
}

test('admin approve disables controls while pending, sends payload and refreshes both lists', async () => {
  let refunds = [sampleRefund];
  let tickets = [sampleTicket];
  let postCalls = 0;
  const pendingPost = createDeferred();
  const page = await loadController({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-approve',
    responder: (call) => {
      if (call.url === '/api/admin/refunds' && call.method === 'GET') {
        return jsonResponse(refunds);
      }
      if (call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET') {
        return jsonResponse(tickets);
      }
      if (call.url === '/api/admin/refunds/12' && call.method === 'POST') {
        postCalls += 1;
        return pendingPost.promise;
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const refundsList = document.getElementById('refunds-list');
  const feedback = document.getElementById('admin-feedback');
  const adminError = document.getElementById('admin-error');
  const refreshLists = document.getElementById('refresh-lists');

  await waitFor(
    () =>
      refundsList.querySelectorAll('button').length === 2 &&
      document.getElementById('tickets-list').textContent.includes('Ticket #4'),
    'initial admin lists'
  );
  const [approveButton, rejectButton] = refundsList.querySelectorAll('button');
  assert.equal(approveButton.textContent, 'Approve');
  assert.equal(rejectButton.textContent, 'Reject');
  assert.equal(approveButton.disabled, false);
  assert.equal(rejectButton.disabled, false);
  assert.equal(refreshLists.disabled, false);

  approveButton.click();
  await waitFor(
    () =>
      postCalls === 1 &&
      refundsList.getAttribute('aria-busy') === 'true' &&
      approveButton.disabled === true,
    'approval request in flight'
  );
  assert.equal(rejectButton.disabled, true);
  assert.equal(refreshLists.disabled, true);
  assert.match(document.getElementById('refunds-status').textContent, /Approving refund #12/);
  rejectButton.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(postCalls, 1, 'disabled decision buttons must ignore clicks');

  const post = calls.find((call) => call.method === 'POST');
  assert.equal(post.url, '/api/admin/refunds/12');
  assert.deepEqual(parseBody(post), { decision: 'approved' });

  refunds = [];
  pendingPost.resolve(
    jsonResponse(resultBody(true, 'Refund #12 approved.', { refund_id: 12, refund_status: 'approved' }))
  );
  await waitFor(
    () =>
      feedback.hidden === false &&
      feedback.textContent === 'Refund #12 approved.' &&
      refundsList.textContent.includes('No pending refunds') &&
      refreshLists.disabled === false &&
      refundsList.getAttribute('aria-busy') === 'false',
    'approval success and refresh'
  );

  assert.equal(adminError.hidden, true);
  assert.equal(adminError.textContent, '');
  assert.equal(refundsList.querySelectorAll('button').length, 0);
  assert.equal(document.getElementById('refunds-status').textContent, '');
  assert.equal(
    calls.filter((call) => call.url === '/api/admin/refunds' && call.method === 'GET').length,
    2
  );
  assert.equal(
    calls.filter((call) => call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET').length,
    2
  );
});

test('admin reject sends the rejected decision and restores controls after success', async () => {
  const refund = { ...sampleRefund, id: 13, reason: 'wrong' };
  let refunds = [refund];
  let postCalls = 0;
  const pendingPost = createDeferred();
  const page = await loadController({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-reject',
    responder: (call) => {
      if (call.url === '/api/admin/refunds') return jsonResponse(refunds);
      if (call.url.startsWith('/api/admin/support/tickets')) return jsonResponse([]);
      if (call.url === '/api/admin/refunds/13' && call.method === 'POST') {
        postCalls += 1;
        return pendingPost.promise;
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const refundsList = document.getElementById('refunds-list');
  const feedback = document.getElementById('admin-feedback');

  await waitFor(() => refundsList.querySelectorAll('button').length === 2);
  const [approveButton, rejectButton] = refundsList.querySelectorAll('button');
  rejectButton.click();
  await waitFor(() => postCalls === 1 && rejectButton.disabled === true);
  assert.equal(approveButton.disabled, true);
  assert.match(document.getElementById('refunds-status').textContent, /Rejecting refund #13/);

  const post = calls.find((call) => call.method === 'POST');
  assert.equal(post.url, '/api/admin/refunds/13');
  assert.deepEqual(parseBody(post), { decision: 'rejected' });

  refunds = [];
  pendingPost.resolve(
    jsonResponse(resultBody(true, 'Refund #13 rejected.', { refund_id: 13, refund_status: 'rejected' }))
  );
  await waitFor(
    () =>
      feedback.hidden === false &&
      feedback.textContent === 'Refund #13 rejected.' &&
      refundsList.textContent.includes('No pending refunds') &&
      document.getElementById('refresh-lists').disabled === false,
    'rejection success'
  );
  assert.equal(document.getElementById('admin-error').hidden, true);
  assert.equal(refundsList.querySelectorAll('button').length, 0);
});

test('admin stale review reports the conflict, refreshes lists and restores controls', async () => {
  let refunds = [sampleRefund];
  let postCalls = 0;
  const page = await loadController({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-stale',
    responder: (call) => {
      if (call.url === '/api/admin/refunds' && call.method === 'GET') {
        return jsonResponse(refunds);
      }
      if (call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET') {
        return jsonResponse([]);
      }
      if (call.url === '/api/admin/refunds/12' && call.method === 'POST') {
        postCalls += 1;
        refunds = [];
        return detailResponse('Refund has already been reviewed', 409);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const refundsList = document.getElementById('refunds-list');
  const adminError = document.getElementById('admin-error');
  const feedback = document.getElementById('admin-feedback');
  const refreshLists = document.getElementById('refresh-lists');

  await waitFor(() => refundsList.querySelectorAll('button').length === 2);
  refundsList.querySelectorAll('button')[0].click();
  await waitFor(
    () =>
      adminError.hidden === false &&
      adminError.textContent.includes('Could not update refund #12: Refund has already been reviewed') &&
      refundsList.textContent.includes('No pending refunds'),
    'stale review feedback and refresh'
  );

  assert.equal(postCalls, 1);
  assert.equal(feedback.hidden, true);
  assert.equal(feedback.textContent, '');
  assert.match(adminError.textContent, /lists were refreshed/);
  assert.equal(refundsList.querySelectorAll('button').length, 0);
  assert.equal(refreshLists.disabled, false);
  assert.equal(refundsList.getAttribute('aria-busy'), 'false');
  assert.equal(document.getElementById('refunds-status').textContent, '');
  assert.equal(
    calls.filter((call) => call.url === '/api/admin/refunds' && call.method === 'GET').length,
    2
  );
});

test('admin successful decision with failed refresh shows both outcomes and recovers on refresh', async () => {
  let refunds = [sampleRefund];
  let failRefunds = false;
  let postCalls = 0;
  const page = await loadController({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-refresh-failure',
    responder: (call) => {
      if (call.url === '/api/admin/refunds' && call.method === 'GET') {
        if (failRefunds) return detailResponse('Refund service unavailable', 503);
        return jsonResponse(refunds);
      }
      if (call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET') {
        return jsonResponse([sampleTicket]);
      }
      if (call.url === '/api/admin/refunds/12' && call.method === 'POST') {
        postCalls += 1;
        refunds = [];
        failRefunds = true;
        return jsonResponse(resultBody(true, 'Refund #12 approved.', { refund_id: 12 }));
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document, calls } = page;
  const refundsList = document.getElementById('refunds-list');
  const feedback = document.getElementById('admin-feedback');
  const adminError = document.getElementById('admin-error');
  const refundsError = document.getElementById('refunds-error');
  const refreshLists = document.getElementById('refresh-lists');

  await waitFor(
    () =>
      refundsList.querySelectorAll('button').length === 2 &&
      document.getElementById('tickets-list').textContent.includes('Ticket #4')
  );
  refundsList.querySelectorAll('button')[0].click();
  await waitFor(
    () =>
      feedback.hidden === false &&
      feedback.textContent === 'Refund #12 approved.' &&
      adminError.hidden === false &&
      refundsError.hidden === false &&
      refreshLists.disabled === false &&
      refundsList.getAttribute('aria-busy') === 'false',
    'decision success with failed refresh'
  );

  assert.equal(postCalls, 1);
  assert.equal(feedback.textContent, 'Refund #12 approved.');
  assert.doesNotMatch(feedback.textContent, /refreshed|could not/i);
  assert.match(adminError.textContent, /could not be refreshed\. Use Refresh lists to try again\./);
  assert.doesNotMatch(adminError.textContent, /Refund #12 approved/);
  assert.match(
    document.getElementById('refunds-error-message').textContent,
    /Refund service unavailable/
  );
  assert.equal(refundsList.textContent.includes('Refund #12'), false);
  assert.equal(refundsList.querySelectorAll('button').length, 0);
  assert.equal(
    calls.filter((call) => call.url === '/api/admin/refunds' && call.method === 'GET').length,
    2
  );
  assert.equal(
    calls.filter((call) => call.url.startsWith('/api/admin/support/tickets') && call.method === 'GET').length,
    2
  );
  assert.match(document.getElementById('tickets-list').textContent, /Ticket #4/);

  failRefunds = false;
  refreshLists.click();
  await waitFor(
    () =>
      refundsError.hidden === true &&
      refundsList.textContent.includes('No pending refunds') &&
      adminError.hidden === true &&
      feedback.hidden === true &&
      refreshLists.disabled === false,
    'manual refresh recovery'
  );
  assert.equal(refundsList.getAttribute('aria-busy'), 'false');
  assert.equal(
    calls.filter((call) => call.url === '/api/admin/refunds' && call.method === 'GET').length,
    3
  );
});

test('admin support inbox filters, claims, replies, notes, resolves, reopens and survives summary outage', async () => {
  const detailBase = {
    ...sampleTicket,
    origin_conversation_id: 'conv-4',
    legacy_context: false,
    assigned_identity_id: null,
    assigned_at: null,
    assigned_to_me: false,
    order: sampleOrder,
    conversation_messages: [
      { id: 1, role: 'user', content: 'Original message about a missing item', created_at: sampleTicket.created_at },
    ],
    thread: [
      {
        id: 1,
        ticket_id: 4,
        author_type: 'staff',
        author_staff_id: null,
        visibility: 'private',
        body: 'Existing private staff note',
        created_at: sampleTicket.created_at,
      },
    ],
  };
  const closedTicket = {
    ...sampleTicket,
    id: 6,
    status: 'closed',
    summary: 'Closed ticket record',
  };
  let detailState = { ...detailBase };
  let claimConflict = true;
  let summaryFails = false;
  const posts = [];
  const listUrls = [];
  const page = await loadController({
    script: 'admin.js',
    htmlFile: 'admin.html',
    caseId: 'admin-inbox-flow',
    responder: async (call) => {
      const url = call.url;
      if (url === '/api/admin/refunds' && call.method === 'GET') return jsonResponse([]);
      if (url.startsWith('/api/admin/support/tickets?') && call.method === 'GET') {
        listUrls.push(url);
        return jsonResponse(url.includes('status=closed') ? [closedTicket] : [detailState]);
      }
      if (url === '/api/admin/support/tickets/4' && call.method === 'GET') {
        return jsonResponse(detailState);
      }
      if (call.method === 'POST' && url.startsWith('/api/admin/support/tickets/4/')) {
        const action = url.split('/').pop();
        const body = call.rawBody ? JSON.parse(call.rawBody) : null;
        posts.push({ action, body, headers: call.headers });
        if (action === 'claim') {
          if (claimConflict) {
            claimConflict = false;
            return detailResponse('Ticket is already assigned to another staff member.', 409);
          }
          detailState = { ...detailState, assigned_at: sampleTicket.created_at, assigned_to_me: true };
          return jsonResponse(resultBody(true, 'Ticket #4 assigned.'));
        }
        if (action === 'assign') {
          detailState = {
            ...detailState,
            assigned_identity_id: body.identity_id,
            assigned_at: sampleTicket.created_at,
            assigned_to_me: body.identity_id === 2 ? false : detailState.assigned_to_me,
          };
          return jsonResponse(resultBody(true, 'Ticket #4 assigned.'));
        }
        if (action === 'replies' || action === 'notes') {
          const message = {
            id: detailState.thread.length + 1,
            ticket_id: 4,
            author_type: 'staff',
            author_staff_id: null,
            visibility: action === 'notes' ? 'private' : 'public',
            body: body.body,
            created_at: sampleTicket.created_at,
          };
          detailState = { ...detailState, thread: [...detailState.thread, message] };
          return jsonResponse(resultBody(true, action === 'notes' ? 'Private note added.' : 'Public reply added.'));
        }
        if (action === 'resolve') {
          detailState = { ...detailState, status: 'closed' };
          return jsonResponse(resultBody(true, 'Support request resolved.'));
        }
        if (action === 'reopen') {
          detailState = { ...detailState, status: 'open' };
          return jsonResponse(resultBody(true, 'Support request reopened.'));
        }
        if (action === 'summary') {
          if (summaryFails) {
            return detailResponse('Ticket summary is unavailable right now. The inbox is still usable.', 503);
          }
          return jsonResponse({ summary: 'AI summary text', generated: true, label: 'AI-generated summary' });
        }
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const { document } = page;
  const ticketsList = document.getElementById('tickets-list');
  const detail = document.getElementById('ticket-detail');
  const adminError = document.getElementById('admin-error');
  const statusFilter = document.getElementById('ticket-filter-status');
  const assignmentFilter = document.getElementById('ticket-filter-assignment');

  await waitFor(
    () => ticketsList.textContent.includes('Ticket #4') && statusFilter.disabled === false,
    'inbox loaded and filters enabled'
  );
  assert.equal(listUrls[0], '/api/admin/support/tickets?status=open&assignment=all');

  statusFilter.value = 'closed';
  await statusFilter.dispatchEvent({ type: 'change' });
  await waitFor(() => ticketsList.textContent.includes('Closed ticket record'), 'closed filter');
  assert.match(listUrls[listUrls.length - 1], /status=closed/);
  assert.match(ticketsList.textContent, /Resolved/);

  statusFilter.value = 'open';
  await statusFilter.dispatchEvent({ type: 'change' });
  await waitFor(() => ticketsList.textContent.includes('Ticket #4'), 'open filter restored');
  assignmentFilter.value = 'mine';
  await assignmentFilter.dispatchEvent({ type: 'change' });
  await waitFor(() => listUrls.some((url) => url.includes('assignment=mine')), 'mine filter');
  assignmentFilter.value = 'all';
  await assignmentFilter.dispatchEvent({ type: 'change' });
  await waitFor(() => listUrls[listUrls.length - 1].includes('assignment=all') && ticketsList.textContent.includes('Ticket #4'), 'all filter restored');

  await ticketsList.querySelectorAll('button')[0].click();
  await waitFor(
    () => detail.hidden === false && detail.textContent.includes('Original message about a missing item'),
    'ticket detail opened'
  );
  assert.match(detail.textContent, /Spice Route/);
  assert.match(detail.textContent, /Existing private staff note/);
  assert.match(detail.textContent, /Private note \(staff only\)/);
  assert.doesNotMatch(detail.textContent, /Legacy ticket/);

  const findButton = (label) => detail.querySelectorAll('button').find((button) => button.textContent === label);
  const findForm = (className) => detail.querySelectorAll(`.${className}`)[0];

  await findButton('Claim ticket').click();
  await waitFor(() => /already assigned/.test(adminError.textContent), 'claim conflict message');
  assert.match(adminError.textContent, /Ticket is already assigned to another staff member\./);

  await findButton('Claim ticket').click();
  await waitFor(() => detail.textContent.includes('Assigned to you'), 'claimed ticket');

  const assignForm = findForm('ticket-assign');
  assignForm.querySelectorAll('input')[0].value = '2';
  await assignForm.requestSubmit();
  await waitFor(() => posts.some((post) => post.action === 'assign'), 'assign posted');
  await waitFor(() => detail.textContent.includes('Assigned to staff #2'), 'assignment displayed');
  assert.deepEqual(posts.find((post) => post.action === 'assign').body, { identity_id: 2 });

  const publicForm = findForm('ticket-public-reply');
  publicForm.querySelectorAll('textarea')[0].value = 'Public update from staff';
  await publicForm.requestSubmit();
  await waitFor(() => detail.textContent.includes('Public update from staff'), 'public reply displayed');
  assert.match(detail.textContent, /Support team \(public reply\)/);

  const noteForm = findForm('ticket-private-note');
  noteForm.querySelectorAll('textarea')[0].value = 'SECRET internal note';
  await noteForm.requestSubmit();
  await waitFor(() => detail.textContent.includes('SECRET internal note'), 'private note displayed');

  await findButton('Resolve ticket').click();
  await waitFor(() => findButton('Reopen ticket'), 'resolved ticket shows reopen');
  await findButton('Reopen ticket').click();
  await waitFor(() => findButton('Resolve ticket'), 'reopened ticket shows resolve');
  assert.ok(posts.some((post) => post.action === 'resolve'));
  assert.ok(posts.some((post) => post.action === 'reopen'));

  await findButton('Generate AI summary').click();
  await waitFor(
    () => detail.textContent.includes('AI-generated summary') && detail.textContent.includes('AI summary text'),
    'generated summary shown'
  );
  assert.equal(detail.querySelectorAll('textarea').length, 2, 'summary relies on visible labels, not an input');

  summaryFails = true;
  await findButton('Generate AI summary').click();
  await waitFor(() => detail.textContent.includes('Summary unavailable'), 'summary outage shown');
  assert.match(detail.textContent, /The inbox is still usable/);
  assert.match(adminError.textContent, /Ticket summary is unavailable right now/);
  assert.match(ticketsList.textContent, /Ticket #4/);
  assert.equal(statusFilter.disabled, false);

  await findButton('Back to inbox').click();
  assert.equal(detail.hidden, true);

  detailState = { ...detailState, legacy_context: true, conversation_messages: [] };
  await ticketsList.querySelectorAll('button')[0].click();
  await waitFor(
    () => detail.hidden === false && detail.textContent.includes('Legacy ticket: originating conversation context is unavailable.'),
    'legacy label shown'
  );
});

test('admin Load more reaches older tickets beyond the first 100', async () => {
  const first = Array.from({ length: 100 }, (_, i) => ({ ...sampleTicket, id: 107 - i }));
  const older = Array.from({ length: 7 }, (_, i) => ({ ...sampleTicket, id: 7 - i }));
  const page = await loadController({
    script: 'admin.js', htmlFile: 'admin.html', caseId: 'inbox-pagination',
    responder: call => {
      if (call.url === '/api/admin/refunds') return jsonResponse([]);
      if (call.url.startsWith('/api/admin/support/tickets?')) {
        return jsonResponse(call.url.includes('before_id=8') ? older : first);
      }
      return detailResponse('Unexpected route', 404);
    },
  });
  const list = page.document.getElementById('tickets-list');
  const more = page.document.getElementById('tickets-more');
  await waitFor(() => !more.hidden && !more.disabled);
  assert.equal(list.querySelectorAll('button').length, 100);
  await more.click();
  await waitFor(() => list.querySelectorAll('button').length === 107);
  assert.ok(list.querySelectorAll('button').some(button => button.textContent === 'Open ticket #1'));
  assert.equal(more.hidden, true);
});
