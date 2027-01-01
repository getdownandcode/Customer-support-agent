import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiError, consumeChatSseResponse, createApi, createSseParser } from '../api.js';

function sseFrame(event, data) {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

function byteStream(chunks) {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk);
      }
      controller.close();
    },
  });
}

function sseResponse(chunks, { status = 200, contentType = 'text/event-stream; charset=utf-8' } = {}) {
  return new Response(byteStream(chunks), {
    status,
    headers: { 'Content-Type': contentType },
  });
}

function trackedSseResponse(chunks, { contentType = 'text/event-stream' } = {}) {
  const encoder = new TextEncoder();
  const state = { cancelled: false, released: false };
  const items = chunks.map((chunk) =>
    typeof chunk === 'string' ? encoder.encode(chunk) : chunk
  );
  let index = 0;

  return {
    state,
    response: {
      status: 200,
      ok: true,
      headers: new Headers({ 'Content-Type': contentType }),
      body: {
        getReader() {
          return {
            async read() {
              if (index < items.length) {
                return { done: false, value: items[index++] };
              }
              return { done: true, value: undefined };
            },
            async cancel() {
              state.cancelled = true;
            },
            releaseLock() {
              state.released = true;
            },
          };
        },
      },
    },
  };
}

const sampleSource = {
  source: 'refunds.md',
  section: 'Cold food',
  content: 'Cold food gets a flat **Rs 50** refund.',
  score: 0.91,
};

const sampleAction = {
  tool: 'request_refund',
  result: {
    ok: true,
    message: 'Refund request created.',
    data: { order_id: 1004, refund_id: 12, amount: 50, refund_status: 'approved' },
  },
};

const sampleChatResult = {
  reply: '1. **Order #1004** — ₹450 refund approved…',
  sources: [sampleSource],
  actions: [sampleAction],
};

test('streamChat sends exact POST payload and parses status heartbeats and result', async () => {
  const calls = [];
  const statuses = [];
  const api = createApi(async (url, options) => {
    calls.push({ url, options });
    return sseResponse([
      ': keep-alive\n\n',
      sseFrame('status', { message: 'Checking your order…' }),
      ': heartbeat\n\n',
      sseFrame('status', { message: 'Reviewing policy details…' }),
      sseFrame('result', sampleChatResult),
    ]);
  });

  const result = await api.streamChat('conv-sse-1', 'My food arrived cold', {
    onStatus: (msg) => statuses.push(msg),
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/chat/stream');
  assert.equal(calls[0].options.method, 'POST');
  assert.equal(calls[0].options.headers.Accept, 'text/event-stream');
  assert.equal(calls[0].options.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    conversation_id: 'conv-sse-1',
    message: 'My food arrived cold',
  });
  assert.deepEqual(statuses, ['Checking your order…', 'Reviewing policy details…']);
  assert.deepEqual(result, sampleChatResult);
});

test('SSE parser handles multi-byte UTF-8, CRLF and standalone CR split across chunks', async () => {
  const encoder = new TextEncoder();

  // Multiline data lines joined with \n directly on the parser.
  const events = [];
  const parser = createSseParser((evt) => events.push(evt));
  parser.push('\uFEFF: comment\r');
  parser.push('\n\r');
  parser.push('\nevent: status\r');
  parser.push('data: {"message":\r');
  parser.push('data: "OK"}\r\n\r\n');
  parser.finish();
  assert.equal(events.length, 1);
  assert.equal(events[0].event, 'status');
  assert.equal(events[0].data, '{"message":\n"OK"}');
  assert.deepEqual(JSON.parse(events[0].data), { message: 'OK' });

  // End-to-end byte-by-byte stream splitting UTF-8 characters.
  const payload =
    '\uFEFF: keep-alive\r\n\r\n' +
    'event: status\r\ndata: {"message":"Checking… ₹50"}\r\n\r\n' +
    `event: result\r\ndata: ${JSON.stringify(sampleChatResult)}\r\n\r\n`;
  const rawBytes = encoder.encode(payload);
  const tinyChunks = [];
  for (let i = 0; i < rawBytes.length; i += 3) {
    tinyChunks.push(rawBytes.slice(i, i + 3));
  }
  const seenStatuses = [];
  const result = await consumeChatSseResponse(sseResponse(tinyChunks), {
    onStatus: (msg) => seenStatuses.push(msg),
  });
  assert.deepEqual(seenStatuses, ['Checking… ₹50']);
  assert.deepEqual(result, sampleChatResult);
});

test('SSE terminal error event surfaces detail, status and retry_after as non-ambiguous', async () => {
  const api = createApi(async () =>
    sseResponse([
      sseFrame('status', { message: 'Checking your order…' }),
      sseFrame('error', {
        detail: 'Support chat is busy.',
        status: 503,
        retry_after: 15,
      }),
    ])
  );

  await assert.rejects(() => api.streamChat('conv-err', 'Hi'), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.message, 'Support chat is busy.');
    assert.equal(error.status, 503);
    assert.equal(error.retryAfter, 15);
    assert.equal(error.ambiguous, false);
    return true;
  });
});

test('SSE missing terminal, unterminated frame and duplicate terminal are ambiguous errors', async () => {
  const cases = [
    { name: 'empty stream', chunks: [] },
    { name: 'heartbeat only', chunks: [': keep-alive\n\n'] },
    { name: 'status only', chunks: [sseFrame('status', { message: 'Still working…' })] },
    {
      name: 'unterminated result frame',
      chunks: [`event: result\ndata: ${JSON.stringify(sampleChatResult)}`],
    },
    {
      name: 'duplicate result frames',
      chunks: [sseFrame('result', sampleChatResult), sseFrame('result', sampleChatResult)],
    },
    {
      name: 'result followed by error frame',
      chunks: [
        sseFrame('result', sampleChatResult),
        sseFrame('error', { detail: 'late error', status: 500 }),
      ],
    },
    {
      name: 'malformed result JSON',
      chunks: ['event: result\ndata: {not valid json}\n\n'],
    },
    {
      name: 'invalid result schema',
      chunks: [sseFrame('result', { reply: 'hi', sources: 'bad', actions: [] })],
    },
    {
      name: 'invalid status payload',
      chunks: [sseFrame('status', { wrong: 1 })],
    },
  ];

  for (const item of cases) {
    const tracked = trackedSseResponse(item.chunks);
    await assert.rejects(
      () => consumeChatSseResponse(tracked.response),
      (error) => {
        assert.ok(error instanceof ApiError, item.name);
        assert.equal(error.ambiguous, true, `${item.name} must be ambiguous`);
        return true;
      },
      item.name
    );
    assert.equal(tracked.state.released, true, `${item.name} must release reader lock`);
  }
});

test('SSE cancels reader on early protocol error and releases lock', async () => {
  const tracked = trackedSseResponse([
    'event: status\ndata: {"oops":1}\n\n',
    sseFrame('result', sampleChatResult),
  ]);
  await assert.rejects(() => consumeChatSseResponse(tracked.response), /unexpected response/);
  assert.equal(tracked.state.cancelled, true);
  assert.equal(tracked.state.released, true);
});

test('streamChat treats gateway errors as ambiguous but definite client errors as rejected', async () => {
  for (const status of [401, 403, 422, 502, 503, 504]) {
    const api = createApi(async () => new Response(JSON.stringify({ detail: 'Status response' }), {
      status, headers: { 'Content-Type': 'application/json', 'Retry-After': '20' },
    }));
    await assert.rejects(() => api.streamChat('conv-1', 'Hi'), error => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, status);
      assert.equal(error.retryAfter, 20);
      assert.equal(error.ambiguous, [502,503,504].includes(status));
      assert.equal(error.message, 'Status response');
      return true;
    });
  }

  const wrongTypeApi = createApi(async () =>
    new Response(JSON.stringify(sampleChatResult), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  );
  await assert.rejects(() => wrongTypeApi.streamChat('conv-1', 'Hi'), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.ambiguous, true);
    return true;
  });

  const networkApi = createApi(async () => {
    throw new TypeError('network reset');
  });
  await assert.rejects(() => networkApi.streamChat('conv-1', 'Hi'), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.ambiguous, true);
    return true;
  });
});

test('streamChat honors valid committed result even if stream errors after result frame', async () => {
  const encoder = new TextEncoder();
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode(sseFrame('result', sampleChatResult)));
      setTimeout(() => controller.error(new Error('socket dropped')), 0);
    },
  });
  const response = new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  });
  const result = await consumeChatSseResponse(response);
  assert.deepEqual(result, sampleChatResult);
});

test('chat transports send displayed pending ID separately and preserve returned proposal', async () => {
  const requests = [];
  const proposal = { reply: 'Please confirm cancellation of order #1003.', sources: [], actions: [], pending_action_id: 17 };
  const api = createApi(async (url, options) => {
    requests.push(JSON.parse(options.body));
    return url.endsWith('/stream') ? sseResponse([sseFrame('result', proposal)])
      : new Response(JSON.stringify(proposal), { headers: {'Content-Type':'application/json'} });
  });
  assert.equal((await api.sendChat('binding', 'Yes', {pendingActionId: 9})).pending_action_id, 17);
  assert.equal((await api.streamChat('binding', 'No', {pendingActionId: 11})).pending_action_id, 17);
  assert.deepEqual(requests, [
    {conversation_id:'binding', message:'Yes', pending_action_id:9},
    {conversation_id:'binding', message:'No', pending_action_id:11},
  ]);
});

for (const id of [0, -1, true, '2', 1.5, {}]) {
  test('committed stream rejects malformed pending ID ' + JSON.stringify(id), async () => {
    const api = createApi(async () => sseResponse([sseFrame('result', {
      reply:'Confirm?', sources:[], actions:[], pending_action_id:id,
    })]));
    await assert.rejects(() => api.streamChat('binding', 'Cancel order'), error => error.ambiguous === true);
  });
}
