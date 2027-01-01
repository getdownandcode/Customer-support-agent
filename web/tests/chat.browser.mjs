// Same-origin requests are fulfilled locally against the production build; no live customer data or LLM.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { chromium } from 'playwright';

const dist = path.resolve(process.env.QB_WEB_DIST || fileURLToPath(new URL('../dist', import.meta.url)));
const account = (id = 1) => ({ authenticated: true, local_demo: false, role: 'customer',
  customer: { id, name: `Customer ${id}` }, csrf_token: `session-${id}`, login_url: '/auth/login', auth_configured: true });
const anonymous = { authenticated: false, local_demo: false, role: null, customer: null, csrf_token: null,
  login_url: '/auth/login', auth_configured: true };
const origin = 'http://quickbite.test';
async function visit({ me = () => account(), stream, history = () => [] }, run) {
  const browser = await chromium.launch(process.env.PLAYWRIGHT_EXECUTABLE_PATH
    ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH }
    : { channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage({ reducedMotion: 'reduce' });
    const calls = [], errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), p = url.pathname;
      if (url.origin !== origin) return route.abort();
      const json = (data, status = 200) => route.fulfill({ json: data, status });
      if (p.startsWith('/api/')) {
        calls.push({ p, request: req });
        if (p === '/api/auth/me') return json(me());
        if (p === '/api/auth/logout') return json({ok:true});
        if (p === '/api/chat/stream') return stream(route, req);
        if (p.startsWith('/api/chat/')) return json(history(p.split('/').at(-1)));
        if (p === '/api/requests') return json({items:[], next_cursor:null});
        if (p === '/api/orders') return json([]);
        if (p === '/api/notifications') return json({items:[], next_cursor:null, unread_count:0});
        return json({detail:'Unexpected request'}, 404);
      }
      const file = path.resolve(dist, '.' + (p === '/' ? '/index.html' : p));
      if (!file.startsWith(dist + path.sep)) return route.abort();
      const type = { '.html':'text/html', '.js':'text/javascript', '.css':'text/css', '.woff2':'font/woff2' }[path.extname(file)];
      if (!type) return route.abort();
      return route.fulfill({body: await readFile(file), contentType:type});
    });
    await page.goto(origin); await run(page, calls);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
}
const success = route => route.fulfill({contentType:'text/event-stream; charset=utf-8',
  body:'event: result\ndata: '+JSON.stringify({reply:'Your **order** is preparing.',sources:[],actions:[]})+'\n\n'});
const until = (page, fn) => page.waitForFunction(fn);

test('customer chat: suggestions only fill and focus the draft; explicit send, IME/Shift, and Markdown work', async () => {
  await visit({stream:success}, async (page, calls) => {
    const text = page.locator('#chat-input');
    const posts = () => calls.filter(c => c.p === '/api/chat/stream');
    for (const [label, value] of [
      ['Track my order','Where is my order?'], ['Refund status','What is the status of my refunds?'],
      ['My support tickets','Show my support tickets'], ['Request a refund','Can I get a refund?'],
      ['Delivery fees','Why was I charged a delivery fee?'],
    ]) {
      await page.getByRole('button', {name:label,exact:true}).click();
      assert.equal(await text.inputValue(), value);
      assert.ok(await text.evaluate(el => el.ownerDocument.activeElement === el));
      assert.equal(posts().length, 0);
    }
    await text.fill('Why was I charged Rs 40?');
    await page.getByRole('button', {name:'Send message',exact:true}).click();
    await until(page, () => document.querySelector('#chat-log strong')?.textContent === 'order');
    assert.equal(posts().length, 1);
    assert.equal(posts()[0].request.postDataJSON().message, 'Why was I charged Rs 40?');
    assert.equal(posts()[0].request.headers()['x-csrf-token'], 'session-1');
    await text.fill('My first line'); await text.press('Shift+Enter');
    await text.dispatchEvent('keydown',{key:'Enter', isComposing:true});
    assert.equal(posts().length, 1);
    assert.match(await text.inputValue(), /\n/);
    await text.press('Enter'); await until(page, () => document.querySelectorAll('#chat-log article').length === 4);
    assert.equal(posts().length, 2); assert.equal(await text.inputValue(), '');
  });
});
test('customer chat: uncertain stream never repeats a write; partial history locks the composer with the draft intact', async () => {
  let seen = false;
  await visit({stream:async route => { seen = true; return route.abort('failed'); },
    history:id => seen ? [{id:1,conversation_id:id,role:'user',content:'Cancel my order',meta_json:{},created_at:'2027-01-01T00:00:00Z'}] : []},
  async (page, calls) => {
    const text = page.locator('#chat-input');
    await text.fill('Cancel my order'); await page.locator('#chat-send').click();
    await page.getByRole('button',{name:'Reload conversation'}).waitFor();
    assert.equal(await page.locator('#chat-error').isVisible(), false, 'announce the recovery warning only once');
    assert.equal(await text.isDisabled(), true); assert.equal(await text.inputValue(), 'Cancel my order');
    assert.equal(calls.filter(c=>c.p === '/api/chat/stream').length, 1);
    assert.equal(calls.filter(c=>c.p.startsWith('/api/chat/') && c.p !== '/api/chat/stream').length, 2);
  });
});
test('customer chat: expiry preserves same-account draft but fresh customer never sees it', async () => {
  let id = 1;
  await visit({me:() => account(id),stream:route => route.fulfill({status:401,json:{detail:'Session expired'}})},
    async (page, calls) => {
      const text = page.locator('#chat-input');
      await text.fill('Private order details'); await text.press('Enter');
      await page.getByText('Your session has expired',{exact:true}).waitFor();
      assert.equal(await text.inputValue(),'Private order details');
      id=2; await page.locator('#auth-panel-retry').click();
      await until(page, () => document.querySelector('#account-name')?.textContent === 'Customer 2' && !document.querySelector('#chat-input').disabled);
      assert.equal(await text.inputValue(),''); assert.equal(calls.filter(c=>c.p === '/api/chat/stream').length, 1);
      await text.fill('new private draft'); await page.locator('#sign-out-button').click();
      await page.getByText('You have signed out',{exact:true}).waitFor();
      assert.equal(await text.inputValue(),''); assert.equal(await page.locator('#chat-log').textContent(),'');
    });
});
test('customer chat: anonymous session does not request private resources', async () => {
  await visit({me:()=>anonymous},async (page,calls) => {
    await page.locator('#auth-panel-signin').waitFor();
    assert.equal(await page.locator('#chat-input').isDisabled(),true);
    assert.deepEqual(calls.map(c=>c.p),['/api/auth/me']);
  });
});

test('320px customer workspace fits the composer without scrolling and keeps every suggestion accessible', async () => {
  await visit({ stream: success }, async page => {
    await page.setViewportSize({ width: 320, height: 568 });
    await until(page, () => !document.querySelector('#chat-input').disabled);
    assert.ok(await page.locator('#chat-send').evaluate(el => el.getBoundingClientRect().bottom <= window.innerHeight));
    const row = page.locator('.samples__list');
    assert.ok(await row.evaluate(el => el.scrollWidth > el.clientWidth), 'compact suggestions scroll, not the page');
    assert.ok(await page.locator('#chat-content').evaluate(el => el.clientHeight >= 150));
    await page.getByRole('button', {name:'Delivery fees'}).focus();
    assert.ok(await page.getByRole('button',{name:'Delivery fees'}).evaluate(el => {
      const r = el.getBoundingClientRect(); return r.left >= 0 && r.right <= window.innerWidth; }));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  });
});

test('short desktop preserves a reachable composer without dropping the conversation', async () => {
  await visit({stream: success}, async page => {
    await page.setViewportSize({ width: 1024, height: 420 });
    await until(page, () => !document.querySelector('#chat-input').disabled);
    assert.ok(await page.locator('#chat-send').evaluate(el => el.getBoundingClientRect().bottom <= innerHeight));
    assert.ok(await page.locator('#chat-content').evaluate(el => el.clientHeight >= 100));
  });
});

test('compiled chat: refund tables remain semantic and scroll locally on narrow screens', async () => {
  const reply = [
    'Here are your recent refunds:',
    '',
    '| Refund | Order | Reason | Amount | Status |',
    '| --- | --- | --- | ---: | --- |',
    '| **#401** | #1004 | Cold food | Rs 50 | Approved |',
    '| #402 | #1005 | Missing \\| damaged item | Rs 120 | Pending review |',
    '| #403 | #1006 | <span>Literal text</span> | Rs 80 | Rejected |',
  ].join('\n');
  const stream = route => route.fulfill({contentType:'text/event-stream; charset=utf-8',
    body:'event: result\ndata: '+JSON.stringify({reply,sources:[],actions:[]})+'\n\n'});
  await visit({stream}, async page => {
    await page.setViewportSize({width:1280,height:800});
    await page.locator('#chat-input').fill('List my refunds');
    await page.locator('#chat-send').click();
    const region = page.getByRole('region',{name:'Scrollable table'});
    const table = region.getByRole('table');
    await table.waitFor();
    assert.deepEqual(await table.getByRole('columnheader').allTextContents(),
      ['Refund','Order','Reason','Amount','Status']);
    assert.equal(await table.getByRole('cell').count(),15);
    assert.equal(await table.locator('span').count(),0);
    assert.match(await table.textContent(), /Missing \| damaged item/);
    assert.equal(await table.getByText('Rs 120').evaluate(el=>getComputedStyle(el).textAlign),'right');
    if (process.env.QB_MARKDOWN_SCREENSHOT) await page.screenshot({path:process.env.QB_MARKDOWN_SCREENSHOT+'-desktop.png'});
    for (const width of [320, 390, 768]) {
      await page.setViewportSize({width,height:850});
      const sizes = await region.evaluate(el => ({
        scroll:el.scrollWidth,area:el.clientWidth,
        document:document.documentElement.scrollWidth,viewport:window.innerWidth,
      }));
      assert.equal(sizes.document,sizes.viewport,'table must not widen the page');
      assert.ok(sizes.area <= sizes.viewport);
      if (width <= 390) {
        assert.ok(sizes.scroll > sizes.area,'wide table has local horizontal scrolling');
        await region.focus();
        await region.press('ArrowRight');
        await page.waitForFunction(()=>document.querySelector('.md-table-scroll').scrollLeft>0);
        await region.evaluate(el=>{el.scrollLeft=0;});
        if (process.env.QB_MARKDOWN_SCREENSHOT) await page.screenshot({path:process.env.QB_MARKDOWN_SCREENSHOT+'-'+width+'.png'});
      }
    }
  });
});
