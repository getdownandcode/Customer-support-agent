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
async function visit({ me = () => account(), stream, history = () => [], blockedStorage = false }, run) {
  const browser = await chromium.launch(process.env.PLAYWRIGHT_EXECUTABLE_PATH
    ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH }
    : { channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage({ reducedMotion: 'reduce' });
    if (blockedStorage) await page.addInitScript(() => {
      Object.defineProperty(window, 'localStorage', { get() { throw new Error('Storage unavailable'); } });
    });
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
test('customer chat: gateway timeout after commit recovers the turn without a second POST', async () => {
  const committed = [];
  await visit({stream:async (route, request) => {
    const {conversation_id, message} = request.postDataJSON();
    committed.push(
      {id:1,conversation_id,role:'user',content:message,meta_json:{},created_at:'2027-01-01T00:00:00Z'},
      {id:2,conversation_id,role:'assistant',content:'Ticket #9 recorded.',meta_json:{sources:[],actions:[]},created_at:'2027-01-01T00:00:00Z'},
    );
    return route.fulfill({status:504,json:{detail:'Gateway timed out'}});
  }, history:() => committed}, async (page, calls) => {
    const text = page.locator('#chat-input');
    await text.fill('Please create a support ticket');await page.locator('#chat-send').click();
    await page.getByText('Ticket #9 recorded.',{exact:true}).waitFor();
    await page.getByText('Reply recovered from conversation history.',{exact:true}).waitFor();
    assert.equal(await text.inputValue(),'');
    assert.equal(calls.filter(c=>c.p === '/api/chat/stream').length,1);
    assert.equal(calls.filter(c=>c.p.startsWith('/api/chat/') && c.p !== '/api/chat/stream').length,2);
  });
});
for (const resultStatus of [200, 504]) {
  test(`customer chat: renewed session cannot replay unsettled stream (${resultStatus})`, async () => {
    let release, started;
    const gate = new Promise(resolve => { release = resolve; });
    const requested = new Promise(resolve => { started = resolve; });
    const committed = [];
    await visit({stream:async (route, request) => {
      started();await gate;
      const {conversation_id, message} = request.postDataJSON();
      committed.push(
        {id:1,conversation_id,role:'user',content:message,meta_json:{},created_at:'2027-01-01T00:00:00Z'},
        {id:2,conversation_id,role:'assistant',content:'Ticket #9 recorded.',meta_json:{sources:[],actions:[]},created_at:'2027-01-01T00:00:00Z'},
      );
      return resultStatus === 504 ? route.fulfill({status:504,json:{detail:'Gateway timed out'}}) :
        route.fulfill({contentType:'text/event-stream',body:'event: result\ndata: {"reply":"Ticket #9 recorded.","sources":[],"actions":[]}\n\n'});
    },history:() => committed, blockedStorage:resultStatus === 504}, async (page, calls) => {
      const text=page.locator('#chat-input'), send=page.locator('#chat-send');
      await text.fill('Please create a support ticket');await send.click();await requested;
      const pattern='**/api/requests*';
      await page.route(pattern,route=>route.fulfill({status:401,json:{detail:'Session changed. Refresh your session.'}}));
      await page.locator('#requests-refresh').click();await page.getByText('Your session has expired',{exact:true}).waitFor();
      await page.unroute(pattern);await page.locator('#auth-panel-retry').click();
      await page.getByText('Waiting for your previous message to finish…',{exact:true}).waitFor();
      assert.equal(await send.isDisabled(),true);
      await page.locator('#chat-form').evaluate(form=>form.requestSubmit());
      assert.equal(calls.filter(c=>c.p === '/api/chat/stream').length,1);
      release();await page.getByText('Reply recovered from conversation history.',{exact:true}).waitFor();
      assert.equal(await text.inputValue(),'');assert.equal(await page.getByText('Ticket #9 recorded.',{exact:true}).count(),1);
      assert.equal(calls.filter(c=>c.p === '/api/chat/stream').length,1);
      const reads=calls.filter(c=>c.p.startsWith('/api/chat/') && c.p !== '/api/chat/stream');
      assert.equal(new Set(reads.map(c=>c.p)).size,1,'renewal must retain the old conversation ID');
    });
  });
}
test('customer chat: another account does not receive an old in-flight response', async () => {
  let id=1, release, started;
  const gate=new Promise(resolve=>{release=resolve;});
  const requested=new Promise(resolve=>{started=resolve;});
  await visit({me:()=>account(id),stream:async route=>{
    started();await gate;
    return route.fulfill({contentType:'text/event-stream',body:'event: result\ndata: {"reply":"Previous account reply","sources":[],"actions":[]}\n\n'});
  }},async(page,calls)=>{
    const text=page.locator('#chat-input');await text.fill('Previous account draft');await page.locator('#chat-send').click();await requested;
    const pattern='**/api/requests*';
    await page.route(pattern,route=>route.fulfill({status:401,json:{detail:'Session changed'}}));
    await page.locator('#requests-refresh').click();await page.getByText('Your session has expired',{exact:true}).waitFor();
    await page.unroute(pattern);id=2;await page.locator('#auth-panel-retry').click();
    await until(page,()=>document.querySelector('#account-name')?.textContent==='Customer 2'&&!document.querySelector('#chat-input').disabled);
    assert.equal(await text.inputValue(),'');await text.fill('New account draft');
    const response=page.waitForResponse(r=>r.url().endsWith('/api/chat/stream'));release();await response;
    assert.equal(await text.inputValue(),'New account draft');
    assert.equal(await page.getByText('Previous account reply',{exact:true}).count(),0);
    assert.equal(calls.filter(c=>c.p==='/api/chat/stream').length,1);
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

for (const decision of ['Yes', 'No']) {
  test(`retained ${decision} draft stays bound to the old proposal after session expiry`, async () => {
    const row = (id, role, content, meta_json={}) => ({id, role, content, meta_json, created_at:'2027-01-01T00:00:00Z'});
    const lines = [
      row(1,'user','Cancel order #1003'),
      row(2,'assistant','Please confirm cancellation of #1003.',{pending_action:{tool:'cancel_order',arguments:{order_id:1003},proposed_at_message_id:2}}),
    ];
    const posts = [];
    const review = 'No changes were made. Review the refund for #1004 before replying again.';
    await visit({history:id=>lines.map(r=>({...r,conversation_id:id})),stream:(route,request)=>{
      posts.push(request.postDataJSON());
      if(posts.length===1) return route.fulfill({status:401,json:{detail:'Session expired'}});
      const stale=posts.length===2;
      return route.fulfill({contentType:'text/event-stream',body:'event: result\ndata: '+JSON.stringify({
        reply:stale?review:'New decision accepted.',sources:[],actions:[],pending_action_id:stale?6:null,
      })+'\n\n'});
    }},async page=>{
      const field=page.locator('#chat-input');
      await field.fill(decision); await page.locator('#chat-send').click();
      await page.getByText('Your session has expired',{exact:true}).waitFor();
      assert.equal(posts[0].pending_action_id,2);
      lines.push(row(3,'user','Actually request refund for #1004'),row(4,'assistant','Please confirm refund for #1004.',{pending_action:{tool:'request_refund',arguments:{order_id:1004,reason:'cold'},proposed_at_message_id:4}}));
      await page.locator('#auth-panel-retry').click();
      await page.getByText('Please confirm refund for #1004.',{exact:true}).waitFor();
      await page.waitForFunction(()=>!document.querySelector('#chat-input').disabled);
      assert.equal(await field.inputValue(),decision);
      assert.equal(posts.length,1,'renewal must not replay the old decision');
      // A retained retry is still the original decision, despite newly loaded history.
      await page.locator('#chat-send').click();
      await page.getByText(review,{exact:true}).waitFor();
      assert.equal(posts[1].pending_action_id,2,'never retarget an unchanged decision draft');
      assert.equal(posts.length,2,'re-proposal must not auto-confirm');
      assert.equal(await field.inputValue(),'');
      // Only fresh intentional input binds to the newly re-presented action.
      await field.fill(decision); await page.locator('#chat-send').click();
      await page.getByText('New decision accepted.',{exact:true}).waitFor();
      assert.equal(posts[2].pending_action_id,6);
    });
  });
}

test('unsent confirmation text binds at composition, before a same-account reload', async () => {
  const lines = [
    {id:1,role:'user',content:'Cancel order #1003',meta_json:{}},
    {id:2,role:'assistant',content:'Confirm cancellation of #1003?',meta_json:{pending_action:{proposed_at_message_id:2}}},
  ];
  const posts=[];
  await visit({history:id=>lines.map(r=>({...r,conversation_id:id,created_at:'2027-01-01T00:00:00Z'})),
    stream:(route,request)=>{ posts.push(request.postDataJSON()); return success(route); }},async page=>{
    const field=page.locator('#chat-input');
    await field.fill('Yes');
    assert.equal(posts.length,0);
    const pattern='**/api/requests*';
    await page.route(pattern,route=>route.fulfill({status:401,json:{detail:'Session changed. Refresh your session.'}}));
    await page.locator('#requests-refresh').click();
    await page.getByText('Your session has expired',{exact:true}).waitFor();
    lines.push({id:3,role:'user',content:'Refund order #1004 instead',meta_json:{}},
      {id:4,role:'assistant',content:'Confirm refund of #1004?',meta_json:{pending_action:{proposed_at_message_id:4}}});
    await page.unroute(pattern); await page.locator('#auth-panel-retry').click();
    await page.getByText('Confirm refund of #1004?',{exact:true}).waitFor();
    await page.waitForFunction(()=>!document.querySelector('#chat-input').disabled);
    assert.equal(await field.inputValue(),'Yes');
    assert.equal(posts.length,0);
    await page.locator('#chat-send').click();
    await page.getByText('Reply received.',{exact:true}).waitFor();
    assert.equal(posts[0].pending_action_id,2,'unsent old decision must not acquire new proposal ID');
  });
});

test('action cards separate the outcome, suppress duplicate copy, and retain distinct details', async () => {
  const denial = 'Order 3 cannot be cancelled because it is already on the way.';
  const detail = 'The cancellation created a full simulated refund.';
  const row = (id, content, ok, message, data) => ({
    id, role:'assistant', content, created_at:'2027-01-01T00:00:00Z',
    meta_json:{actions:[{tool:'cancel_order', result:{ok, message, data}}]},
  });
  await visit({history:id => [
    row(1, denial, false, denial, {}),
    row(2, 'Order #1 was cancelled.', true, detail, {refund_id:2,amount:230}),
  ].map(r => ({...r, conversation_id:id}))}, async page => {
    const cards = page.locator('.action-item');
    await cards.nth(1).waitFor();
    assert.equal(await cards.first().locator('.action-item__header').textContent(), 'Cancel order Not completed');
    assert.equal(await page.getByText(denial,{exact:true}).count(), 1);
    assert.equal(await cards.nth(1).locator('.action-item__header').textContent(), 'Cancel order Done');
    assert.equal(await cards.nth(1).getByText(detail,{exact:true}).isVisible(), true);
    assert.equal(await cards.nth(1).getByRole('link',{name:'Track refund #2'}).count(), 1);
  });
});
