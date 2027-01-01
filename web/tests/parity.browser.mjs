// Regression coverage for uncertain writes through the actual React build and API adapter.
import assert from 'node:assert/strict';
import test from 'node:test';
import { mountApp, withPage, now, order, refund } from './fixtures/browser.mjs';

const viewport = { width: 1120, height: 800 };
const conversation = 'recovery-fixture', question = 'Cancel my latest order';
const turn = [
  { role: 'user', content: question },
  { role: 'assistant', content: 'Order **#1003** has been cancelled.' },
].map((message, i) => ({ ...message, id: i + 10, conversation_id: conversation, created_at: now, meta_json: {} }));
const dropped = route => route.fulfill({ contentType: 'text/event-stream',
  body: 'event: status\ndata: {"message":"Checking your order…"}\n\n' });

async function chat(page, history, extraApi = {}) {
  const calls = { reads: 0, writes: [], orders: 0 };
  await page.addInitScript(id => localStorage.setItem('quickbite.conversation_id.customer.1', id), conversation);
  const unexpected = await mountApp(page, { emptyHistory: true, api: {
    ['GET /api/chat/' + conversation]: async ({ json }) => {
      const nth = ++calls.reads;
      return nth === 1 ? json([]) : history(nth, json);
    },
    'POST /api/chat/stream': ({ route, request }) => {
      calls.writes.push(request.postDataJSON());
      return dropped(route);
    },
    'GET /api/orders': ({ json }) => { calls.orders++; return json([order]); },
    ...extraApi,
  } });
  const input = page.getByRole('textbox', { name: 'Message', exact: true });
  await input.fill(question);
  await page.getByRole('button', { name: 'Send message' }).click();
  return { input, send: page.locator('#chat-send'), calls, unexpected };
}

test('lost result: delayed history holds every control, then renders a committed turn once and refreshes orders', () =>
  withPage(viewport, async page => {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const { input, send, calls, unexpected } = await chat(page, async (_, json) => { await gate; return json(turn); });
    try {
      await page.getByText('Checking whether your message was saved…', { exact: true }).waitFor();
      assert.ok(await input.isDisabled() && await send.isDisabled());
      assert.ok(await page.locator('[data-sample-question]').evaluateAll(buttons => buttons.length > 0 && buttons.every(b => b.disabled)));
      assert.equal(await page.locator('#chat-form').getAttribute('aria-busy'), 'true');
      await page.locator('#chat-form').evaluate(form => form.requestSubmit());
    } finally { release(); }
    await page.getByText('Reply recovered from conversation history.', { exact: true }).waitFor();
    await page.locator('#chat-log strong').getByText('#1003', { exact: true }).waitFor();
    assert.equal(await page.locator('#chat-log article').count(), 2);
    assert.equal(await input.inputValue(), '');
    assert.ok(await input.isEnabled() && await send.isDisabled());
    await page.getByRole('button', {name:'Orders',exact:true}).click();
    await page.getByRole('heading', {name:'Order #1004'}).waitFor();
    assert.equal(calls.orders, 2);
    assert.deepEqual([calls.reads, calls.writes.length], [2, 1]);
    assert.deepEqual(unexpected, []);
  }));

test('lost result: unchanged history offers an explicit retry, preserves the draft, and never resends automatically', () =>
  withPage(viewport, async page => {
    const { input, send, calls, unexpected } = await chat(page, (_, json) => json([]));
    await page.getByText(/No new reply was saved/).waitFor();
    assert.equal(await input.inputValue(), question);
    assert.ok(await input.isEnabled() && await send.isEnabled());
    assert.equal(await page.locator('#chat-log article').count(), 0);
    assert.deepEqual([calls.reads, calls.writes.length], [2, 1]);
    assert.deepEqual(unexpected, []);
  }));

for (const outcome of ['unchanged', 'committed']) {
  test('failed history: GET-only reload reconciles ' + outcome + ' turn without a second write', () =>
    withPage(viewport, async page => {
      const { input, send, calls, unexpected } = await chat(page, (nth, json) =>
        nth === 2 ? json({ detail: 'History temporarily unavailable.' }, 503) : json(outcome === 'committed' ? turn : []));
      const reload = page.getByRole('button', {name:'Reload conversation'});
      await reload.waitFor();
      assert.ok(await input.isDisabled() && await send.isDisabled());
      assert.equal(await input.inputValue(), question);
      await page.locator('#chat-form').evaluate(form => form.requestSubmit());
      await reload.click();
      await page.waitForFunction(() => document.querySelector('#chat-input')?.disabled === false);
      const committed = outcome === 'committed';
      assert.equal(await page.locator('#chat-log article').count(), committed ? 2 : 0);
      assert.equal(await input.inputValue(), committed ? '' : question, 'only an uncommitted draft should remain ready to retry');
      assert.equal(await send.isDisabled(), committed);
      assert.deepEqual([calls.reads, calls.writes.length], [3, 1]);
      assert.deepEqual(unexpected, []);
    }));
}

test('an incomplete turn stays locked across reloads, then clears only when its reply arrives', () =>
  withPage(viewport, async page => {
    const { input, send, calls, unexpected } = await chat(page, (nth, json) => json(nth < 4 ? turn.slice(0, 1) : turn));
    const reload = page.getByRole('button', {name:'Reload conversation'});
    await reload.waitFor();
    assert.equal(await page.getByRole('button',{name:'Discard draft and continue'}).count(), 0);
    await reload.click();
    await page.getByRole('button',{name:'Discard draft and continue'}).waitFor();
    assert.ok(await input.isDisabled() && await send.isDisabled());
    assert.equal(await input.inputValue(), question);
    await reload.click();
    await page.getByText('Reply recovered from conversation history.').waitFor();
    assert.equal(await input.inputValue(), '');
    assert.equal(await page.locator('#chat-log article').count(), 2);
    assert.deepEqual([calls.reads, calls.writes.length], [4, 1]);
    assert.deepEqual(unexpected, []);
  }));

test('an unrelated saved turn is not attributed to this draft; only confirmed discard unlocks it and never posts', () =>
  withPage(viewport, async page => {
    const unrelated = [{...turn[0], content:'Where is my order?'}, {...turn[1], content:'Preparing.'}];
    const { input, send, calls, unexpected } = await chat(page, (_, json) => json(unrelated));
    const reload = page.getByRole('button', {name:'Reload conversation'});
    await reload.click();
    const discard = page.getByRole('button', {name:'Discard draft and continue'});
    await discard.waitFor();
    assert.ok(await input.isDisabled() && await send.isDisabled());
    page.once('dialog', dialog => dialog.dismiss());
    await discard.click();
    assert.equal(await input.inputValue(), question);
    assert.ok(await input.isDisabled());
    page.once('dialog', dialog => dialog.accept());
    await discard.click();
    await page.getByText('Draft discarded.', {exact:true}).waitFor();
    assert.ok(await input.isEnabled() && await send.isDisabled());
    assert.equal(await input.inputValue(), '');
    assert.equal(await page.locator('#chat-log article').count(), 2);
    assert.deepEqual([calls.reads, calls.writes.length], [3, 1]);
    assert.deepEqual(unexpected, []);
  }));

test('expired reconciliation is bound to its customer: a different sign-in never sees the pending draft or old history', () =>
  withPage(viewport, async page => {
    let id = 1;
    const { input, calls, unexpected } = await chat(page, (_, json) => json({ detail:'Session expired' }, 401), {
      'GET /api/auth/me': ({ json }) => json({ authenticated:true, local_demo:false, role:'customer',
        customer:{id,name:'Customer ' + id}, csrf_token:'session-' + id, login_url:'/auth/login', auth_configured:true }),
    });
    await page.getByText('Your session has expired', {exact:true}).waitFor();
    assert.equal(await input.inputValue(), question);
    id = 2;
    await page.locator('#auth-panel-retry').click();
    await page.waitForFunction(() => document.querySelector('#account-name')?.textContent === 'Customer 2'
      && !document.querySelector('#chat-input').disabled);
    assert.equal(await input.inputValue(), '');
    assert.equal(await page.locator('#chat-log article').count(), 0);
    assert.deepEqual([calls.reads, calls.writes.length], [2, 1]);
    assert.deepEqual(unexpected, []);
  }));

const staffTicket = { id: 4, customer_id: 1, customer_name: 'Demo Customer', order_id: null,
  summary: 'Delivery question', status: 'open', created_at: now, origin_conversation_id: null,
  legacy_context: true, assigned_identity_id: null, assigned_at: null, assigned_to_me: false };
for (const outcome of ['approved, refresh fails', 'already reviewed']) {
  test('staff refund decision: ' + outcome + '; retrying the list does not replay the decision', () =>
    withPage(viewport, async page => {
      let refundReads = 0, ticketReads = 0;
      const writes = [];
      const stale = outcome === 'already reviewed';
      const unexpected = await mountApp(page, {path:'/admin', role:'staff', api:{
        'GET /api/admin/refunds': ({ json }) => {
          if (++refundReads === 1) return json([refund]);
          return !stale && refundReads === 2 ? json({detail:'Refund service unavailable'},503) : json([]);
        },
        'GET /api/admin/support/tickets': ({ json }) => { ticketReads++; return json([staffTicket]); },
        'POST /api/admin/refunds/1': ({ json, request }) => {
          writes.push(request.postDataJSON());
          return stale ? json({detail:'Refund already reviewed.'},409) : json({ok:true,message:'Refund #1 approved.',data:{refund_id:1}});
        },
      }});
      await page.getByRole('button',{name:'Approve refund #1'}).click();
      await page.locator('#admin-error').waitFor();
      const feedback = page.locator('#admin-feedback');
      if (!stale) {
        assert.equal(await feedback.innerText(), 'Refund #1 approved.');
        assert.match(await page.locator('#admin-error').innerText(), /could not be refreshed/i);
        assert.match(await page.locator('#refunds-error').innerText(), /Refund service unavailable/);
      } else {
        assert.ok(await feedback.isHidden());
        assert.match(await page.locator('#admin-error').innerText(), /already reviewed/i);
      }
      assert.equal(await page.getByRole('button',{name:'Approve refund #1'}).count(), 0);
      assert.ok(await page.getByRole('button',{name:'Open ticket #4'}).isEnabled());
      assert.deepEqual([refundReads, ticketReads], [2, 2]);
      const refreshed = page.waitForResponse(response => new URL(response.url()).pathname === '/api/admin/refunds');
      await page.getByRole('button', {name:'Refresh lists'}).click();
      await refreshed;
      await page.getByText(/No pending refunds/).waitFor();
      assert.ok(await page.locator('#admin-error').isHidden() && await feedback.isHidden());
      assert.deepEqual([refundReads, ticketReads], [3, 3]);
      assert.deepEqual(writes, [{decision:'approved'}]);
      assert.deepEqual(unexpected, []);
    }));
}
