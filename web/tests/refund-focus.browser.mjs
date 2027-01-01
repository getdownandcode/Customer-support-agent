import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mountApp, withPage } from './fixtures/browser.mjs';

const viewport = { width: 390, height: 844 };
const token = 'x'.repeat(43);
const preview = eligible => ({
  order_id: 1004, reason: 'cold', item_ids: [], outcome: eligible ? 'eligible' : 'ineligible',
  amount: eligible ? 50 : null, refund_status: eligible ? 'approved' : null,
  message: eligible ? 'Cold food qualifies for Rs 50.' : 'This order is not eligible for a refund.',
  proposal: eligible ? { token, expires_at: '2099-01-01T00:00:00Z' } : null,
});
const dialog = page => page.getByRole('dialog', { name: 'Request a refund' });
const close = page => dialog(page).getByRole('button', { name: 'Close', exact: true });
const check = page => dialog(page).getByRole('button', { name: 'Check eligibility', exact: true });
const focused = locator => locator.evaluate(el => document.activeElement === el);

async function open(page) {
  await page.getByRole('button', { name: 'Orders', exact: true }).click();
  const opener = page.getByRole('button', { name: 'Request a refund for order 1004' });
  await opener.click();
  await dialog(page).getByRole('radio', { name: /cold/i }).check();
  return opener;
}

test('refund dialog keeps keyboard focus during preview, Escape still closes, ineligible result is focused', { timeout: 20000 }, async () => {
  await withPage(viewport, async page => {
    let previews = 0, confirms = 0;
    const arrivals = [Promise.withResolvers(), Promise.withResolvers()];
    const seen = await mountApp(page, { api: {
      'POST /api/refunds/preview': ({ json }) => {
        const arrival = arrivals[previews++];
        return new Promise(resolve => arrival.resolve(() => resolve(json(preview(false)))));
      },
      'POST /api/refunds/confirm': ({ json }) => {
        confirms++;
        return json({ detail: 'No confirmation is expected.' }, 400);
      },
    } });
    const opener = await open(page);
    await check(page).press('Enter');
    const status = dialog(page).getByRole('status');
    await status.getByText('Checking eligibility…', { exact: true }).waitFor();
    assert.ok(await focused(status), 'disabled submit leaves focus on the modal status, not the page');
    await page.keyboard.press('Tab');
    assert.ok(await focused(close(page)), 'Tab remains inside the modal while busy');
    await page.keyboard.press('Escape');
    await dialog(page).waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.activeElement.matches('.order-refund'));
    assert.ok(await focused(opener));
    (await arrivals[0].promise)();

    await opener.click();
    await dialog(page).getByRole('radio', { name: /cold/i }).check();
    await check(page).press('Enter');
    await status.getByText('Checking eligibility…', { exact: true }).waitFor();
    (await arrivals[1].promise)();
    const outcome = dialog(page).getByRole('heading', { name: 'Not eligible' });
    await outcome.waitFor();
    assert.ok(await focused(outcome), 'a result without a confirmation control receives focus');
    assert.equal(await dialog(page).getByRole('button', { name: 'Confirm refund request' }).count(), 0);
    await page.keyboard.press('Escape');
    await dialog(page).waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.activeElement.matches('.order-refund'));
    assert.ok(await focused(opener));
    assert.equal(previews, 2);
    assert.equal(confirms, 0);
    assert.deepEqual(seen, []);
  });
});

test('refund confirmation keeps focus during pending write and reopening cannot replay the write', { timeout: 20000 }, async () => {
  await withPage(viewport, async page => {
    const tokens = [];
    const arrival = Promise.withResolvers();
    const seen = await mountApp(page, { api: {
      'POST /api/refunds/preview': ({ json }) => json(preview(true)),
      'POST /api/refunds/confirm': ({ json, request }) => {
        tokens.push(request.postDataJSON().proposal_token);
        return new Promise(resolve => { arrival.resolve(() => resolve(json({
          proposal_status: 'consumed', replayed: false, result: { ok: true, message: 'Refund #42 recorded.',
            data: { order_id: 1004, refund_id: 42, amount: 50, refund_status: 'approved' } },
        }))); });
      },
    } });
    const opener = await open(page);
    await check(page).press('Enter');
    const confirm = dialog(page).getByRole('button', { name: 'Confirm refund request' });
    await confirm.waitFor();
    assert.ok(await focused(confirm));
    assert.deepEqual(tokens, [], 'preview never sends a confirmation');
    await confirm.press('Enter');
    const status = dialog(page).getByRole('status');
    await status.getByText('Confirming your request…', { exact: true }).waitFor();
    assert.ok(await focused(status));
    const resolveConfirmation = await arrival.promise;
    await page.keyboard.press('Escape');
    await dialog(page).waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.activeElement.matches('.order-refund'));
    await opener.press('Enter');
    await status.getByText('Confirming your request…', { exact: true }).waitFor();
    assert.ok(await focused(status), 'reopening a pending dialog retains focus inside it');
    assert.deepEqual(tokens, [token]);
    resolveConfirmation();
    const track = dialog(page).getByRole('link', { name: 'Track refund #42' });
    await track.waitFor();
    assert.ok(await focused(track), 'confirmed result focuses its tracking link');
    assert.deepEqual(tokens, [token]);
    assert.deepEqual(seen, []);
  });
});
