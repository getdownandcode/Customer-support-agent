// Optional full-stack rehearsal: npm --prefix web run build; node web/tests/live-workflows.mjs.
// Uses a private, temporary SQLite database and the compiled UI, with no external services,
// real model, route interception, production data, or configured credentials.
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { once } from 'node:events';
import { chromium } from 'playwright';

const root = fileURLToPath(new URL('../..', import.meta.url));
const work = await mkdtemp(resolve(tmpdir(), 'quickbite-real-test-'));
const env = {
  PATH: process.env.PATH, HOME: work, DATABASE_URL: 'sqlite:///' + resolve(work,'test.sqlite'),
  VERCEL: 'false', LOCAL_DEMO_MODE: 'true', SHOWCASE_ENABLED: 'false', DEMO_CUSTOMER_ID: '3',
  LLM_API_KEY: '', EMBEDDING_API_KEY: '', OIDC_ISSUER: '', OIDC_CLIENT_ID: '', OIDC_CLIENT_SECRET: '',
  LLM_BASE_URL: 'http://127.0.0.1:9', EMBEDDING_BASE_URL: 'http://127.0.0.1:9',
  UV_CACHE_DIR: resolve(work, 'uv-cache'), PUBLIC_BASE_URL: '', PYTHONUNBUFFERED: '1',
};
const python = process.env.QUICKBITE_PYTHON || resolve(root, '.venv/bin/python');
const run = (...args) => execFileSync(python, args, {cwd:root, env, encoding:'utf8'});
const pause = ms => new Promise(r => setTimeout(r,ms));
let server, browser, stdout = '';
try {
  run('-m','alembic','upgrade','head');
  run('-m','scripts.seed','--if-empty');
  const customer = run('-m','scripts.showcase','--prepare-customer').trim();
  env.DEMO_CUSTOMER_ID = customer;
  run('-m','scripts.showcase','--customer-id',customer);
  server = spawn(python,['-m','uvicorn','app.main:app','--host','127.0.0.1','--port','0'],
    { cwd:root, env, stdio:['ignore','pipe','pipe'] });
  server.stdout.on('data',d=>{stdout+=d});
  server.stderr.on('data',d=>{stdout+=d});
  let origin;
  for(let attempt = 0; attempt < 120; attempt++){
    if (server.exitCode !== null) throw Error(stdout);
    const match = stdout.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/);
    if(match){origin=match[1];break;} await pause(100);
  }
  assert(origin,stdout);
  browser = await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE_PATH ?
    {executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH} : {})});
  const context = await browser.newContext({ viewport:{width:1280,height:900} });
  const page = await context.newPage();
  const admin = await context.newPage();
  const problems = [];
  for (const p of [page,admin]) {
    p.setDefaultTimeout(10000);
    p.on('pageerror',e=>problems.push(String(e)));
    p.on('response', r => { if (r.url().startsWith(origin+'/api/') && r.status() >= 400)
      problems.push(r.status()+' '+r.request().method()+' '+r.url()); });
  }
  const get = async (path) => {
    const r=await page.request.get(origin+path);assert.equal(r.status(),200,path);return r.json();
  };
  const list = async()=> (await get('/api/requests')).items;
  const detail = (kind,id)=>get('/api/requests/'+kind+'/'+id);
  const activeDetail = page.locator('#request-detail');
  const show = async (kind,id) => {
    await page.locator('#requests-list a[href="#requests/'+kind+'/'+id+'"]').click();
    await activeDetail.getByRole('heading',{name:(kind==='refund'?'Refund':'Ticket')+' #'+id,exact:true}).waitFor();
    await activeDetail.getByRole('heading',{name:'Request history'}).waitFor();
  };
  const back = async()=> { await page.locator('#requests-back').click();await page.locator('#requests-list').waitFor(); };
  const waitForText = async (loc,text) => { await loc.getByText(text,{exact:true}).waitFor(); };
  const refresh = async()=> { await page.locator('#requests-refresh').click(); };
  const count = (kind)=>page.locator('#requests-list article').filter({has:page.locator('a[href*="#requests/'+kind+'/"]')});
  const waitCount = (n)=>page.waitForFunction(n=>document.querySelectorAll('#requests-list article').length===n,n);
  await page.goto(origin);await page.locator('#chat-input:enabled').waitFor();await waitCount(4);

  const orders = await get('/api/orders'), seed = await list();
  assert.equal(orders.length,5);
  const late = orders.find(o=>o.status==='on_the_way').id;
  const preparing = orders.find(o=>o.status==='preparing').id;
  const pending = seed.find(r=>r.status==='pending'), approved = seed.find(r=>r.status==='approved');
  const open = seed.find(r=>r.status==='open'), closed = seed.find(r=>r.status==='closed');
  assert(pending&&approved&&open&&closed);
  // Every existing refund/ticket is opened through the actual detail button.
  for(const row of seed){
    await show(row.kind,row.id);
    const d=await detail(row.kind,row.id);
    assert.equal(d.status,row.status);assert(d.events.length);
    if(row.kind==='ticket') assert(d.replies.length);
    await page.reload();
    await activeDetail.getByRole('heading',{name:(row.kind==='refund'?'Refund':'Ticket')+' #'+row.id,exact:true}).waitFor();
    await back();
  }
  await page.locator('#requests-kind').selectOption('refund');await waitCount(2);
  assert.equal(await count('refund').count(),2);
  await page.locator('#requests-filter-status').selectOption('pending');await waitCount(1);
  await show('refund',pending.id);await back();
  await page.locator('#requests-filter-status').selectOption('');await page.locator('#requests-kind').selectOption('ticket');await waitCount(2);
  await page.locator('#requests-filter-status').selectOption('closed');await waitCount(1);
  await show('ticket',closed.id);
  assert.equal(await activeDetail.locator('.request-card__top .status-badge').innerText(),'Resolved');await back();
  await page.locator('#requests-filter-status').selectOption('');await page.locator('#requests-kind').selectOption('');await waitCount(4);
  console.log('PASS: All four request details, history and reloadable deep links; filters and closed-ticket status.');

  // An eligible late-order refund preview is read-only until its explicit confirmation.
  await page.locator('#orders-toggle').click();
  const openRefund=async id=>page.getByRole('button',{name:'Request a refund for order '+id}).click();
  const choose=async reason=>page.locator('#refund-reason-'+reason).check();
  const check=async()=>page.getByRole('button',{name:'Check eligibility',exact:true}).click();
  // An ineligible order must not offer a confirm button or persist a request.
  await openRefund(preparing);await choose('cold');await check();
  await page.getByRole('heading',{name:'Not eligible'}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Confirm refund request'}).count(),0);
  await page.getByRole('button',{name:'Close',exact:true}).click();assert.deepEqual(await list(),seed);

  // A refund already linked to an order offers support review instead of a duplicate refund.
  await openRefund(pending.order_id);await choose('cold');await check();
  await page.getByRole('button',{name:'Raise ticket for team'}).waitFor();
  assert.match(await page.locator('.refund-preview').innerText(),/already has refund/);
  await page.getByRole('button',{name:'Close',exact:true}).click();assert.deepEqual(await list(),seed);

  await openRefund(late);await choose('late');await check();
  await page.getByRole('button',{name:'Confirm refund request'}).waitFor();
  assert.match(await page.locator('.refund-amount').innerText(),/40/);
  await page.getByRole('button',{name:'Close',exact:true}).click();assert.deepEqual(await list(),seed);
  await openRefund(late);await choose('late');await check();await page.getByRole('button',{name:'Confirm refund request'}).click();
  const completed=page.getByRole('region',{name:'Committed refund outcome'});await completed.waitFor();
  const newlyApproved=(await list()).find(r=>r.kind==='refund'&&r.order_id===late);
  assert.equal(newlyApproved.amount,40);assert.equal(newlyApproved.status,'approved');assert.equal((await list()).length,5);
  await completed.getByRole('link',{name:'Track refund #'+newlyApproved.id}).click();
  await activeDetail.getByRole('heading',{name:'Refund #'+newlyApproved.id}).waitFor();await back();

  // Guided not-arrived handoff uses the actual server; no AI is involved.
  if (!(await page.locator('#orders-close').isVisible())) await page.locator('#orders-toggle').click();
  await openRefund(preparing);await choose('not_arrived');await check();
  await page.getByRole('button',{name:'Raise ticket for team'}).waitFor();assert.equal((await list()).length,5);
  await page.getByRole('button',{name:'Raise ticket for team'}).click();await completed.waitFor();
  const newTicket=(await list()).find(r=>r.kind==='ticket'&&r.id!==open.id&&r.id!==closed.id);
  assert(newTicket);assert.equal(newTicket.status,'open');assert.equal((await list()).length,6);
  await completed.getByRole('link',{name:'Track ticket #'+newTicket.id}).click();
  await activeDetail.getByRole('heading',{name:'Ticket #'+newTicket.id}).waitFor();
  const customerReply='Rehearsal: please check the courier ETA.';
  await activeDetail.getByRole('textbox',{name:'Reply to support'}).fill(customerReply);
  await activeDetail.getByRole('button',{name:'Send reply'}).click();await waitForText(activeDetail.getByRole('list',{name:'Ticket replies'}),customerReply);
  const ticket=await detail('ticket',newTicket.id);
  assert.equal(ticket.replies.filter(r=>r.body===customerReply).length,1);
  await page.reload();await waitForText(activeDetail.getByRole('list',{name:'Ticket replies'}),customerReply);
  console.log('PASS: ineligible and duplicate refund previews do not write; read-only refund preview/cancel; approve Rs 40 exactly once; guided ticket creation; customer reply appears after reload.');

  // Explicit local-only staff mode. Approvals, private notes, replies and resolution
  // must be visible (or deliberately hidden) in the customer's true request API.
  await admin.goto(origin+'/admin');
  await admin.getByRole('button',{name:'Approve refund #'+pending.id}).click();
  await admin.getByRole('button',{name:'Approve refund #'+pending.id}).waitFor({state:'detached'});
  assert.equal((await detail('refund',pending.id)).status,'approved');
  await admin.getByRole('button',{name:'Open ticket #'+newTicket.id}).click();
  const adminDetail=admin.locator('#ticket-detail');
  await waitForText(adminDetail.getByRole('list',{name:'Ticket thread'}),customerReply);
  const staffReply='Rehearsal: we have contacted the courier.';
  const secret='Rehearsal staff-only note; never exposed to customers.';
  await adminDetail.getByRole('textbox',{name:/public reply/i}).fill(staffReply);
  await adminDetail.getByRole('button',{name:'Send public reply'}).click();await waitForText(adminDetail.getByRole('list',{name:'Ticket thread'}),staffReply);
  await adminDetail.getByRole('textbox',{name:/private staff note/i}).fill(secret);
  await adminDetail.getByRole('button',{name:'Add private note'}).click();await waitForText(adminDetail.getByRole('list',{name:'Ticket thread'}),secret);
  await adminDetail.getByRole('button',{name:'Resolve ticket'}).click();
  await adminDetail.getByRole('button',{name:'Reopen ticket'}).waitFor();
  await refresh();await waitForText(activeDetail.getByRole('list',{name:'Ticket replies'}),staffReply);
  assert(!(await activeDetail.innerText()).includes(secret));
  assert.equal((await detail('ticket',newTicket.id)).status,'closed');
  await page.reload();await waitForText(activeDetail.getByRole('list',{name:'Ticket replies'}),staffReply);
  assert.equal(await activeDetail.locator('.request-card__top .status-badge').innerText(),'Resolved');
  await back();await waitCount(6);await show('refund',pending.id);
  assert.equal(await activeDetail.locator('.request-card__top .status-badge').innerText(),'Approved');

  const notices=await get('/api/notifications');
  await page.locator('#notifications-toggle').click();
  const mark=page.getByRole('button',{name:/Mark .* as read/}).first();await mark.click();
  await page.waitForFunction(n=>document.querySelector('#notifications-badge').textContent===String(n),notices.unread_count-1);
  assert.equal((await get('/api/notifications')).unread_count,notices.unread_count-1);
  assert.deepEqual(problems,[]);
  console.log('PASS: staff approval visible in customer view; staff sees ticket reply, customer sees public reply not private notes; resolved status survives reload; notification read; no browser/API errors.');
} catch(error) {
  console.error(stdout.slice(-7500)); throw error;
} finally {
  await browser?.close();
  if(server?.exitCode===null){ const exited=once(server,'exit');server.kill('SIGTERM');await exited; }
  await rm(work,{recursive:true,force:true});
}
