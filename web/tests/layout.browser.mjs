import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mountApp, withPage } from './fixtures/browser.mjs';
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

test('single ticket stays compact and its detail opens, then returns to list', async () => {
  await withPage({ width: 1408, height: 703 }, async page => {
    await fixture(page);
    await page.getByLabel('Request type').selectOption('ticket');
    await page.getByRole('link', { name: 'View ticket #1' }).waitFor();
    assert.ok((await rect(page, '#requests-list .request-card')).width <= 401);
    await page.getByRole('link', { name: 'View ticket #1' }).click();
    await page.getByRole('heading', { name: 'Request history' }).waitFor();
    const summary = await rect(page, '#request-detail .request-card');
    const history = await rect(page, '.request-history');
    assert.ok(history.x > summary.x + summary.width - 1, 'history is beside the summary');
    await page.getByRole('link', { name: 'Back to list' }).click();
    assert.equal(new URL(page.url()).hash, '#requests');
    await page.getByRole('link', { name: 'View ticket #1' }).waitFor();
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
      assert.ok((await rect(page, '.request-history')).y >= (await rect(page, '#request-detail .request-card')).bottom);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    });
  });
}
