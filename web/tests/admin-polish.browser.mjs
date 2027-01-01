import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mountApp, now, withPage } from './fixtures/browser.mjs';

const row = { id: 8, summary: 'Coupon did not work', status: 'open', customer_id: 1,
  customer_name: 'Demo Customer', order_id: null, created_at: now, assigned_at: null,
  assigned_identity_id: null, assigned_to_me: false, origin_conversation_id: null, legacy_context: true };

for (const width of [320, 390, 1440]) {
  test(`staff ticket form remains readable and restores focus at ${width}px`, async () => {
    await withPage({ width, height: 844 }, async page => {
      const unexpected = await mountApp(page, { role: 'staff', path: '/admin', api: {
        'GET /api/admin/refunds': ({ json }) => json([]),
        'GET /api/admin/support/tickets': ({ json, url }) =>
          json(url.searchParams.get('assignment') === 'mine' ? [] : [row]),
        'GET /api/admin/support/tickets/8': ({ json }) =>
          json({ ...row, order: null, conversation_messages: [], thread: [] }),
      } });
      const open = page.getByRole('button', { name: 'Open ticket #8' });
      await open.focus();
      await page.keyboard.press('Enter');
      const title = page.getByRole('heading', { name: 'Ticket #8', exact: true }).last();
      await title.waitFor();
      await page.waitForFunction(() => document.activeElement?.textContent === 'Ticket #8');
      const input = page.getByLabel('Assign to staff ID'), assign = page.getByRole('button', { name: 'Assign', exact: true });
      const fieldBox = await input.boundingBox(), buttonBox = await assign.boundingBox();
      assert.ok(buttonBox.x >= fieldBox.x + fieldBox.width && Math.abs(buttonBox.y - fieldBox.y) < 1);
      assert.ok(buttonBox.width < 120 && buttonBox.height >= 44);
      assert.equal(await input.evaluate(el => getComputedStyle(el).borderColor), 'rgb(129, 144, 162)');

      const publicReply = page.getByLabel('Public reply to customer');
      const privateNote = page.getByLabel('Private staff note (staff only)');
      const send = page.getByRole('button', { name: 'Send public reply' });
      const add = page.getByRole('button', { name: 'Add private note' });
      assert.ok(await send.isDisabled() && await add.isDisabled());
      await publicReply.fill('We are checking this coupon.');
      await privateNote.fill('Verify coupon metadata.');
      assert.ok(await send.isEnabled() && await add.isEnabled());
      assert.ok(await send.evaluate(el => el.classList.contains('button--primary')));
      assert.ok(await add.evaluate(el => el.classList.contains('button--quiet')));
      if (width < 700) {
        for (const button of [send, add, page.getByRole('button', { name: 'Back to inbox' })]) {
          assert.ok((await button.boundingBox()).height >= 44);
        }
      }
      assert.ok(await page.locator('#ticket-detail').evaluate(el => el.scrollWidth <= el.clientWidth));
      if (process.env.QB_ADMIN_POLISH_SCREENSHOTS) {
        await page.locator('#ticket-detail').screenshot({ path: `${process.env.QB_ADMIN_POLISH_SCREENSHOTS}/admin-ticket-${width}.png` });
      }

      const back = page.getByRole('button', { name: 'Back to inbox' });
      await back.focus();
      await page.keyboard.press('Enter');
      assert.equal(await open.evaluate(el => el === document.activeElement), true);

      await page.keyboard.press('Enter');
      await back.waitFor();
      await page.getByLabel('Assignment').selectOption('mine');
      await open.waitFor({ state: 'hidden' });
      await back.press('Enter');
      assert.equal(await page.getByRole('heading', { name: 'Support inbox' }).evaluate(el => el === document.activeElement), true);
      assert.deepEqual(unexpected, []);
    });
  });
}

test('mobile refund and customer reply controls provide a 44px touch target', async () => {
  await withPage({ width: 320, height: 844 }, async page => {
    const request = { kind: 'ticket', id: 1, order_id: null, amount: null,
      reason: 'Coupon issue', status: 'open', created_at: now };
    const unexpected = await mountApp(page, { api: {
      'GET /api/requests/ticket/1': ({ json }) =>
        json({ ...request, legacy_history: false, events: [{ id: 1, kind: 'created',
          status: 'open', customer_message: 'Request opened.', created_at: now }], replies: [] }),
    } });
    await page.getByRole('button', { name: 'Orders', exact: true }).click();
    const refund = page.getByRole('button', { name: 'Request a refund for order 1004' });
    await refund.waitFor();
    assert.ok((await refund.boundingBox()).height >= 44);
    await page.getByRole('button', { name: 'Close orders' }).click();
    await page.getByRole('link', { name: 'View ticket #1' }).click();
    const reply = page.getByRole('button', { name: 'Send reply', exact: true });
    await reply.waitFor();
    assert.ok((await reply.boundingBox()).height >= 44);
    assert.deepEqual(unexpected, []);
  });
});
