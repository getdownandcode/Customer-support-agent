// Exercise the built staff page, not its legacy controller. Every API call is synthetic and same-origin.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const origin = 'http://quickbite.test';
const dist = path.resolve(process.env.QB_WEB_DIST || fileURLToPath(new URL('../dist', import.meta.url)));
const time = '2027-01-01T08:00:00Z';
const account = role => ({ authenticated:true, local_demo:false, role,
  customer:role === 'staff' ? null : {id:1,name:'Synthetic'}, csrf_token:'synthetic-csrf',
  login_url:'/auth/login', auth_configured:true });
const ticket = id => ({ id, customer_id:1, customer_name:'Synthetic', order_id:null, summary:'Help with delivery',
  status:'open', created_at:time, origin_conversation_id:null, legacy_context:true, assigned_at:null,
  assigned_identity_id:null, assigned_to_me:false, thread:[], order:null, conversation_messages:[] });
const result = message => ({ok:true, message, data:{}});
async function visit(role, handle, run) {
  const browser = await chromium.launch(process.env.PLAYWRIGHT_EXECUTABLE_PATH ?
    {executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH} : {channel:process.env.PLAYWRIGHT_CHANNEL || undefined});
  try {
    const page = await browser.newPage(); page.setDefaultTimeout(5000);
    const calls = [], errors = []; page.on('pageerror',e => errors.push(e.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), p = url.pathname;
      if (url.origin !== origin) return route.abort();
      if (p.startsWith('/api/')) {
        calls.push({p,method:req.method(),body:req.postDataJSON(),headers:req.headers()});
        const send = (json,status=200) => route.fulfill({json,status});
        if (p === '/api/auth/me') return send(account(role));
        if (p === '/api/auth/logout') return send({ok:true});
        return handle({p,req,url,send});
      }
      const type = {'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'}[path.extname(p)];
      const file = path.resolve(dist,'.'+p);
      if (!file.startsWith(dist+path.sep) || !type) return route.abort();
      return route.fulfill({body:await readFile(file),contentType:type});
    });
    await page.goto(origin+'/admin.html'); await run(page,calls);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
}
test('non-staff sees the role denial and no privileged requests are made', async () => {
  await visit('customer',({send}) => send({detail:'Forbidden'},403),async (page,calls) => {
    await page.getByText('Staff access required').waitFor();
    assert.equal(await page.locator('#admin-grid').count(),0);
    assert.deepEqual(calls.map(c => c.p),['/api/auth/me']);
  });
});
test('staff reviews a refund, claims, assigns, replies, notes, summarizes and reopens through CSRF-protected actions',async () => {
  const t = ticket(7); let reviewed = false;
  await visit('staff',async ({p,req,send}) => {
    if (p === '/api/admin/refunds') return send(reviewed ? [] : [{id:4,order_id:1004,amount:450,status:'pending',reason:'damaged',created_at:time}]);
    if (p === '/api/admin/refunds/4') {reviewed=true;return send(result('Refund approved.'));}
    if (p === '/api/admin/support/tickets') return send([t]);
    if (p.endsWith('/tickets/7')) return send(t);
    const action = p.split('/').at(-1);
    if (action === 'claim' || action === 'assign') Object.assign(t,{assigned_to_me:true,assigned_identity_id:1,assigned_at:time});
    if (action === 'resolve' || action === 'reopen') t.status = action === 'resolve' ? 'closed' : 'open';
    if (action === 'summary') return send({detail:'Summary temporarily unavailable.'},503);
    if (['replies','notes'].includes(action)) t.thread.push({id:t.thread.length+1, ticket_id:7,author_type:'staff',author_staff_id:1,
      visibility:action === 'notes' ? 'private' : 'public',body:req.postDataJSON().body,created_at:time});
    return send(result('Saved.'));
  },async (page,calls) => {
    const click = name => page.getByRole('button',{name,exact:true}).click();
    await click('Approve refund #4'); await page.getByText('Refund approved.').waitFor();
    await click('Open ticket #7'); await click('Claim ticket'); await page.getByText('Assigned to you').waitFor();
    await page.getByLabel('Assign to staff ID').fill('2'); await click('Assign');
    await page.getByLabel('Public reply to customer').fill('visible message'); await page.getByLabel('Private staff note (never shown to customer)').fill('staff note');
    await click('Generate AI summary'); await page.getByText('The inbox is still usable.').waitFor();
    assert.equal(await page.getByLabel('Public reply to customer').inputValue(),'visible message');
    assert.equal(await page.getByLabel('Private staff note (never shown to customer)').inputValue(),'staff note');
    await click('Send public reply'); await page.getByText('Support team (public reply)').waitFor();
    await click('Add private note'); await page.getByText('Private note (staff only)').waitFor();
    await click('Resolve ticket'); await click('Reopen ticket'); await page.getByRole('button',{name:'Resolve ticket'}).waitFor();
    await click('Back to inbox'); assert.ok(await page.locator('#ticket-detail').isHidden());
    assert.deepEqual(calls.filter(c => c.method === 'POST').map(c => c.p.split('/').at(-1)),['4','claim','assign','summary','replies','notes','resolve','reopen']);
    assert.ok(calls.filter(c => c.method === 'POST').every(c => c.headers['x-csrf-token'] === 'synthetic-csrf'));
    assert.deepEqual(calls.find(c => c.p.endsWith('assign')).body,{identity_id:2});
  });
});
test('staff list pages, filter transitions, and prior-session data clearing on expiry',async () => {
  let expire = false;
  await visit('staff',({p,url,send}) => {
    if (expire) return send({detail:'Expired'},401);
    if (p === '/api/admin/refunds') return send([]);
    if (p.endsWith('/tickets')) return send(url.searchParams.get('assignment') === 'mine' ? [ticket(202)] :
      url.searchParams.has('before_id') ? [ticket(1)] : Array.from({length:100},(_,i) => ticket(101-i)));
    return send(ticket(202));
  },async page => {
    await page.getByRole('button',{name:'Load more tickets'}).click(); await page.getByRole('button',{name:'Open ticket #1',exact:true}).waitFor();
    await page.locator('#ticket-filter-assignment').selectOption('mine');
    await page.getByRole('button',{name:'Open ticket #202'}).click();
    await page.getByLabel('Private staff note (never shown to customer)').fill('draft not persisted');
    expire = true; await page.getByRole('button',{name:'Refresh lists'}).click(); await page.getByText('Your session has expired',{exact:true}).waitFor();
    assert.equal(await page.locator('#admin-grid,#ticket-detail,textarea').count(),0);
    assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length),0);
  });
});
for (const [scenario, status, mine] of [['malformed success',200,true],['gateway timeout',504,true],['another staff member wrote the same text',504,false]]) test(`uncertain staff note: ${scenario}`,async () => {
  const t = ticket(3);
  await visit('staff',({p,req,send}) => {
    if (p.endsWith('/refunds')) return send([]);
    if (p.endsWith('/tickets')) return send([t]);
    if (p.endsWith('/tickets/3')) return send(t);
    if (p.endsWith('/notes')) {
      t.thread.push({id:1,ticket_id:3,author_type:'staff',author_staff_id:mine ? 1 : 2,authored_by_me:mine,visibility:'private',body:req.postDataJSON().body,created_at:time});
      return send(status === 200 ? {ok:true} : {detail:'Gateway timeout'},status);
    }
    return send({detail:'Unexpected route'},404);
  },async (page,calls) => {
    await page.getByRole('button',{name:'Open ticket #3'}).click();
    const form = page.locator('form.ticket-private-note');
    await form.locator('textarea').fill('Delivery checked by staff');
    await form.getByRole('button',{name:'Add private note'}).click();
    await form.getByRole('button',{name:'Reload thread'}).waitFor();
    assert.ok(await form.getByRole('button',{name:'Add private note'}).isDisabled());
    await form.getByRole('button',{name:'Reload thread'}).click();
    if (mine) {
      await form.getByText('Your message is already in the thread.').waitFor();
      assert.equal(await form.locator('textarea').inputValue(),'');
    } else {
      const unlock = form.getByRole('button',{name:'Reviewed thread: unlock draft'});
      await unlock.waitFor();
      assert.equal(await form.getByRole('button',{name:'Add private note'}).isDisabled(),true);
      assert.equal(await form.locator('textarea').inputValue(),'Delivery checked by staff');
      await unlock.click();
      assert.equal(await form.locator('textarea').isEnabled(),true);
    }
    assert.equal(calls.filter(c => c.p.endsWith('/notes') && c.method === 'POST').length,1);
  });
});
