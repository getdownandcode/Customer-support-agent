import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { chromium } from 'playwright';

const root = path.resolve(fileURLToPath(new URL('..', import.meta.url)));
const origin = 'http://quickbite.test';
const now = '2027-01-01T09:00:00Z';
const ticket = { kind: 'ticket', id: 1, order_id: null, amount: null,
  reason: 'Coupon not working', status: 'open', created_at: now };
const refund = { kind: 'refund', id: 1, order_id: 1004, amount: 450,
  reason: 'damaged', status: 'pending', created_at: now };
const order = { id: 1004, customer_id: 1, restaurant: 'QuickBite Kitchen', status: 'delivered',
  total: 450, delivery_fee: 0, placed_at: now, eta: now, delivered_at: now,
  items: [{ id: 1, name: 'Pizza', price: 450, qty: 1 }] };
const types = { '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.woff2': 'font/woff2' };

async function fixture(page, { historyError = false } = {}) {
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    const p = url.pathname;
    const json = (value, status = 200) => route.fulfill({ json: value, status });
    if (p === '/api/auth/me') return json({ authenticated: true, local_demo: true,
      role: 'staff', customer: { id: 1, name: 'Demo Customer' }, csrf_token: null,
      login_url: '/auth/login', auth_configured: false });
    if (p === '/api/orders') return json([order]);
    if (p === '/api/requests') return json({ items: [ticket, refund].filter((item) =>
      !url.searchParams.has('kind') || item.kind === url.searchParams.get('kind')), next_cursor: null });
    if (p === '/api/requests/ticket/1') return json({ ...ticket, legacy_history: false,
      events: [{ id: 1, kind: 'created', status: 'open', customer_message: 'Support request opened.', created_at: now }] });
    if (p.startsWith('/api/chat/')) {
      if (historyError) return json({ detail: 'Could not load your conversation. Please try again.' }, 503);
      return json(Array.from({ length: 14 }, (_, i) => ({ id: i + 1,
        conversation_id: p.split('/').at(-1), role: i % 2 ? 'assistant' : 'user',
        content: i % 2 ? '**Delivery fee:** Rs 40. Your delivery is free above **Rs 499**.' : 'What is the delivery fee?',
        meta_json: { sources: [], actions: [] }, created_at: now })));
    }
    if (p.startsWith('/api/')) return json({ detail: 'Unexpected fixture request' }, 404);
    const file = path.resolve(root, `.${p === '/' ? '/index.html' : p}`);
    if (!file.startsWith(root + path.sep) || !types[path.extname(file)]) return route.abort();
    try { return route.fulfill({ body: await readFile(file), contentType: types[path.extname(file)] }); }
    catch { return route.abort(); }
  });
  await page.goto(origin);
  await page.locator('#requests-list .request-card').first().waitFor();
  await page.locator(historyError ? '#chat-load-error' : '#chat-log .message').first().waitFor({ state: 'visible' });
}

async function rect(page, selector) {
  return page.locator(selector).evaluate((el) => {
    const { x, y, width, height, bottom } = el.getBoundingClientRect();
    return { x, y, width, height, bottom };
  });
}

async function withPage(viewport, run) {
  const browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHANNEL ? { channel: process.env.PLAYWRIGHT_CHANNEL } : {}) });
  try {
    const page = await browser.newPage({ viewport, reducedMotion: 'reduce' });
    await run(page);
  } finally { await browser.close(); }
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
