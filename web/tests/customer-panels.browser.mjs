// Exercise the real React components in Chromium with an in-memory API; no account or server writes.
import assert from 'node:assert/strict';
import { before, after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import { build } from 'vite';

const root = fileURLToPath(new URL('..', import.meta.url)), origin = 'http://panels.quickbite.test';
let bundle, browser;
before(async () => {
  const entry = fileURLToPath(new URL('../react/test-panels-entry.jsx', import.meta.url));
  const output = await build({ root, configFile: false, logLevel: 'error', define:{'process.env.NODE_ENV':JSON.stringify('production')},
    plugins: [{ name: 'panel-test-entry', resolveId: id => id.endsWith('/test-panels-entry.jsx') ? entry : null,
      load: id => id === entry ? `
        import React, {useState} from 'react'; import {createRoot} from 'react-dom/client';
        import CustomerPanels from './CustomerPanels.jsx';
        function Fixture() {
          const [id, account]=useState(1), [epoch, changeEpoch]=useState(1), [open,toggle]=useState(false), [count,badge]=useState(0);
          const [refresh,tick]=useState(0), [clearDraft, clear]=useState(false);
          window.changeAccount=(v,forget=false)=>{clear(forget);account(v);changeEpoch(n=>n+1)};
          window.refreshPanels=()=>tick(n=>n+1);
          return <><button id="updates" onClick={()=>toggle(v=>!v)}>Updates: {count}</button>
            <CustomerPanels api={window.api} auth={id ? {authenticated:true,customer:{id}} : null} epoch={epoch}
              onExpired={window.expire} refreshKey={refresh} updatesOpen={open} setUpdatesOpen={toggle} setUnreadCount={badge} clearDraft={clearDraft}/></>;
        }
        createRoot(document.querySelector('main')).render(<Fixture/>);
      ` : null }],
    build: { write: false, lib: { entry, name:'Panels', formats:['es'] } } });
  bundle = output[0].output[0].code;
  browser = await chromium.launch({ headless:true, ...(process.env.PLAYWRIGHT_EXECUTABLE_PATH ? {executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH} : {}) });
});
after(async () => { await browser?.close(); });
async function setup(hash = '') {
  const page = await browser.newPage(); page.setDefaultTimeout(8000); page.on('pageerror', e=>console.error(e));
  await page.addInitScript(() => {
    const stamp='2027-01-01T09:00:00Z', replies=[], state={ marks:0, sends:0, reads:0,expired:0 };
    const ticket={kind:'ticket',id:5,order_id:1003,amount:null,reason:'Missing napkin',status:'open',created_at:stamp};
    const refund={kind:'refund',id:6,order_id:1003,amount:40,reason:'wrong',status:'approved',created_at:stamp};
    const notices=[{id:9,kind:'ticket_reply',request_kind:'ticket',request_id:5,message:'Courier responded',created_at:stamp,read_at:null},
      {id:7,kind:'refund_reviewed',request_kind:'refund',request_id:6,message:'Refund was reviewed',created_at:stamp,read_at:stamp}];
    window.state=state;window.expire=()=>{state.expired++};
    window.api={
      async listRequests({cursor,kind,status}) { return {items:(kind==='refund' ? [refund] : cursor ? [refund] : [ticket])
        .filter(r=>(!kind||r.kind===kind)&&(!status||r.status===status)),next_cursor:!kind&&!cursor?'next':null}; },
      async getRequest(kind,id){state.reads++;return {...(kind==='refund'?refund:ticket),id,replies:[...replies],events:[],legacy_history:false};},
      async replyToTicket(id,body){state.sends++;if(window.delayReply) await new Promise(resolve=>window.releaseReply=resolve);
        const reply={id:state.sends,author_type:'customer',body,created_at:stamp};replies.push(reply);
        if (window.uncertain) throw Object.assign(new Error(),{ambiguous:true}); return reply;},
      async listNotifications({cursor}) {return {items:cursor?[notices[1]]:[notices[0]],next_cursor:cursor?null:'next',unread_count:notices.filter(n=>!n.read_at).length};},
      async markNotificationRead(id){state.marks++;const n=notices.find(n=>n.id===id);n.read_at=stamp;return {id,read_at:stamp,unread_count:0};}
    };
  });
  await page.route(origin + '/**', route => route.request().url().endsWith('/bundle.js') ?
    route.fulfill({ contentType:'text/javascript',body:bundle }) :
    route.fulfill({ contentType:'text/html',body:'<!doctype html><main></main><script type="module" src="/bundle.js"></script>' }));
  await page.goto(origin+'/'+hash);await page.locator('#requests-list .request-card').first().waitFor({state:'attached'});return page;
}

test('request filters, pager, deep links and back follow the accessible UI',async()=>{
  const p=await setup();try{
    await p.getByRole('button',{name:'Load more requests'}).click();
    await p.waitForFunction(()=>document.activeElement?.textContent==='View refund #6');
    await p.getByRole('link',{name:'View refund #6'}).click();await p.getByRole('heading',{name:'Request history'}).waitFor();
    await p.waitForFunction(()=>document.activeElement?.textContent==='Refund #6');
    assert.match(await p.locator('#request-detail').innerText(),/Wrong item/);
    await p.getByRole('link',{name:'Back to list'}).click();await p.waitForFunction(()=>document.activeElement?.id==='requests-title');
    await p.getByLabel('Request type').selectOption('ticket');
    await p.waitForFunction(()=>document.querySelectorAll('#requests-list .request-card').length===1);
    assert.equal(await p.locator('#requests-filter-status option[value="approved"]').isDisabled(),true);
  } finally {await p.close();}
});
test('draft survives refresh and same-user reauth; sends once; account switches discard it',async()=>{
  const p=await setup('#requests/ticket/5');try{
    const input=p.getByLabel('Reply to support');
    await input.fill('Any update?');await p.locator('#requests-refresh').click();
    await p.waitForFunction(()=>window.state.reads>=2);assert.equal(await input.inputValue(),'Any update?');
    await p.locator('#updates').click();assert.equal(await p.locator('#notifications-list .request-detail-link').getAttribute('target'),'_blank');
    await p.evaluate(()=>window.changeAccount(null));await input.waitFor({state:'hidden'});
    await p.evaluate(()=>window.changeAccount(1));await input.waitFor();assert.equal(await input.inputValue(),'Any update?');
    await p.evaluate(()=>window.delayReply=true);await p.getByRole('button',{name:'Send reply'}).click();
    await p.locator('.request-reply').evaluate(form=>form.requestSubmit());assert.equal(await p.evaluate(()=>state.sends),1);
    await p.evaluate(()=>window.releaseReply());await p.getByRole('list',{name:'Ticket replies'}).waitFor();
    assert.equal(await input.inputValue(),'');await input.fill('Private Draft');await p.evaluate(()=>window.changeAccount(2));
    await p.waitForFunction(()=>document.querySelector('#request-detail textarea')?.value==='');
  } finally {await p.close();}
});
test('uncertain reply waits for a read-only refresh and does not double post',async()=>{
  const p=await setup('#requests/ticket/5');try{
    await p.getByLabel('Reply to support').fill('Please confirm');await p.evaluate(()=>window.uncertain=true);
    await p.getByRole('button',{name:'Send reply'}).click();await p.getByText('Delivery could not be confirmed.',{exact:false}).waitFor();
    assert.equal(await p.getByRole('button',{name:'Send reply'}).isDisabled(),true);
    await p.locator('#requests-refresh').click();await p.getByRole('list',{name:'Ticket replies'}).waitFor();
    assert.equal(await p.getByLabel('Reply to support').inputValue(),'');assert.equal(await p.evaluate(()=>state.sends),1);
  } finally {await p.close();}
});
test('a committed uncertain reply is reconciled after same-customer session renewal',async()=>{
  const p=await setup('#requests/ticket/5');try{
    const input=p.getByLabel('Reply to support'), send=p.getByRole('button',{name:'Send reply'});
    await input.fill('Committed before the connection failed');await p.evaluate(()=>window.uncertain=true);
    await send.click();await p.getByText('Delivery could not be confirmed.',{exact:false}).waitFor();
    assert.equal(await send.isDisabled(),true);
    await p.evaluate(()=>window.changeAccount(null));await input.waitFor({state:'hidden'});
    await p.evaluate(()=>window.changeAccount(1));
    await p.getByRole('list',{name:'Ticket replies'}).getByText('Committed before the connection failed',{exact:true}).waitFor();
    assert.equal(await input.inputValue(),'');assert.equal(await p.evaluate(()=>state.sends),1);
    await p.locator('.request-reply').evaluate(form=>form.requestSubmit());
    assert.equal(await p.evaluate(()=>state.sends),1);
    await input.fill('Private next draft');await send.click();
    await p.getByText('Delivery could not be confirmed.',{exact:false}).waitFor();
    await p.evaluate(()=>window.changeAccount(2));
    await p.waitForFunction(()=>document.querySelector('#request-detail textarea')?.value==='');
    assert.equal(await send.isDisabled(),false);
  } finally {await p.close();}
});
test('in-flight reply remains locked through same-customer session renewal',async()=>{
  const p=await setup('#requests/ticket/5');try{
    const input=p.getByLabel('Reply to support'), send=p.getByRole('button',{name:'Send reply'});
    await input.fill('Pending reply');await p.evaluate(()=>window.delayReply=true);await send.click();
    await p.waitForFunction(()=>Boolean(window.releaseReply));
    await p.evaluate(()=>window.changeAccount(null));await input.waitFor({state:'hidden'});
    await p.evaluate(()=>window.changeAccount(1));await input.waitFor();
    assert.equal(await send.isDisabled(),true);
    await p.locator('.request-reply').evaluate(form=>form.requestSubmit());
    assert.equal(await p.evaluate(()=>state.sends),1);
    await p.evaluate(()=>window.releaseReply());
    await p.getByRole('list',{name:'Ticket replies'}).getByText('Pending reply',{exact:true}).waitFor();
    assert.equal(await input.inputValue(),'');assert.equal(await send.isDisabled(),false);
    assert.equal(await p.evaluate(()=>state.sends),1);
  } finally {await p.close();}
});
test('a pre-commit snapshot on renewal cannot unlock an uncertain reply',async()=>{
  const p=await setup('#requests/ticket/5');try{
    const input=p.getByLabel('Reply to support'), send=p.getByRole('button',{name:'Send reply'});
    await input.fill('Reply with delayed acknowledgement');
    await p.evaluate(()=>{
      window.delayReply=true;window.uncertain=true;
      const post=api.replyToTicket;
      api.replyToTicket=async(...args)=>{try{return await post(...args);}finally{window.replyFinished=true;}};
    });
    await send.click();await p.waitForFunction(()=>Boolean(window.releaseReply));
    await p.evaluate(()=>window.changeAccount(null));await input.waitFor({state:'hidden'});
    await p.evaluate(()=>{
      const get=api.getRequest;
      api.getRequest=async(...args)=>{
        const snapshot=await get(...args);
        if(!window.releaseSnapshot) await new Promise(resolve=>window.releaseSnapshot=resolve);
        return snapshot;
      };
      window.changeAccount(1);
    });
    await p.waitForFunction(()=>Boolean(window.releaseSnapshot));
    await p.evaluate(()=>window.releaseReply());await p.waitForFunction(()=>window.replyFinished);
    await p.evaluate(()=>window.releaseSnapshot());await input.waitFor();
    assert.equal(await send.isDisabled(),true);
    await p.getByText('Delivery could not be confirmed.',{exact:false}).waitFor();
    await p.locator('#requests-refresh').click();
    await p.getByRole('list',{name:'Ticket replies'}).getByText('Reply with delayed acknowledgement',{exact:true}).waitFor();
    assert.equal(await input.inputValue(),'');assert.equal(await p.evaluate(()=>state.sends),1);
  } finally {await p.close();}
});
test('updates support pagination, explicit read receipt, and same-fragment detail reload without re-posting',async()=>{
  const p=await setup('#requests/ticket/5');try{
    await p.getByRole('button',{name:'Updates: 1'}).click();
    await p.getByRole('button',{name:'Load older updates'}).click();await p.locator('#notifications-list .request-card').nth(1).waitFor();
    const reads=await p.evaluate(()=>state.reads);
    await p.getByRole('link',{name:'View ticket #5',exact:true}).first().click();await p.waitForFunction(n=>window.state.reads>n,reads);
    await p.getByRole('button',{name:'Mark ticket #5 update as read'}).click();
    await p.getByRole('button',{name:'Updates: 0'}).waitFor();assert.equal(await p.evaluate(()=>state.marks),1);
    assert.equal(await p.locator('#notifications-list .request-card').count(),2);
  } finally {await p.close();}
});
test('a slower previous request cannot replace the open ticket or reveal it after sign-out',async()=>{
  const p=await setup();try{
    await p.evaluate(()=>{
      const get=window.api.getRequest;
      window.api.getRequest=async(kind,id)=>{
        if (id===7) await new Promise(resolve=>window.releaseStale=resolve);
        return {...await get(kind,id),reason:'detail-'+id};
      };
      location.hash='#requests/ticket/7';
    });
    await p.waitForFunction(()=>Boolean(window.releaseStale));
    await p.evaluate(()=>location.hash='#requests/ticket/8');await p.getByText('detail-8',{exact:true}).waitFor();
    await p.evaluate(()=>window.releaseStale());
    assert.equal(await p.locator('#request-detail h3').textContent(),'Ticket #8');
    await p.evaluate(()=>{window.releaseStale=null;location.hash='#requests/ticket/7';});
    await p.waitForFunction(()=>Boolean(window.releaseStale));await p.evaluate(()=>window.changeAccount(null));
    await p.getByText('Sign in to see your requests.').waitFor();await p.evaluate(()=>window.releaseStale());
    assert.equal(await p.locator('#requests-list .request-card, #request-detail .request-card, #notifications-list .request-card').count(),0);
  } finally {await p.close();}
});
test('a read resolving after marking an update cannot restore the stale unread badge',async()=>{
  const p=await setup();try{
    await p.getByRole('button',{name:'Updates: 1'}).click();
    await p.evaluate(()=>{
      const get=window.api.listNotifications;
      window.api.listNotifications=async options=> {
        const stale=JSON.parse(JSON.stringify(await get(options)));
        await new Promise(resolve=>window.releasePoll=resolve);return stale;
      };
    });
    await p.locator('#notifications-refresh').click();await p.waitForFunction(()=>Boolean(window.releasePoll));
    await p.getByRole('button',{name:'Mark ticket #5 update as read'}).click();
    await p.getByRole('button',{name:'Updates: 0'}).waitFor();await p.evaluate(()=>window.releasePoll());
    assert.equal(await p.locator('#notifications-list .notification-unread').count(),0);
    assert.equal(await p.locator('#updates').textContent(),'Updates: 0');
    assert.equal(await p.evaluate(()=>state.marks),1);
  } finally {await p.close();}
});
