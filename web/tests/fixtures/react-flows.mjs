import assert from 'node:assert/strict';
import { test } from 'node:test';
import { csrf, mountApp, now, ticket, withPage } from './browser.mjs';

const desktop = { width: 1366, height: 768 };
const write = (requests, request) => {
  requests.push({ path: new URL(request.url()).pathname, token: request.headers()['x-csrf-token'],
    body: request.postData() ? request.postDataJSON() : null });
};

test('bundled app opens a notification, records one ticket reply and retains its read state', async () => {
  await withPage(desktop, async page => {
    const writes = [], replies = [{ id: 10, author_type: 'staff', body: 'We checked the coupon.', created_at: now }];
    let readAt = null;
    const alert = { id: 3, kind: 'ticket_reply', request_kind: 'ticket', request_id: ticket.id,
      message: 'Support replied to your ticket.', created_at: now };
    const unexpected = await mountApp(page, { api: {
      'GET /api/notifications': ({ json }) => json({ items: [{ ...alert, read_at: readAt }], unread_count: readAt ? 0 : 1, next_cursor: null }),
      'POST /api/notifications/3/read': ({ json, request }) => {
        write(writes, request); readAt = now; return json({ id: 3, read_at: now, unread_count: 0 });
      },
      'GET /api/requests/ticket/1': ({ json }) => json({ ...ticket, events: [], legacy_history: true, replies,
        private_note: 'PRIVATE_TEST_NOTE_DO_NOT_RENDER' }),
      'POST /api/requests/ticket/1/replies': ({ json, request }) => {
        write(writes, request);
        const reply = { id: 11, author_type: 'customer', body: request.postDataJSON().body, created_at: now };
        replies.push(reply); return json(reply);
      },
    } });
    await page.locator('#notifications-toggle').click();
    const panel = page.locator('#notifications');
    await panel.getByRole('button', { name: 'Mark ticket #1 update as read' }).click();
    await page.locator('#notifications-badge').waitFor({ state: 'hidden' });
    await panel.getByRole('link', { name: 'View ticket #1' }).click();
    const detail = page.locator('#request-detail');
    await detail.getByText(replies[0].body, { exact: true }).waitFor();
    await detail.locator('textarea').fill('Please confirm the coupon expiry.');
    await detail.getByRole('button', { name: 'Send reply' }).click();
    await detail.getByText('Please confirm the coupon expiry.', { exact: true }).waitFor();
    assert.deepEqual(writes, [
      { path: '/api/notifications/3/read', token: csrf, body: null },
      { path: '/api/requests/ticket/1/replies', token: csrf, body: { body: 'Please confirm the coupon expiry.' } },
    ]);
    await page.reload();
    await detail.getByText('Please confirm the coupon expiry.', { exact: true }).waitFor();
    assert.doesNotMatch(await detail.innerText(), /PRIVATE_TEST_NOTE_DO_NOT_RENDER/);
    assert.equal(writes.length, 2, 'reload is read-only');
    assert.deepEqual(unexpected, []);
  });
});

test('bundled orders drawer checks eligibility before one explicit refund confirmation', async () => {
  await withPage(desktop, async page => {
    const writes = [], token = 'x'.repeat(43);
    const unexpected = await mountApp(page, { api: {
      'POST /api/refunds/preview': ({ json, request }) => {
        write(writes, request);
        return json({ order_id: 1004, reason: 'cold', item_ids: [], outcome: 'eligible',
          amount: 50, refund_status: 'approved', message: 'Cold food qualifies for Rs 50.',
          proposal: { token, expires_at: '2099-01-01T00:00:00Z' } });
      },
      'POST /api/refunds/confirm': ({ json, request }) => {
        write(writes, request);
        return json({ proposal_status: 'consumed', replayed: false, result: { ok: true,
          message: 'Refund #9 recorded.', data: { order_id: 1004, refund_id: 9, amount: 50, refund_status: 'approved' } } });
      },
    } });
    await page.getByRole('button', { name: 'Orders', exact: true }).click();
    await page.getByRole('button', { name: /Request a refund for order 1004/i }).click();
    const dialog = page.getByRole('dialog', { name: /refund/i });
    await dialog.getByRole('radio', { name: /cold/i }).check();
    await dialog.getByRole('button', { name: 'Check eligibility', exact: true }).click();
    await dialog.getByText('Cold food qualifies for Rs 50.').waitFor();
    assert.deepEqual(writes, [{ path: '/api/refunds/preview', token: csrf, body: { order_id: 1004, reason: 'cold', item_ids: [] } }]);
    await dialog.getByRole('button', { name: 'Confirm refund request' }).click();
    const track = dialog.getByRole('link', { name: 'Track refund #9' });
    await track.waitFor();
    assert.equal(await track.getAttribute('href'), '#requests/refund/9');
    assert.deepEqual(writes.slice(1), [{ path: '/api/refunds/confirm', token: csrf, body: { proposal_token: token } }]);
    assert.deepEqual(unexpected, []);
  });
});

test('bundled staff inbox opens the selected ticket and adds a private note once', async () => {
  await withPage(desktop, async page => {
    const reads = [], writes = [];
    const thread = [{ id: 1, ticket_id: 8, visibility: 'private', author_type: 'staff', author_staff_id: null,
      body: 'Staff review began.', created_at: now }];
    const row = { id: 8, summary: 'Coupon review requested', status: 'open', customer_id: 1,
      customer_name: 'Synthetic Customer', order_id: null, created_at: now, assigned_at: null,
      assigned_identity_id: null, assigned_to_me: false, origin_conversation_id: null, legacy_context: true };
    const unexpected = await mountApp(page, { path: '/admin', role: 'staff', api: {
      'GET /api/admin/refunds': ({ json }) => json([]),
      'GET /api/admin/support/tickets': ({ json, url }) => { reads.push(url.pathname); return json([row]); },
      'GET /api/admin/support/tickets/8': ({ json, url }) => {
        reads.push(url.pathname); return json({ ...row, order: null, conversation_messages: [],
          thread });
      },
      'POST /api/admin/support/tickets/8/notes': ({ json, request }) => {
        write(writes, request); thread.push({ ...thread[0], id: 2, body: request.postDataJSON().body });
        return json({ ok: true, message: 'Note saved.', data: {} });
      },
    } });
    await page.getByRole('button', { name: 'Open ticket #8' }).click();
    const detail = page.locator('#ticket-detail');
    await detail.getByText('Staff review began.', { exact: true }).waitFor();
    await detail.getByLabel(/private staff note/i).fill('Checking coupon eligibility internally.');
    await detail.getByRole('button', { name: 'Add private note' }).click();
    await detail.getByText('Checking coupon eligibility internally.', { exact: true }).waitFor();
    assert.deepEqual(writes, [{ path: '/api/admin/support/tickets/8/notes', token: csrf,
      body: { body: 'Checking coupon eligibility internally.' } }]);
    await detail.getByRole('button', { name: 'Back to inbox' }).click();
    await detail.getByText('Staff review began.', { exact: true }).waitFor({ state: 'hidden' });
    assert.ok(reads.includes('/api/admin/support/tickets') && reads.includes('/api/admin/support/tickets/8'));
    assert.deepEqual(unexpected, []);
  });
});

test('customer account on the bundled staff page never fetches staff data', async () => {
  await withPage(desktop, async page => {
    const unexpected = await mountApp(page, { path: '/admin', role: 'customer' });
    await page.locator('#auth-panel-title').getByText('Staff access required', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: /open ticket/i }).count(), 0);
    assert.deepEqual(unexpected, []);
  });
});
