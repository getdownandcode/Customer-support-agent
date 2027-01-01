import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mountApp, withPage, refund, now } from './fixtures/browser.mjs';
import './fixtures/react-flows.mjs';

async function fixture(page, options = {}) {
  await mountApp(page, { role: 'staff', ...options });
  await page.locator('#requests-list .request-card').first().waitFor();
  await page.locator(options.historyError ? '#chat-load-error' : '#chat-log .message').first().waitFor({ state: 'visible' });
}

async function rect(page, selector) {
  return page.locator(selector).evaluate((el) => {
    const { x, y, width, height, bottom } = el.getBoundingClientRect();
    return { x, y, width, height, bottom };
  });
}

for (const viewport of [{ width: 1408, height: 703 }, { width: 1024, height: 600 }]) {
  test(`desktop ${viewport.width}×${viewport.height}: chat, error and orders stay usable`, async () => {
    await withPage(viewport, async (page) => {
      await fixture(page, { historyError: viewport.width === 1024 });
      const closed = await rect(page, '.chat-surface');
      const composer = await rect(page, '.composer-dock');
      assert.ok(composer.bottom <= viewport.height + 1, 'composer fits the viewport');
      assert.ok((await rect(page, '#chat-content')).height >= 140, 'conversation retains usable space');
      assert.equal(await page.locator('#orders-drawer').getAttribute('inert'), '');
      await page.getByRole('button', { name: 'Orders', exact: true }).click();
      await page.getByRole('heading', { name: 'Your orders' }).waitFor({ state: 'visible' });
      assert.ok((await rect(page, '.chat-surface')).width < closed.width - 250, 'chat resizes to fit orders');
      assert.ok((await rect(page, '.composer-dock')).bottom <= viewport.height + 1, 'composer remains visible with orders');
      await page.getByRole('button', { name: 'Close orders' }).click();
      assert.equal(await page.locator('#orders-toggle').getAttribute('aria-expanded'), 'false');
      await page.waitForFunction((width) => Math.abs(document.querySelector('.chat-surface').getBoundingClientRect().width - width) < 1, closed.width);
      assert.ok(Math.abs((await rect(page, '.chat-surface')).width - closed.width) < 1);
      assert.ok((await rect(page, '#requests')).y >= closed.bottom, 'requests stay below chat');
      if (viewport.width === 1408) assert.ok(await page.locator('#chat-content').evaluate(el => el.scrollHeight > el.clientHeight), 'long history scrolls inside chat');
    });
  });
}

test('single ticket has an expansive reply panel and Back restores list filters', async () => {
  await withPage({ width: 1408, height: 703 }, async page => {
    await fixture(page, { api: {
      'GET /api/requests/refund/1': ({ json }) => json({ ...refund, legacy_history: false,
        events: [{ id: 1, kind: 'created', status: 'pending', customer_message: 'Refund recorded.', created_at: now }] }),
    } });
    await page.getByLabel('Request type').selectOption('ticket');
    await page.locator('#requests-filter-status').selectOption('open');
    await page.getByRole('link', { name: 'View ticket #1' }).waitFor();
    assert.ok((await rect(page, '#requests-list .request-card')).width <= 401);
    await page.getByRole('link', { name: 'View ticket #1' }).click();
    await page.getByRole('heading', { name: 'Request history' }).waitFor();
    assert.equal(await page.getByLabel('Request type').isVisible(), false);
    assert.equal(await page.locator('#requests-filter-status').isVisible(), false);
    assert.ok(await page.locator('#requests-refresh').isVisible(), 'detail keeps its refresh action');
    const summary = await rect(page, '#request-detail .request-card');
    const history = await rect(page, '.request-history');
    const thread = await rect(page, '.request-thread');
    const composer = await rect(page, '.request-thread textarea');
    assert.ok(Math.abs(summary.x - history.x) < 1 && history.y >= summary.bottom, 'history stays in the compact context column');
    assert.ok(thread.x > summary.x + summary.width - 1 && thread.width >= summary.width * 1.5, 'replies occupy the wider column');
    assert.ok(composer.height >= 100 && composer.width >= thread.width - 44, 'composer is spacious');
    await page.getByRole('link', { name: 'Back to list' }).click();
    assert.equal(new URL(page.url()).hash, '#requests');
    await page.getByRole('link', { name: 'View ticket #1' }).waitFor();
    assert.equal(await page.getByLabel('Request type').inputValue(), 'ticket');
    assert.equal(await page.locator('#requests-filter-status').inputValue(), 'open');

    await page.getByLabel('Request type').selectOption('refund');
    await page.getByRole('link', { name: 'View refund #1' }).waitFor();
    await page.getByRole('link', { name: 'View refund #1' }).click();
    await page.getByRole('heading', { name: 'Request history' }).waitFor();
    assert.equal(await page.locator('.request-thread').count(), 0, 'refund detail does not include ticket replies');
    assert.equal(await page.getByLabel('Request type').isVisible(), false);
    assert.ok((await rect(page, '.request-history')).x > (await rect(page, '#request-detail .request-card')).x, 'refund keeps its compact history layout');
  });
});

for (const width of [390, 320]) {
  test(`mobile ${width}px: long chat and orders do not overflow`, async () => {
    await withPage({ width, height: 844 }, async page => {
      await fixture(page);
      assert.ok(await page.locator('#chat-content').evaluate(el => el.scrollHeight > el.clientHeight));
      await page.waitForFunction(() => {
        const el = document.getElementById('chat-content');
        return Math.abs(el.scrollHeight - el.scrollTop - el.clientHeight) < 2;
      });
      await page.getByRole('button', { name: 'Orders', exact: true }).click();
      await page.getByRole('heading', { name: 'Your orders' }).waitFor();
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      await page.getByRole('button', { name: 'Close orders' }).click();
      assert.equal(await page.locator('#orders-drawer').getAttribute('inert'), '');
      await page.getByRole('link', { name: 'View ticket #1' }).click();
      await page.getByRole('heading', { name: 'Request history' }).waitFor();
      const summary = await rect(page, '#request-detail .request-card');
      const replies = await rect(page, '.request-thread');
      const history = await rect(page, '.request-history');
      assert.ok(replies.y >= summary.bottom && history.y >= replies.bottom, 'mobile details stack in reading order');
      assert.ok(Math.abs(replies.x - summary.x) < 1 && Math.abs(history.x - replies.x) < 1, 'all sections share the mobile layout edge');
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    });
  });
}

test('chat keeps the latest reply reachable after late text reflow without pulling readers to the end', async () => {
  await withPage({ width: 390, height: 844 }, async page => {
    await fixture(page);
    const atEnd = () => {
      const el = document.getElementById('chat-content');
      return Math.abs(el.scrollHeight - el.scrollTop - el.clientHeight) < 2;
    };
    const nextLayout = () => page.evaluate(
      () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await page.waitForFunction(atEnd);
    // Simulate a late font-metric change, independently of network/font-cache timing.
    const textStyle = await page.addStyleTag({ content: '#chat-log .message, #chat-log .md { font-family: monospace; font-size: 1.25rem; }' });
    await page.waitForFunction(atEnd);
    await page.setViewportSize({ width: 320, height: 760 });
    await page.waitForFunction(atEnd);

    // A person reading old messages must not be yanked back to the newest reply.
    const chat = page.locator('#chat-content');
    await chat.evaluate(el => {
      const earlier = el.querySelectorAll('.message')[4];
      el.scrollTop += earlier.getBoundingClientRect().top - el.getBoundingClientRect().top;
    });
    // Process the browser's scroll event before changing layout again.
    await nextLayout();
    await textStyle.evaluate(el => el.remove());
    await page.setViewportSize({ width: 390, height: 844 });
    await nextLayout();
    assert.ok(await chat.evaluate(el => {
      const earlier = el.querySelectorAll('.message')[4].getBoundingClientRect();
      const view = el.getBoundingClientRect();
      return earlier.bottom > view.top && earlier.top < view.bottom &&
        el.scrollHeight - el.clientHeight - el.scrollTop > 120;
    }), 'the earlier message remains in view, far from the latest reply');

    // Returning to the end restores tracking after another viewport change.
    await chat.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await nextLayout();
    await page.setViewportSize({ width: 320, height: 760 });
    await page.waitForFunction(atEnd);
  });
});
