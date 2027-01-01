import assert from 'node:assert/strict';
import { test } from 'node:test';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'vite';
import { chromium } from 'playwright';

// Bundle the actual component through the application's compiler and exercise it in Chromium.
const root = fileURLToPath(new URL('..', import.meta.url));
const entry = path.join(root, '__refund_test__.jsx');
const artifact = await build({ root, configFile: false, logLevel: 'error', define:{ 'process.env.NODE_ENV':'"production"' },
  plugins: [{ name: 'refund-fixture', resolveId: id => id === entry ? entry : undefined,
    load(id) { if (id === entry) return `
      import React from 'react'; import { createRoot } from 'react-dom/client';
      import Orders from './react/OrdersContent.jsx';
      const now = '2027-01-01T08:00:00Z', meal = {
        id: 21, customer_id: 1, restaurant: 'Demo · Kitchen', status: 'delivered', total: 220,
        delivery_fee: 40, placed_at: now, eta: now, delivered_at: now,
        items: [{ id: 31, name: '<script>literal</script>', qty: 1, price: 180 }] };
      const api = { listOrders: async () => window.empty ? [] : [meal],
        getShowcase: async () => {window.eligibilityReads++; return {eligible:window.eligible};},
        loadShowcase: async () => {window.writes++; if(window.loadError) throw Object.assign(new Error(),{status:window.loadError});
          window.empty=false; return {ok:true};},
        previewRefund: async query => { window.calls.push(query); return { ...query, outcome: 'eligible',
          refund_status: 'approved', amount: 180, message: 'Verified by server', proposal: {token: 'test-proposal'} }; },
        confirmRefund: async token => { window.calls.push(token); if (window.response === 'lost') throw Object.assign(
          new Error('Lost'), { ambiguous:true }); if(window.response === 'expired') throw Object.assign(new Error(), {status:401});
          if(window.response === 'stale') throw Object.assign(new Error(), {status:410});
          if(window.response === 'pending') await new Promise(r => window.finish = r);
          return {result:{ok:true,message:'Simulated refund granted',data:{refund_id:42,refund_status:'approved'}}}; } };
      window.calls=[]; window.refreshes=0; window.expiries=0; window.eligibilityReads=0; window.writes=0;
      const target=createRoot(document.getElementById('app'));
      window.mount=epoch=>target.render(<Orders api={api} auth={{authenticated:true,customer:{id:1}}}
        epoch={epoch} refreshKey={window.refreshes} refresh={()=>{window.refreshes++;window.mount(epoch)}}
        onExpired={()=>{window.expiries++;window.mount(9)}} onClose={()=>{}}/>);
      window.mount(1);
    `; } }], build: { write:false, lib:{ entry, formats:['iife'], name:'RefundTest' } } });
const code = (Array.isArray(artifact) ? artifact[0] : artifact).output.find(f => f.type === 'chunk').code;

test('guided refund: isolated portal, keyboard, selection, same-token retry and auth boundaries', async () => {
  const browser = await chromium.launch({ headless:true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ?
    {executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE} : {}) });
  try {
    const page = await browser.newPage(); page.setDefaultTimeout(5000);
    page.on('pageerror', error => console.error(error.message));
    await page.setContent('<main id="support-workspace"><div id="app"></div></main><div id="refund-dialog-root" hidden></div>');
    await page.addScriptTag({content:code});
    const button = name => page.getByRole('button',{name,exact:true});
    const opener=button('Request a refund for order 21'), dialog=page.getByRole('dialog');
    await opener.click(); await dialog.waitFor();
    assert.equal(await page.locator('#support-workspace').evaluate(e=>e.inert),true);
    assert.equal(await dialog.getByText('<script>literal</script>',{exact:false}).count(),1);
    await page.keyboard.press('Shift+Tab');
    assert.equal(await button('Check eligibility').evaluate(e=>e===document.activeElement),true);
    await page.keyboard.press('Escape'); await dialog.waitFor({state:'hidden'});
    await page.waitForFunction(()=>document.activeElement.classList.contains('order-refund'));
    await opener.click(); await page.locator('#refund-item-31').check(); await button('Check eligibility').click();
    await button('Confirm refund request').waitFor();
    assert.deepEqual(await page.evaluate(()=>window.calls[0]),{order_id:21,reason:'wrong',item_ids:[31]});
    await page.evaluate(()=>window.response='lost'); await button('Confirm refund request').click();
    await button('Retry confirmation').waitFor(); assert.equal(await page.locator('#refund-order').isDisabled(),true);
    await button('Close').click(); await opener.click(); await button('Retry confirmation').waitFor();
    await page.evaluate(()=>window.response='ok'); await button('Retry confirmation').click();
    await dialog.getByText('Simulated refund granted').waitFor();
    assert.equal(await dialog.getByRole('link').getAttribute('href'),'#requests/refund/42');
    assert.deepEqual(await page.evaluate(()=>window.calls.slice(1)),['test-proposal','test-proposal']);
    assert.equal(await page.evaluate(()=>window.refreshes),1);

    await button('Close').click(); await opener.click(); await page.locator('#refund-reason-cold').check();
    await button('Check eligibility').click(); await button('Confirm refund request').waitFor();
    await page.evaluate(()=>window.response='stale'); await button('Confirm refund request').click();
    await dialog.getByText('This preview is no longer available.',{exact:false}).waitFor();
    await button('Check eligibility').click(); await button('Confirm refund request').waitFor();
    await page.evaluate(()=>window.response='expired'); await button('Confirm refund request').click();
    await dialog.waitFor({state:'hidden'}); assert.equal(await page.evaluate(()=>window.expiries),1);

    await opener.click(); await button('Check eligibility').click(); await button('Confirm refund request').waitFor();
    await page.evaluate(()=>window.response='pending'); await button('Confirm refund request').click();
    await page.waitForFunction(()=>typeof window.finish==='function'); await page.evaluate(()=>window.mount(10));
    await dialog.waitFor({state:'hidden'}); await page.evaluate(()=>window.finish());
    assert.equal(await page.evaluate(()=>window.refreshes),1);
  } finally { await browser.close(); }
});

test('sample data requires an eligible empty account and an explicit click; conflicts never write twice', async () => {
  const browser = await chromium.launch({headless:true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ?
    {executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE} : {})});
  try {
    const page=await browser.newPage(); page.setDefaultTimeout(5000);
    await page.setContent('<main id="support-workspace"><div id="app"></div></main><div id="refund-dialog-root" hidden></div>');
    await page.addScriptTag({content:code});
    const cta = page.getByRole('button',{name:'Load sample orders',exact:true});
    await page.locator('.order-card__title').waitFor();
    assert.equal(await cta.count(),0); assert.equal(await page.evaluate(()=>window.eligibilityReads),0);
    await page.evaluate(()=>{window.empty=true;window.eligible=false;window.mount(2);});
    await page.waitForFunction(()=>window.eligibilityReads===1);
    assert.equal(await cta.count(),0); assert.equal(await page.evaluate(()=>window.writes),0);
    await page.evaluate(()=>{window.eligible=true;window.mount(3);}); await cta.waitFor();
    await page.evaluate(()=>{window.loadError=409;}); await cta.click();
    await page.getByText('Sample data is not available for this account.',{exact:false}).waitFor();
    assert.equal(await cta.count(),0); assert.equal(await page.evaluate(()=>window.writes),1);
    await page.evaluate(()=>{window.loadError=0;window.mount(4);}); await cta.click();
    await page.locator('.order-card__title').waitFor();
    assert.equal(await cta.count(),0); assert.equal(await page.evaluate(()=>window.refreshes),1);
    assert.equal(await page.evaluate(()=>window.writes),2);
  } finally { await browser.close(); }
});
