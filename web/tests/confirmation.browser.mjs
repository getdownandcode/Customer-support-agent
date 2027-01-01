import assert from 'node:assert/strict';
import test from 'node:test';
import {mountApp, withPage, now} from './fixtures/browser.mjs';

const conversation = 'two-tab-confirmation';
const viewport = {width:1120, height:800};
const input = page => page.getByRole('textbox', {name:'Message', exact:true});
async function send(page, text) {
  await input(page).fill(text);
  await page.getByRole('button', {name:'Send message'}).click();
  await page.getByText('Reply received.', {exact:true}).waitFor();
}

test('React binds Yes/No to the displayed proposal across two tabs, re-proposal, and reload', () => withPage(viewport, async page => {
  let rows = [], active = null;
  const writes = [];
  const setup = async target => {
    await target.addInitScript(id => localStorage.setItem('quickbite.conversation_id.customer.1', id), conversation);
    return mountApp(target, {emptyHistory:true, api:{
      ['GET /api/chat/' + conversation]: ({json}) => json(rows),
      'POST /api/chat/stream': ({request,route}) => {
        const body = request.postDataJSON(); writes.push(body);
        let reply, proposal = null;
        if (body.message.startsWith('Cancel')) {
          proposal = {tool:'cancel_order',arguments:{order_id:1003}};
          reply = 'Please confirm: cancel order #1003?';
        } else if (body.message.startsWith('Refund')) {
          proposal = {tool:'request_refund',arguments:{order_id:1004,reason:'cold'}};
          reply = 'Please confirm: request a refund for order #1004?';
        } else if (body.pending_action_id !== active?.proposed_at_message_id) {
          proposal = active;
          reply = 'No changes were made. Review this request: refund order #1004?';
        } else {
          reply = body.message === 'No' ? 'Pending refund cancelled. No changes were made.' : 'Confirmed order #1004.';
        }
        rows.push({id:rows.length+1,role:'user',content:body.message,conversation_id:conversation,created_at:now,meta_json:{}});
        const id=rows.length+1;
        active=proposal ? {...proposal,proposed_at_message_id:id} : null;
        rows.push({id,role:'assistant',content:reply,conversation_id:conversation,created_at:now,
          meta_json:{pending_action:active,sources:[],actions:[]}});
        return route.fulfill({contentType:'text/event-stream',body:'event: result\ndata: '+JSON.stringify({
          reply,sources:[],actions:[],pending_action_id:active?.proposed_at_message_id ?? null,
        })+'\n\n'});
      },
    }});
  };
  const errorsA = await setup(page);
  await send(page,'Cancel order #1003');
  const other = await page.context().browser().newPage({viewport});
  other.setDefaultTimeout(7000);
  try {
    const errorsB = await setup(other);
    await send(other,'Refund order #1004 instead');
    await send(page,'Yes');
    assert.equal(writes[2].pending_action_id,2,'stale tab must send the prompt it saw, not newer tab proposal 4');
    await page.getByText('No changes were made. Review this request: refund order #1004?',{exact:true}).waitFor();
    assert.equal(writes.length,3,'stale reply must not auto-confirm the re-proposal');
    assert.equal(await input(page).inputValue(),'');
    // Reload restores the current server-generated proposal ID from history metadata.
    await page.reload();
    await page.waitForFunction(() => !document.querySelector('#chat-input').disabled);
    await send(page,'No');
    assert.equal(writes[3].pending_action_id,6);
    assert.equal(writes[3].message,'No','the ID must not be inserted in visible message text');
    assert.equal(active,null);
    assert.deepEqual(errorsA,[]); assert.deepEqual(errorsB,[]);
  } finally { await other.close(); }
}));
