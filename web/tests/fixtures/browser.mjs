import assert from 'node:assert/strict';
import { access, readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const dist = fileURLToPath(new URL('../../dist/', import.meta.url));
export const origin = 'http://quickbite.test';
export const csrf = 'test-only-session-token';
export const now = '2027-01-01T09:00:00Z';
export const ticket = { kind: 'ticket', id: 1, order_id: null, amount: null,
  reason: 'Coupon not working', status: 'open', created_at: now };
export const refund = { kind: 'refund', id: 1, order_id: 1004, amount: 450,
  reason: 'damaged', status: 'pending', created_at: now };
export const order = { id: 1004, customer_id: 1, restaurant: 'QuickBite Kitchen', status: 'delivered',
  total: 450, delivery_fee: 0, placed_at: now, eta: now, delivered_at: now,
  items: [{ id: 1, name: 'Pizza', price: 450, qty: 1 }] };

const types = { '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript',
  '.woff2': 'font/woff2', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.png': 'image/png' };

// Serve only the build that ships, never a source file or another origin. Fixtures
// distinguish GET and POST so a read can never accidentally satisfy a write.
export async function mountApp(page, options = {}) {
  await access(path.join(dist, 'index.html')).catch(() => {
    throw Error('Missing web/dist/index.html. Build the production frontend before running browser tests.');
  });
  const unexpected = [];
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url()), p = url.pathname;
    if (url.origin !== origin) { unexpected.push('external: ' + url.origin); return route.abort(); }
    const json = (data, status = 200) => route.fulfill({ json: data, status });
    if (p.startsWith('/api/')) {
      const key = request.method() + ' ' + p;
      const hook = options.api?.[key];
      if (hook) return hook({ json, route, request, url });
      if (request.method() === 'GET') {
        if (p === '/api/auth/me') return json({ authenticated: true, local_demo: false,
          role: options.role || 'customer', customer: { id: 1, name: 'Demo Customer' },
          csrf_token: csrf, login_url: '/auth/login', auth_configured: true });
        if (p === '/api/notifications') return json({items: [], next_cursor: null, unread_count: 0});
        if (p === '/api/orders') return json([order]);
        if (p === '/api/requests') return json({ items: [ticket, refund].filter((item) =>
          !url.searchParams.has('kind') || item.kind === url.searchParams.get('kind')), next_cursor: null });
        if (p === '/api/requests/ticket/1') return json({ ...ticket, legacy_history: false,
          events: [{ id: 1, kind: 'created', status: 'open', customer_message: 'Support request opened.', created_at: now }] });
        if (p.startsWith('/api/chat/')) {
          if (options.historyError) return json({ detail: 'Could not load your conversation. Please try again.' }, 503);
          return json(Array.from({ length: options.emptyHistory ? 0 : 14 }, (_, i) => ({ id: i + 1,
            conversation_id: p.split('/').at(-1), role: i % 2 ? 'assistant' : 'user',
            content: i % 2 ? '**Delivery fee:** Rs 40. Your delivery is free above **Rs 499**.' : 'What is the delivery fee?',
            meta_json: { sources: [], actions: [] }, created_at: now })));
        }
      }
      unexpected.push(key); return json({ detail: 'Unexpected fixture request: ' + key }, 404);
    }
    const name = p === '/' ? '/index.html' : p === '/admin' ? '/admin.html' : p;
    const file = path.resolve(dist, '.' + name);
    if (!file.startsWith(path.resolve(dist) + path.sep) || !types[path.extname(file)]) return route.abort();
    try { return route.fulfill({ body: await readFile(file), contentType: types[path.extname(file)] }); }
    catch { unexpected.push('missing asset: ' + name); return route.abort(); }
  });
  await page.goto(origin + (options.path || '/'));
  return unexpected;
}

export async function withPage(viewport, run) {
  const browser = await chromium.launch({ headless: true,
    ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE } : {}),
    ...(process.env.PLAYWRIGHT_CHANNEL
    ? { channel: process.env.PLAYWRIGHT_CHANNEL } : {}) });
  try {
    const page = await browser.newPage({ viewport, reducedMotion: 'reduce' });
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await run(page);
    assert.deepEqual(errors, [], 'uncaught application errors');
  } finally { await browser.close(); }
}
