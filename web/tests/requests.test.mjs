import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import { ApiError, createApi, parseRequestDetail, parseRequestPage } from '../api.js';
import { createRequestsUi, requestHref } from './legacy/requests-ui.js';
import { actionView } from '../view-models.js';
import { createDeferred, createFakeDocument, waitFor } from './fake_dom.mjs';

const html = await readFile(new URL('./fixtures/customer-shell.html', import.meta.url), 'utf8');
const refund = { kind: 'refund', id: 4, order_id: 1004, amount: 450, reason: 'wrong',
  status: 'pending', created_at: '2027-01-01T01:00:00Z' };
const ticket = { kind: 'ticket', id: 5, order_id: null, amount: null, reason: '<img onerror=alert(1)>',
  status: 'closed', created_at: '2027-01-01T01:00:00Z' };
const refundDetail = { ...refund, legacy_history: false, events: [
  { id: 1, kind: 'created', status: 'pending', customer_message: 'Recorded <script>', created_at: refund.created_at },
  { id: 2, kind: 'reviewed', status: 'approved', customer_message: 'Team review completed.', created_at: '2027-01-01T02:00:00Z' },
], status: 'approved' };

function setup(api = {}, options = {}) {
  const document = createFakeDocument(html);
  let expired = 0;
  const ui = createRequestsUi(document, { api: {
    async listRequests() { return { items: [refund, ticket], next_cursor: null }; },
    async getRequest() { return refundDetail; },
    ...api,
  }, onSessionExpired: () => { expired += 1; ui.clear(); }, ...options });
  return { document, ui, get expired() { return expired; }, el: (id) => document.getElementById(id) };
}

test('tracking API uses read-only no-store calls, preserves filters, and strips private notes', async () => {
  const calls = [];
  const api = createApi(async (url, options) => {
    calls.push({ url, options });
    return new Response(JSON.stringify(url.includes('/refund/') ? { ...refundDetail,
      private_note: 'SECRET', events: refundDetail.events.map(e => ({ ...e, private_note: 'SECRET' })) } :
      { items: [refund], next_cursor: 'a+/=' }), { status: 200 });
  });
  const page = await api.listRequests({ kind: 'refund', status: 'pending', cursor: 'a+/=' });
  assert.equal(page.items[0].amount, 450);
  const request = await api.getRequest('refund', 4);
  assert.doesNotMatch(JSON.stringify(request), /SECRET|private_note/);
  assert.equal(calls[0].url, '/api/requests?cursor=a%2B%2F%3D&kind=refund&status=pending');
  for (const { options } of calls) { assert.equal(options.method, 'GET'); assert.equal(options.cache, 'no-store'); }
  assert.throws(() => parseRequestPage({ items: [{ ...refund, status: 'closed' }], next_cursor: null }), ApiError);
  assert.throws(() => parseRequestDetail({ ...refundDetail, events: [{}] }), ApiError);
  const ticketDetail = parseRequestDetail({
    ...ticket,
    legacy_history: false,
    status: 'open',
    events: [
      { ...refundDetail.events[0], status: 'open', kind: 'reopened' },
    ],
    replies: [
      { id: 1, author_type: 'staff', body: 'Public reply', created_at: ticket.created_at,
        visibility: 'public', private_note: 'SECRET' },
    ],
  });
  assert.equal(ticketDetail.events[0].kind, 'reopened');
  assert.deepEqual(ticketDetail.replies.map((reply) => reply.body), ['Public reply']);
  assert.doesNotMatch(JSON.stringify(ticketDetail), /SECRET|visibility|private_note/);
  assert.throws(() => parseRequestDetail({
    ...ticket, legacy_history: false, events: [], replies: [{ id: 1, author_type: 'system', body: 'x', created_at: ticket.created_at }],
  }), ApiError);
});

test('customer ticket detail shows only public replies and sends a reply', async () => {
  let replies = [
    { id: 10, author_type: 'staff', body: 'Support public reply', created_at: ticket.created_at },
  ];
  let posted = null;
  const ticketDetail = {
    ...ticket,
    status: 'open',
    legacy_history: false,
    private_note: 'SECRET PRIVATE NOTE',
    events: [
      { id: 1, kind: 'created', status: 'open', customer_message: 'Support request opened.', created_at: ticket.created_at },
      { id: 2, kind: 'closed', status: 'closed', customer_message: 'Support request resolved.', created_at: ticket.created_at },
      { id: 3, kind: 'reopened', status: 'open', customer_message: 'Support request reopened.', created_at: ticket.created_at },
    ],
  };
  const page = setup({
    async getRequest() { return { ...ticketDetail, replies }; },
    async replyToTicket(id, body) {
      posted = [id, body];
      const reply = { id: 11, author_type: 'customer', body, created_at: ticket.created_at };
      replies = [...replies, reply];
      return reply;
    },
  });
  await page.ui.start();
  await page.ui.navigate('#requests/ticket/5');
  const detail = page.el('request-detail');
  assert.match(detail.textContent, /Support public reply/);
  assert.match(detail.textContent, /Reopened/);
  assert.match(detail.textContent, /Private staff notes are never shown here/);
  assert.doesNotMatch(detail.textContent, /SECRET/);
  const form = detail.querySelectorAll('form')[0];
  const input = form.querySelectorAll('textarea')[0];
  input.value = '  Any update on my ticket?  ';
  await form.requestSubmit();
  await waitFor(() => detail.textContent.includes('Any update on my ticket?'), 'customer reply rendered');
  assert.deepEqual(posted, [5, 'Any update on my ticket?']);
  assert.match(detail.textContent, /Support team.*Support public reply.*You.*Any update on my ticket\?/s);
});

test('customer reply errors are shown without clearing the thread', async () => {
  const page = setup({
    async getRequest() { return { ...ticket, legacy_history: false, events: [], replies: [] }; },
    async replyToTicket() { throw new ApiError('Server error', { status: 500 }); },
  });
  await page.ui.start();
  await page.ui.navigate('#requests/ticket/5');
  const detail = page.el('request-detail');
  const form = detail.querySelectorAll('form')[0];
  form.querySelectorAll('textarea')[0].value = 'Please help';
  await form.requestSubmit();
  await waitFor(() => detail.textContent.includes('Could not send your reply'), 'reply error');
  assert.match(detail.textContent, /No replies yet/);
});

test('cards, timeline and legacy requests render safely and map closed to resolved', async () => {
  let returnedHash = null;
  const page = setup({ async getRequest(kind) { return kind === 'ticket' ?
    { ...ticket, legacy_history: true, events: [] } : refundDetail; } }, { onNavigate(hash) { returnedHash = hash; } });
  await page.ui.start();
  assert.match(page.el('requests-list').textContent, /Rs 450/);
  assert.match(page.el('requests-list').textContent, /Resolved/);
  assert.match(page.el('requests-list').textContent, /<img onerror/);
  assert.equal(page.el('requests-list').querySelectorAll('img').length, 0);
  await page.ui.navigate('#requests/refund/4');
  const detail = page.el('request-detail');
  assert.match(detail.textContent, /Approved.*Rs 450.*Wrong item.*Request history.*Pending.*Recorded <script>.*Approved/s);
  assert.equal(detail.querySelectorAll('.request-detail-grid').length, 1);
  assert.equal(detail.querySelectorAll('.request-history').length, 1);
  assert.equal(detail.querySelectorAll('script').length, 0);
  assert.equal(detail.querySelectorAll('h3')[0].focusCount, 1);
  assert.equal(detail.querySelectorAll('time')[1].getAttribute('datetime'), refund.created_at);
  await page.ui.navigate('#requests/ticket/5');
  assert.match(detail.textContent, /Resolved.*Limited history.*No recorded events/s);
  await page.el('requests-back').click();
  assert.equal(returnedHash, '#requests');
  assert.equal(detail.hidden, true);
  assert.equal(page.el('requests-title').focusCount, 1);
  assert.equal(page.el('requests-list').hidden, false);
});

test('pagination appends in order, preserves focus and filters restart the list', async () => {
  const calls = [];
  const page = setup({ async listRequests(options) {
    calls.push(options);
    return options.cursor ? { items: [ticket], next_cursor: null } :
      { items: [refund], next_cursor: 'cursor-1' };
  } });
  await page.ui.start();
  assert.equal(page.el('requests-more').hidden, false);
  await page.el('requests-more').click();
  await waitFor(() => page.el('requests-list').children.length === 2);
  assert.equal(calls[1].cursor, 'cursor-1');
  assert.equal(page.el('requests-more').hidden, true);
  assert.equal(page.el('requests-list').querySelectorAll('a')[1].focusCount, 1);
  page.el('requests-kind').value = 'ticket';
  page.el('requests-filter-status').value = 'closed';
  await page.el('requests-kind').dispatchEvent({ type: 'change' });
  await waitFor(() => calls.length === 3);
  assert.deepEqual(calls[2], { cursor: null, kind: 'ticket', status: 'closed' });
});

test('empty and error states recover, and late replies cannot restore data after sign-out', async () => {
  const deferred = createDeferred();
  let attempt = 0;
  const page = setup({ async listRequests() {
    attempt += 1;
    if (attempt === 1) throw new Error('offline');
    if (attempt === 2) return { items: [], next_cursor: null };
    return deferred.promise;
  } });
  await page.ui.start();
  assert.equal(page.el('requests-error').hidden, false);
  await page.el('requests-retry').click();
  await waitFor(() => page.el('requests-list').textContent.includes('No requests'));
  const pending = page.ui.refresh();
  page.ui.clear();
  deferred.resolve({ items: [refund], next_cursor: null });
  await pending;
  assert.equal(page.el('requests-list').textContent, '');
  assert.equal(page.el('requests-kind').disabled, true);
  assert.equal(page.el('requests-status').textContent, 'Sign in to see your requests.');
});

test('detail races, 404, retry and expired sessions show no stale request', async () => {
  const pending = createDeferred();
  let failure = false;
  const page = setup({ async getRequest(kind, id) {
    if (id === 1) return pending.promise;
    if (id === 3) throw new ApiError('Unauthorized', { status: 401 });
    if (id === 2 && !failure) { failure = true; throw new ApiError('Missing', { status: 404 }); }
    return refundDetail;
  } });
  await page.ui.start('#requests/refund/2');
  assert.match(page.el('requests-error').textContent, /unavailable/);
  await page.el('requests-retry').click();
  await waitFor(() => page.el('request-detail').textContent.includes('Approved'));
  const earlier = page.ui.navigate('#requests/refund/1');
  await page.ui.navigate('#requests/refund/4');
  pending.resolve({ ...refundDetail, reason: 'OLD STALE' });
  await earlier;
  assert.doesNotMatch(page.el('request-detail').textContent, /OLD STALE/);
  await page.ui.navigate('#requests/refund/3');
  assert.equal(page.expired, 1);
  assert.equal(page.el('request-detail').textContent, '');
});

test('committed chat/handoff actions link to requests including after history reload', () => {
  const action = actionView({ tool: 'request_refund', result: { ok: false, message: 'Handoff',
    data: { handoff: true, ticket_id: 5 } } });
  assert.deepEqual(action.requests, [{ kind: 'ticket', id: 5 }]);
  assert.equal(requestHref(action.requests[0].kind, action.requests[0].id), '#requests/ticket/5');
  assert.deepEqual(actionView({ tool: 'cancel_order', result: { ok: true, data: { refund_id: 4 } } }).requests,
    [{ kind: 'refund', id: 4 }]);
  assert.match(html, /Refund records are simulated, not bank payments/);
  assert.match(html, /<label for="requests-kind">/);
});


test('filtering from details updates the route so the same request can reopen', async () => {
  let hash = '#requests/refund/4';
  const page = setup({}, { onNavigate(next) { hash = next; } });
  await page.ui.start(hash);
  page.el('requests-kind').value = 'refund';
  await page.el('requests-kind').dispatchEvent({ type: 'change' });
  assert.equal(hash, '#requests');
  assert.equal(page.el('request-detail').hidden, true);
  const sameRequest = requestHref('refund', 4);
  assert.notEqual(sameRequest, hash);
  hash = sameRequest;
  await page.ui.navigate(hash);
  assert.equal(page.el('request-detail').hidden, false);
  assert.match(page.el('request-detail').textContent, /Refund #4/);
});

test('slow initial list cannot override newer routes or a new account lifecycle', async () => {
  const delayed = createDeferred();
  const detailCalls = [];
  let calls = 0;
  const page = setup({
    async listRequests() {
      calls += 1;
      return calls === 1 ? delayed.promise : { items: [], next_cursor: null };
    },
    async getRequest(kind, id) { detailCalls.push(id); return { ...refundDetail, id }; },
  });
  const initial = page.ui.start('#requests/refund/1');
  await page.ui.navigate('#requests/refund/2');
  delayed.resolve({ items: [refund], next_cursor: null });
  await initial;
  assert.deepEqual(detailCalls, [1, 2]);
  assert.match(page.el('request-detail').textContent, /Refund #2/);

  const oldList = createDeferred();
  const isolated = setup({ async listRequests() {
    return oldList.promise;
  }, async getRequest(kind, id) { detailCalls.push(id); return { ...refundDetail, id }; } });
  const oldStart = isolated.ui.start('#requests/refund/3');
  isolated.ui.clear();
  const newStart = isolated.ui.start('#requests');
  oldList.resolve({ items: [], next_cursor: null });
  await Promise.all([oldStart, newStart]);
  assert.deepEqual(detailCalls, [1, 2, 3]);
  assert.equal(isolated.el('request-detail').hidden, true);
});

test('startup list errors survive #requests navigation and retry remains available', async () => {
  let attempt = 0;
  const page = setup({ async listRequests() {
    if (++attempt === 1) throw new ApiError('Unavailable', { status: 503 });
    return { items: [refund], next_cursor: null };
  } });
  await page.ui.start('#requests');
  assert.equal(page.el('requests-error').hidden, false);
  assert.equal(page.el('requests-retry').hidden, false);
  await page.el('requests-retry').click();
  await waitFor(() => page.el('requests-list').textContent.includes('Refund #4'));
  assert.equal(page.el('requests-error').hidden, true);
});

test('background list failure cannot replace the visible detail retry', async () => {
  const listing = createDeferred();
  let detailCalls = 0;
  let listCalls = 0;
  const page = setup({
    async listRequests() { listCalls += 1; return listing.promise; },
    async getRequest() {
      if (++detailCalls === 1) throw new ApiError('Missing', { status: 404 });
      return refundDetail;
    },
  });
  const start = page.ui.start('#requests/refund/4');
  await waitFor(() => page.el('requests-error').textContent.includes('unavailable'));
  listing.reject(new ApiError('Unavailable', { status: 503 }));
  await start;
  assert.match(page.el('requests-error').textContent, /This request is unavailable/);
  await page.el('requests-retry').click();
  await waitFor(() => page.el('request-detail').textContent.includes('Approved'));
  assert.equal(detailCalls, 2);
  assert.equal(listCalls, 1);
  await page.ui.navigate('#requests');
  assert.equal(page.el('requests-error').hidden, false);
});

test('Back to an empty or other fragment cancels pending detail without moving focus', async () => {
  for (const hash of ['', '#main']) {
    const delayed = createDeferred();
    const page = setup({ async getRequest() { return delayed.promise; } });
    await page.ui.start();
    const opening = page.ui.navigate('#requests/refund/4');
    await page.ui.navigate(hash);
    delayed.resolve(refundDetail);
    await opening;
    assert.equal(page.el('request-detail').hidden, true);
    assert.equal(page.el('request-detail').textContent, '');
    assert.equal(page.el('requests-title').focusCount, 0);
  }
});

test('direct details load and receive focus before a slow list completes', async () => {
  const listing = createDeferred();
  const page = setup({ async listRequests() { return listing.promise; } });
  const starting = page.ui.start('#requests/refund/4');
  await waitFor(() => page.el('request-detail').textContent.includes('Approved'));
  assert.equal(page.el('request-detail').querySelectorAll('h3')[0].focusCount, 1);
  listing.resolve({ items: [], next_cursor: null });
  await starting;
});

test('stale tracking 401 cannot clear a newly bootstrapped CSRF token', async () => {
  const stale = createDeferred();
  let token = 'old-csrf';
  let logoutToken;
  const api = createApi(async (url, options) => {
    if (url === '/api/auth/me') return new Response(JSON.stringify({
      authenticated: true, local_demo: false, role: 'customer',
      customer: { id: 1, name: 'Customer' }, csrf_token: token,
      login_url: '/auth/login', auth_configured: true,
    }));
    if (url === '/api/requests') return stale.promise;
    if (url === '/api/auth/logout') {
      logoutToken = options.headers['X-CSRF-Token'];
      return new Response(JSON.stringify({ ok: true }));
    }
    throw new Error(`Unexpected ${url}`);
  });
  await api.getMe();
  const oldRead = api.listRequests();
  const rejection = assert.rejects(oldRead, error => error.status === 401);
  api.clearAuth();
  token = 'new-csrf';
  await api.getMe();
  stale.resolve(new Response(JSON.stringify({ detail: 'Expired' }), { status: 401 }));
  await rejection;
  await api.logout();
  assert.equal(logoutToken, 'new-csrf');
});

test('tracking GETs carry the bootstrapped session token', async () => {
  const calls = [];
  const api = createApi(async (url, options) => {
    calls.push({ url, options });
    const body = url === '/api/auth/me' ? {
      authenticated: true, local_demo: false, role: 'customer', customer: { id: 1, name: 'A' },
      csrf_token: 'session-a', login_url: '/auth/login', auth_configured: true,
    } : url.includes('/refund/') ? refundDetail : { items: [], next_cursor: null };
    return new Response(JSON.stringify(body));
  });
  await api.getMe();
  await api.listRequests();
  await api.getRequest('refund', 4);
  for (const { options } of calls.slice(1)) assert.equal(options.headers['X-CSRF-Token'], 'session-a');
});

test('refresh preserves pending detail navigation focus and filter hash preserves select focus', async () => {
  const first = createDeferred();
  const second = createDeferred();
  let detailCalls = 0;
  const page = setup({ async getRequest() { return ++detailCalls === 1 ? first.promise : second.promise; } });
  await page.ui.start();
  const opening = page.ui.navigate('#requests/refund/4');
  const refreshing = page.ui.refresh();
  second.resolve(refundDetail);
  await refreshing;
  assert.equal(page.el('request-detail').querySelectorAll('h3')[0].focusCount, 1);
  first.resolve(refundDetail);
  await opening;
  page.el('requests-kind').value = 'refund';
  await page.el('requests-kind').dispatchEvent({ type: 'change' });
  await page.ui.navigate('#requests');
  assert.equal(page.el('requests-title').focusCount, 0);
});

test('current-session 401 clears cached requests even after Back supersedes detail', async () => {
  const late = createDeferred();
  const page = setup({ async getRequest() { return late.promise; } });
  await page.ui.start();
  const opening = page.ui.navigate('#requests/refund/4');
  await page.ui.navigate('');
  late.reject(new ApiError('Expired', { status: 401 }));
  await opening;
  assert.equal(page.expired, 1);
  assert.equal(page.el('requests-list').textContent, '');
});


test('incompatible status is cleared when changing request type', async () => {
  const calls = [];
  const page = setup({ async listRequests(options) {
    calls.push(options);
    return { items: [], next_cursor: null };
  } });
  await page.ui.start();
  page.el('requests-filter-status').value = 'open';
  page.el('requests-kind').value = 'refund';
  await page.el('requests-kind').dispatchEvent({ type: 'change' });
  await waitFor(() => calls.length === 2);
  assert.equal(page.el('requests-filter-status').value, '');
  assert.deepEqual(calls[1], { cursor: null, kind: 'refund', status: null });
});

test('late customer reply cannot erase a draft after reopening the same request', async () => {
  const pending = createDeferred();
  let reads = 0;
  const page = setup({
    async getRequest() { reads += 1; return { ...ticket, legacy_history: true, events: [], replies: [] }; },
    async replyToTicket() { return pending.promise; },
  });
  await page.ui.start();
  await page.ui.navigate('#requests/ticket/5');
  const oldForm = page.el('request-detail').querySelectorAll('form')[0];
  oldForm.querySelectorAll('textarea')[0].value = 'old reply';
  const posting = oldForm.dispatchEvent({ type: 'submit' });
  await page.ui.navigate('#requests');
  await page.ui.navigate('#requests/ticket/5');
  const newer = page.el('request-detail').querySelectorAll('textarea')[0];
  newer.value = 'new draft';
  const before = reads;
  pending.resolve({ ok: true });
  await posting;
  assert.equal(reads, before);
  assert.equal(page.el('request-detail').querySelectorAll('textarea')[0].value, 'new draft');
});

test('customer reply is single-flight across refresh and locks input until settled', async () => {
  const pending = createDeferred();
  let posts = 0;
  const page = setup({
    async getRequest() { return { ...ticket, legacy_history: false, events: [], replies: [] }; },
    async replyToTicket() { posts += 1; return pending.promise; },
  });
  await page.ui.start('#requests/ticket/5');
  const form = () => page.el('request-detail').querySelectorAll('form')[0];
  const input = () => form().querySelectorAll('textarea')[0];
  input().value = 'one reply';
  const posting = form().dispatchEvent({ type: 'submit' });
  assert.equal(input().disabled, true);
  await page.ui.refresh();
  assert.equal(input().disabled, true);
  assert.equal(form().querySelectorAll('button')[0].disabled, true);
  await form().dispatchEvent({ type: 'submit' });
  assert.equal(posts, 1);
  pending.resolve({ ok: true });
  await posting;
  assert.equal(input().disabled, false);
  assert.equal(input().value, '');
});

test('session recovery restores a reply only for its customer and ticket', async () => {
  const page = setup({ getRequest: async (_kind, id) => ({ ...ticket, id, legacy_history: false, events: [], replies: [] }) });
  const draft = () => page.el('request-detail').querySelectorAll('textarea')[0];
  await page.ui.start('#requests/ticket/5', 1);
  draft().value = 'Unsent private reply';
  page.ui.clear({ preserveDraft: true });
  assert.equal(draft(), undefined);
  page.ui.clear({ preserveDraft: true });
  await page.ui.start('#requests/ticket/6', 1);
  assert.equal(draft().value || '', '');
  await page.ui.navigate('#requests/ticket/5');
  assert.equal(draft().value, 'Unsent private reply');
  page.ui.clear({ preserveDraft: true });
  await page.ui.start('#requests/ticket/5', 2);
  assert.equal(draft().value || '', '');
  page.ui.clear({ preserveDraft: true });
  await page.ui.start('#requests/ticket/5', 1);
  assert.equal(draft().value || '', '');
  draft().value = 'Explicitly signed out';
  page.ui.clear();
  await page.ui.start('#requests/ticket/5', 1);
  assert.equal(draft().value || '', '');
});
