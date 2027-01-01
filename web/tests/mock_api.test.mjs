import assert from 'node:assert/strict';
import { readFile, readdir } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { ApiError, createApi } from '../api.js';
import {
  createSingleFlight,
  getOrCreateConversationId,
  isValidConversationId,
  reconcileRecoveredHistory,
  submitRefundDecision,
} from '../core.js';
import { createEl, replaceChildren } from '../dom.js';
import { actionView, formatDateTime, formatRs, messageView, orderStatusLabel, sanitizeStatusMessage } from '../view-models.js';
import { FakeDocument } from './fake_dom.mjs';

const webRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function mockFetch(responder) {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({ url, options });
    const result = await responder(url, options);
    if (result instanceof Error) throw result;
    return result;
  };
  fetchImpl.calls = calls;
  return fetchImpl;
}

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

const sampleSource = {
  source: 'refunds.md',
  section: 'Cold food',
  content: 'Cold food gets a flat Rs 50 refund.',
  score: 0.87,
};

const sampleAction = {
  tool: 'request_refund',
  result: {
    ok: true,
    message: 'Refund request created and pending review.',
    data: { order_id: 1004, refund_id: 12, amount: 180, refund_status: 'pending' },
  },
};

const sampleMessage = {
  id: 2,
  conversation_id: 'conv-1',
  role: 'assistant',
  content: 'Your refund is pending review.',
  meta_json: { sources: [sampleSource], actions: [sampleAction], pending_action: null },
  created_at: '2026-12-31T09:01:00Z',
};

const sampleRefund = {
  id: 12,
  order_id: 1003,
  amount: 450,
  reason: 'wrong',
  status: 'pending',
  created_at: '2026-12-31T09:02:00Z',
};

const sampleTicket = {
  id: 4,
  customer_id: 1,
  order_id: 1003,
  summary: 'Customer asked for a human.',
  status: 'open',
  created_at: '2026-12-31T09:03:00Z',
};

const sampleResult = {
  ok: true,
  message: 'Refund #12 approved.',
  data: { refund_id: 12, refund_status: 'approved' },
};

test('listOrders parses valid orders and calls the exact endpoint', async () => {
  const fetchImpl = mockFetch(() => jsonResponse([sampleOrder]));
  const api = createApi(fetchImpl);

  const orders = await api.listOrders();

  assert.deepEqual(orders, [sampleOrder]);
  assert.equal(fetchImpl.calls.length, 1);
  assert.equal(fetchImpl.calls[0].url, '/api/orders');
  assert.equal(fetchImpl.calls[0].options.method, 'GET');
  assert.equal(fetchImpl.calls[0].options.headers.Accept, 'application/json');
});

test('listOrders handles empty, HTTP errors, malformed payloads and network failure', async () => {
  const emptyApi = createApi(mockFetch(() => jsonResponse([])));
  assert.deepEqual(await emptyApi.listOrders(), []);

  const errorApi = createApi(mockFetch(() => jsonResponse({ detail: 'Database unavailable' }, 503)));
  await assert.rejects(() => errorApi.listOrders(), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 503);
    assert.equal(error.message, 'Database unavailable');
    return true;
  });

  const nonJsonApi = createApi(
    mockFetch(() => new Response('upstream crashed', { status: 500 }))
  );
  await assert.rejects(() => nonJsonApi.listOrders(), /HTTP 500/);

  const malformedApis = [
    createApi(mockFetch(() => jsonResponse({ orders: [] }))),
    createApi(mockFetch(() => jsonResponse([{ ...sampleOrder, total: 12.5 }]))),
    createApi(mockFetch(() => jsonResponse('not json'))),
  ];
  for (const api of malformedApis) {
    await assert.rejects(() => api.listOrders(), /unexpected response/);
  }

  const networkApi = createApi(mockFetch(() => new TypeError('fetch failed')));
  await assert.rejects(() => networkApi.listOrders(), /Could not reach the server/);
});

test('chat sends the frozen payload and parses reply, sources and actions', async () => {
  const fetchImpl = mockFetch(() =>
    jsonResponse({ reply: 'Refund created.', sources: [sampleSource], actions: [sampleAction] })
  );
  const api = createApi(fetchImpl);

  const response = await api.sendChat('conv-1', 'My food arrived cold');

  assert.equal(response.reply, 'Refund created.');
  assert.deepEqual(response.sources, [sampleSource]);
  assert.deepEqual(response.actions, [sampleAction]);
  assert.equal(fetchImpl.calls[0].url, '/api/chat');
  assert.equal(fetchImpl.calls[0].options.method, 'POST');
  assert.equal(fetchImpl.calls[0].options.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(fetchImpl.calls[0].options.body), {
    conversation_id: 'conv-1',
    message: 'My food arrived cold',
  });
});

test('chat rejects API errors and malformed responses', async () => {
  const errorApi = createApi(mockFetch(() => jsonResponse({ detail: 'Conversation not found' }, 404)));
  await assert.rejects(() => errorApi.sendChat('conv-1', 'Hi'), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 404);
    assert.equal(error.message, 'Conversation not found');
    return true;
  });

  const malformedApis = [
    createApi(mockFetch(() => jsonResponse({ sources: [], actions: [] }))),
    createApi(
      mockFetch(() => jsonResponse({ reply: 'Hi', sources: [{ source: 'a.md' }], actions: [] }))
    ),
    createApi(
      mockFetch(() =>
        jsonResponse({
          reply: 'Hi',
          sources: [],
          actions: [{ tool: 'request_refund', result: { ok: 'yes', message: '', data: {} } }],
        })
      )
    ),
  ];
  for (const api of malformedApis) {
    await assert.rejects(() => api.sendChat('conv-1', 'Hi'), /unexpected response/);
  }
});

test('history handles empty list and restores assistant sources and actions', async () => {
  const emptyFetch = mockFetch(() => jsonResponse([]));
  const emptyApi = createApi(emptyFetch);
  assert.deepEqual(await emptyApi.getHistory('conv-1'), []);
  assert.equal(emptyFetch.calls[0].url, '/api/chat/conv-1');
  assert.equal(emptyFetch.calls[0].options.method, 'GET');

  const userMessage = {
    id: 1,
    conversation_id: 'conv-1',
    role: 'user',
    content: 'My food arrived cold',
    meta_json: {},
    created_at: '2026-12-31T09:00:00Z',
  };
  const historyApi = createApi(mockFetch(() => jsonResponse([userMessage, sampleMessage])));
  const history = await historyApi.getHistory('conv-1');

  assert.equal(history.length, 2);
  assert.deepEqual(history[0].meta_json.sources, []);
  assert.deepEqual(history[0].meta_json.actions, []);
  assert.deepEqual(history[1].meta_json.sources, [sampleSource]);
  assert.deepEqual(history[1].meta_json.actions, [sampleAction]);

  const malformedApis = [
    createApi(mockFetch(() => jsonResponse({ messages: [] }))),
    createApi(mockFetch(() => jsonResponse([{ ...sampleMessage, meta_json: { sources: 'oops' } }]))),
    createApi(mockFetch(() => jsonResponse({ detail: 'Server error' }, 500))),
  ];
  await assert.rejects(() => malformedApis[0].getHistory('conv-1'), /unexpected response/);
  await assert.rejects(() => malformedApis[1].getHistory('conv-1'), /unexpected response/);
  await assert.rejects(() => malformedApis[2].getHistory('conv-1'), /Server error/);
});

test('conversation ID is stable in storage and validates the frozen pattern', () => {
  class MemoryStorage {
    constructor() {
      this.values = new Map();
    }
    getItem(key) {
      return this.values.has(key) ? this.values.get(key) : null;
    }
    setItem(key, value) {
      this.values.set(key, String(value));
    }
  }

  const storage = new MemoryStorage();
  let generated = 0;
  const first = getOrCreateConversationId(storage, () => {
    generated += 1;
    return 'qb-stable-1';
  });
  assert.equal(first, 'qb-stable-1');
  assert.equal(generated, 1);

  const second = getOrCreateConversationId(storage, () => {
    throw new Error('should reuse stored conversation ID');
  });
  assert.equal(second, first);
  assert.ok(isValidConversationId(second));

  // A fresh page load with the same localStorage keeps the same ID.
  const reloaded = getOrCreateConversationId(storage, () => 'qb-other');
  assert.equal(reloaded, first);
  assert.equal(storage.getItem('quickbite.conversation_id'), first);

  storage.setItem('quickbite.conversation_id', 'bad id with spaces!');
  const repaired = getOrCreateConversationId(storage, () => 'qb-repaired');
  assert.equal(repaired, 'qb-repaired');

  const brokenStorage = {
    getItem() {
      throw new Error('denied');
    },
    setItem() {
      throw new Error('denied');
    },
  };
  const fallback = getOrCreateConversationId(brokenStorage);
  assert.ok(isValidConversationId(fallback));
});

test('single-flight guard prevents duplicate submissions and recovers after completion', async () => {
  const gate = createSingleFlight();
  let release;
  let taskRuns = 0;
  const firstTask = () =>
    new Promise((resolve) => {
      taskRuns += 1;
      release = () => resolve('first');
    });

  const first = gate.run(firstTask);
  const duplicate = await gate.run(async () => {
    taskRuns += 1;
    return 'duplicate';
  });
  assert.equal(duplicate.ran, false);
  assert.equal(taskRuns, 1);
  assert.equal(gate.busy, true);

  release();
  assert.deepEqual(await first, { ran: true, value: 'first' });
  assert.equal(gate.busy, false);

  const afterCompletion = await gate.run(async () => {
    taskRuns += 1;
    return 'again';
  });
  assert.deepEqual(afterCompletion, { ran: true, value: 'again' });
  assert.equal(taskRuns, 2);

  const failed = await gate.run(async () => {
    throw new Error('network down');
  });
  assert.equal(failed.ran, true);
  assert.equal(failed.error.message, 'network down');
  assert.equal(gate.busy, false);

  const recovered = await gate.run(async () => 'ok');
  assert.deepEqual(recovered, { ran: true, value: 'ok' });
});

test('sources and actions display actual API data without inventing success', () => {
  const view = messageView(sampleMessage);
  assert.equal(view.role, 'assistant');
  assert.equal(view.label, 'QuickBite Assistant');
  assert.equal(view.content, sampleMessage.content);
  assert.deepEqual(view.sources, [
    {
      filename: 'refunds.md',
      heading: 'Cold food',
      content: 'Cold food gets a flat Rs 50 refund.',
    },
  ]);
  assert.equal(view.actions.length, 1);
  assert.equal(view.actions[0].title, 'Refund request');
  assert.equal(view.actions[0].outcome, 'Pending review');
  assert.equal(view.actions[0].tone, 'pending');
  assert.equal(view.actions[0].message, sampleAction.result.message);
  assert.deepEqual(view.actions[0].facts, [
    'Refund #12',
    'Amount Rs 180',
    'Refund status: Pending',
  ]);

  const approved = actionView({
    tool: 'cancel_order',
    result: {
      ok: true,
      message: 'Order cancelled.',
      data: { refund_id: 5, amount: 420, refund_status: 'approved' },
    },
  });
  assert.equal(approved.title, 'Cancel order');
  assert.equal(approved.outcome, 'Done');
  assert.equal(approved.tone, 'success');

  const handoff = actionView({
    tool: 'create_ticket',
    result: {
      ok: false,
      message: 'Order never arrived. A support agent will follow up.',
      data: { order_id: 1004, ticket_id: 9, handoff: true },
    },
  });
  assert.equal(handoff.outcome, 'Sent to a human');
  assert.equal(handoff.tone, 'handoff');
  assert.notEqual(handoff.outcome, 'Done');
  assert.deepEqual(handoff.facts, ['Ticket #9']);

  const failure = actionView({
    tool: 'request_refund',
    result: { ok: false, message: 'Outside the 24 hour window.', data: {} },
  });
  assert.equal(failure.outcome, 'Not completed');
  assert.equal(failure.tone, 'failure');

  const custom = actionView({
    tool: 'custom_tool',
    result: { ok: true, message: 'Custom result.', data: {} },
  });
  assert.equal(custom.title, 'custom_tool');

  assert.equal(formatRs(450), 'Rs 450');
  assert.equal(orderStatusLabel('on_the_way'), 'On the way');
  assert.equal(orderStatusLabel('mystery'), 'mystery');
});

test('XSS payloads stay plain text in view models and DOM construction', () => {
  const hostile = '<img src=x onerror="alert(1)"><script>steal()</script>';
  const hostileMessage = {
    id: 8,
    conversation_id: 'conv-1',
    role: 'assistant',
    content: hostile,
    meta_json: {
      sources: [{ source: hostile, section: `<b>${hostile}</b>`, content: hostile, score: 0.5 }],
      actions: [
        {
          tool: '<i>tool</i>',
          result: {
            ok: false,
            message: hostile,
            data: { refund_id: 7, amount: 10, refund_status: hostile, handoff: true },
          },
        },
      ],
    },
    created_at: '2026-12-31T09:00:00Z',
  };

  const view = messageView(hostileMessage);
  assert.equal(view.content, hostile);
  assert.equal(view.sources[0].filename, hostile);
  assert.equal(view.sources[0].heading, `<b>${hostile}</b>`);
  assert.equal(view.actions[0].message, hostile);
  assert.ok(view.actions[0].facts.includes(`Refund status: ${hostile}`));

  const doc = new FakeDocument();

  const node = createEl(doc, 'p', { className: 'message__body', text: hostile });
  assert.equal(node.textContent, hostile);
  assert.equal(node.children.length, 0);
  assert.equal(node._innerHTMLTouched, false);
  assert.equal(node.tagName, 'P');

  const parent = createEl(doc, 'div', {}, [
    createEl(doc, 'span', { text: hostile }),
    createEl(doc, 'strong', { text: 'safe label' }),
    null,
  ]);
  replaceChildren(doc, parent, [createEl(doc, 'em', { text: view.actions[0].message })]);
  assert.equal(parent.children.length, 1);
  assert.equal(parent.textContent, hostile);
  assert.equal(parent.children[0]._innerHTMLTouched, false);
});

test('browser scripts avoid unsafe HTML injection APIs', async () => {
  const entries = await readdir(webRoot);
  const scripts = entries.filter((name) => name.endsWith('.js'));
  for (const file of scripts) {
    const source = await readFile(path.join(webRoot, file), 'utf8');
    for (const forbidden of ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write']) {
      assert.equal(source.includes(forbidden), false, `${file} must not use ${forbidden}`);
    }
  }
});

test('admin lists parse pending refunds and open tickets', async () => {
  const fetchImpl = mockFetch((url) => {
    if (url === '/api/admin/refunds') {
      return jsonResponse([sampleRefund, { ...sampleRefund, id: 13, status: 'approved' }]);
    }
    if (url === '/api/admin/tickets') {
      return jsonResponse([sampleTicket, { ...sampleTicket, id: 5, status: 'closed' }]);
    }
    return jsonResponse({ detail: 'Not found' }, 404);
  });
  const api = createApi(fetchImpl);

  const refunds = await api.listPendingRefunds();
  assert.deepEqual(refunds, [sampleRefund]);
  const tickets = await api.listOpenTickets();
  assert.deepEqual(tickets, [sampleTicket]);
  assert.deepEqual(
    fetchImpl.calls.map((call) => call.url),
    ['/api/admin/refunds', '/api/admin/tickets']
  );

  const malformedRefunds = createApi(mockFetch(() => jsonResponse([{ ...sampleRefund, amount: -1 }])));
  await assert.rejects(() => malformedRefunds.listPendingRefunds(), /unexpected response/);
  const malformedTickets = createApi(
    mockFetch(() => jsonResponse([{ ...sampleTicket, order_id: '1003' }]))
  );
  await assert.rejects(() => malformedTickets.listOpenTickets(), /unexpected response/);
  const emptyTickets = createApi(mockFetch(() => jsonResponse({ detail: 'Tickets down' }, 500)));
  await assert.rejects(() => emptyTickets.listOpenTickets(), /Tickets down/);
});

test('staff commands reject invalid IDs before sending and preserve bodyless vs JSON commands', async () => {
  const fetch = mockFetch(() => jsonResponse(sampleResult));
  const api = createApi(fetch);
  for (const id of [0, -1, '7', Number.MAX_SAFE_INTEGER + 1]) {
    for (const method of ['getInboxTicket', 'claimTicket', 'resolveTicket', 'reopenTicket', 'replyTicket', 'noteTicket', 'summarizeTicket']) {
      await assert.rejects(() => api[method](id), /unexpected response/);
    }
    await assert.rejects(() => api.assignTicket(id, 7), /unexpected response/);
    await assert.rejects(() => api.assignTicket(7, id), /unexpected response/);
  }
  assert.equal(fetch.calls.length, 0);
  for (const method of ['claimTicket', 'resolveTicket', 'reopenTicket']) await api[method](7);
  await api.assignTicket(7, 9);
  assert.deepEqual(fetch.calls.map(({ options }) => options.body), [undefined, undefined, undefined, '{"identity_id":9}']);
  assert.ok(fetch.calls.every(({ options }) => options.method === 'POST' && options.cache === 'no-store'));
});

test('admin approve and reject send exact decision payloads', async () => {
  for (const decision of ['approved', 'rejected']) {
    const fetchImpl = mockFetch(() => jsonResponse(sampleResult));
    const api = createApi(fetchImpl, 'http://localhost:8000');

    const result = await api.decideRefund(7, decision);

    assert.deepEqual(result, sampleResult);
    assert.equal(fetchImpl.calls[0].url, 'http://localhost:8000/api/admin/refunds/7');
    assert.equal(fetchImpl.calls[0].options.method, 'POST');
    assert.equal(fetchImpl.calls[0].options.headers.Accept, 'application/json');
    assert.equal(fetchImpl.calls[0].options.headers['Content-Type'], 'application/json');
    assert.equal(fetchImpl.calls[0].options.body, JSON.stringify({ decision }));
    assert.deepEqual(JSON.parse(fetchImpl.calls[0].options.body), { decision });
  }

  const fetchImpl = mockFetch(() => jsonResponse(sampleResult));
  const api = createApi(fetchImpl);
  await assert.rejects(() => api.decideRefund(7, 'maybe'), /approved or rejected/);
  assert.equal(fetchImpl.calls.length, 0);
});

test('admin decision errors check non-2xx responses and malformed results', async () => {
  const conflictApi = createApi(
    mockFetch(() => jsonResponse({ detail: 'Refund has already been reviewed' }, 409))
  );
  await assert.rejects(() => conflictApi.decideRefund(7, 'approved'), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 409);
    assert.equal(error.message, 'Refund has already been reviewed');
    return true;
  });

  const malformedApis = [
    createApi(mockFetch(() => jsonResponse({ ok: true }))),
    createApi(mockFetch(() => jsonResponse({ ok: 'true', message: 'Done', data: {} }))),
    createApi(mockFetch(() => jsonResponse({ ok: true, message: 'Done', data: [] }))),
    createApi(mockFetch(() => new Response('<html>oops</html>', { status: 200 }))),
  ];
  for (const api of malformedApis) {
    await assert.rejects(() => api.decideRefund(7, 'rejected'), /unexpected response/);
  }
});

test('refund decision flow refreshes lists and surfaces server outcomes', async () => {
  let refreshCalls = 0;
  let refreshResult = true;
  const refresh = async () => {
    refreshCalls += 1;
    return refreshResult;
  };

  const success = await submitRefundDecision({
    api: { decideRefund: async () => sampleResult },
    refundId: 7,
    decision: 'approved',
    refresh,
  });
  assert.equal(success.ok, true);
  assert.equal(success.message, 'Refund #12 approved.');
  assert.equal(success.refreshed, true);
  assert.equal(success.refreshFailed, false);
  assert.equal(refreshCalls, 1);

  const rejectedResult = {
    ok: false,
    message: 'Only pending refunds can be reviewed.',
    data: {},
  };
  const failure = await submitRefundDecision({
    api: { decideRefund: async () => rejectedResult },
    refundId: 7,
    decision: 'rejected',
    refresh,
  });
  assert.equal(failure.ok, false);
  assert.equal(failure.message, 'Only pending refunds can be reviewed.');
  assert.equal(failure.refreshed, true);
  assert.equal(refreshCalls, 2);

  let receivedDecision = null;
  const stale = await submitRefundDecision({
    api: {
      decideRefund: async (id, decision) => {
        assert.equal(id, 9);
        receivedDecision = decision;
        throw new ApiError('Refund has already been reviewed', { status: 409 });
      },
    },
    refundId: 9,
    decision: 'rejected',
    refresh,
  });
  assert.equal(receivedDecision, 'rejected');
  assert.equal(stale.ok, false);
  assert.equal(stale.stale, true);
  assert.equal(stale.refreshed, true);
  assert.match(stale.message, /Refund has already been reviewed/);
  assert.match(stale.message, /already been reviewed, and the lists were refreshed/);
  assert.equal(refreshCalls, 3);

  // A refresh reporting false (or undefined) must not be treated as refreshed.
  refreshResult = false;
  const failedRefresh = await submitRefundDecision({
    api: { decideRefund: async () => sampleResult },
    refundId: 7,
    decision: 'approved',
    refresh,
  });
  assert.equal(failedRefresh.ok, true);
  assert.equal(failedRefresh.message, 'Refund #12 approved.');
  assert.equal(failedRefresh.refreshed, false);
  assert.equal(failedRefresh.refreshFailed, true);
  assert.match(failedRefresh.refreshMessage, /could not be refreshed\. Use Refresh lists/);

  const staleFailedRefresh = await submitRefundDecision({
    api: {
      decideRefund: async () => {
        throw new ApiError('Refund has already been reviewed', { status: 409 });
      },
    },
    refundId: 9,
    decision: 'rejected',
    refresh,
  });
  assert.equal(staleFailedRefresh.ok, false);
  assert.equal(staleFailedRefresh.stale, true);
  assert.equal(staleFailedRefresh.refreshed, false);
  assert.equal(staleFailedRefresh.refreshFailed, true);
  assert.doesNotMatch(staleFailedRefresh.message, /lists were refreshed/);
  assert.match(staleFailedRefresh.message, /could not be refreshed\. Use Refresh lists/);

  const throwingRefresh = await submitRefundDecision({
    api: { decideRefund: async () => sampleResult },
    refundId: 7,
    decision: 'approved',
    refresh: async () => {
      throw new Error('offline');
    },
  });
  assert.equal(throwingRefresh.ok, true);
  assert.equal(throwingRefresh.refreshed, false);
  assert.equal(throwingRefresh.refreshFailed, true);

  const undefinedRefresh = await submitRefundDecision({
    api: { decideRefund: async () => sampleResult },
    refundId: 7,
    decision: 'approved',
    refresh: async () => undefined,
  });
  assert.equal(undefinedRefresh.refreshed, false);
  assert.equal(undefinedRefresh.refreshFailed, true);
});

test('status sanitizer hides internal tool and model jargon', () => {
  assert.equal(sanitizeStatusMessage('Checking your orders…'), 'Checking your orders…');
  assert.equal(sanitizeStatusMessage('Calling request_refund tool'), 'Working on your request…');
  assert.equal(sanitizeStatusMessage('Querying pgvector index'), 'Working on your request…');
  assert.equal(sanitizeStatusMessage('Waiting for gemini response'), 'Working on your request…');
  assert.equal(sanitizeStatusMessage('   '), 'Working on your request…');
});

test('reconcileRecoveredHistory classifies unchanged, partial and committed turns', () => {
  assert.deepEqual(reconcileRecoveredHistory([], [], 'Hi'), { status: 'unchanged', newMessages: [] });
  const userMsg = { id: 1, role: 'user', content: 'Hi' };
  const assistantMsg = { id: 2, role: 'assistant', content: 'Hello' };
  assert.equal(reconcileRecoveredHistory([userMsg], [userMsg], 'Hi').status, 'unchanged');
  assert.equal(reconcileRecoveredHistory([userMsg], [], 'Hi').status, 'partial');
  assert.equal(reconcileRecoveredHistory([userMsg, assistantMsg], [], 'Hi').status, 'committed');
});

test('recovery rejects unrelated replies, concurrent turns and changed history prefixes', () => {
  const user = { id: 1, role: 'user', content: 'Cancel order 1003' };
  const assistant = { id: 2, role: 'assistant', content: 'Please confirm.' };
  const unrelated = { id: 3, role: 'user', content: 'Explain delivery fees' };
  const otherReply = { id: 4, role: 'assistant', content: 'The fee is Rs 40.' };
  assert.equal(reconcileRecoveredHistory([unrelated, otherReply], [], user.content).status, 'uncertain');
  assert.equal(reconcileRecoveredHistory([user, assistant, unrelated, otherReply], [], user.content).status, 'uncertain');
  assert.equal(reconcileRecoveredHistory([assistant], [], user.content).status, 'uncertain');
  assert.equal(reconcileRecoveredHistory([], [user, assistant], user.content).status, 'uncertain');
  assert.equal(reconcileRecoveredHistory([unrelated, otherReply], [user, assistant], user.content).status, 'uncertain');
  assert.equal(reconcileRecoveredHistory([{ ...user, id: 9 }, assistant], [user, assistant], user.content).status, 'uncertain');
  // Locally rendered replies have no server IDs yet, but their text and roles must still match.
  assert.equal(reconcileRecoveredHistory([user, assistant, unrelated, otherReply],
    [{ role: user.role, content: user.content }, { role: assistant.role, content: assistant.content }],
    unrelated.content).status, 'committed');
});

test('pages include exact sample questions, local assets and accessible live regions', async () => {
  const entry = await readFile(path.join(webRoot, 'index.html'), 'utf8');
  assert.match(entry, /src="\.\/react\/customer\.jsx"/);
  // This fixture is the pre-migration contract. chat.browser.mjs exercises the production build.
  const indexHtml = await readFile(path.join(webRoot, 'tests/fixtures/customer-shell.html'), 'utf8');
  const adminEntry = await readFile(path.join(webRoot, 'admin.html'), 'utf8');
  assert.match(adminEntry, /src="\.?\/react\/admin\.jsx"/);
  const adminHtml = await readFile(path.join(webRoot, 'tests/fixtures/admin-shell.html'), 'utf8');
  const samples = [
    "Where's my order?",
    'Cancel my latest order',
    'I got the wrong item',
    'My food arrived cold',
    'Why was I charged a delivery fee?',
    "My coupon didn't work",
  ];
  for (const sample of samples) {
    assert.ok(indexHtml.includes(`>${sample}</button>`) || indexHtml.includes(`data-sample-question="${sample}"`), `missing sample: ${sample}`);
  }
  assert.equal((indexHtml.match(/data-sample-question/g) || []).length, 6);
  assert.match(indexHtml, /<script type="module" src="app\.js"><\/script>/);
  assert.match(indexHtml, /<link rel="stylesheet" href="styles\.css"/);
  assert.match(indexHtml, /aria-live="polite"/);
  assert.match(indexHtml, /role="alert"/);
  assert.match(adminHtml, /<script type="module" src="admin\.js"><\/script>/);
  assert.match(adminHtml, /role="status"/);
  assert.match(adminHtml, /href="index\.html"/);
  for (const html of [indexHtml, adminHtml]) {
    assert.equal(/https?:\/\//.test(html), false, 'pages must use local assets only');
  }
});

test('order and ticket times match the current locale while malformed and missing dates stay safe', () => {
  const expected = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  for (const value of ['2027-01-01T01:00:00Z', '2027-07-01T22:00:00Z']) {
    assert.equal(formatDateTime(value), expected.format(new Date(value)));
  }
  assert.equal(formatDateTime(null), 'Unknown time');
  assert.equal(formatDateTime('invalid'), 'invalid');
});
