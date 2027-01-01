import test from 'node:test';
import assert from 'node:assert/strict';
import { createInboxUi } from './legacy/inbox-ui.js';
import { createFakeDocument, createDeferred } from './fake_dom.mjs';
const detail = id => ({ id, summary: 'Help', status: 'open', customer_id: 1, customer_name: 'A',
 order_id: null, created_at: '2027-01-01T00:00:00Z', assigned_at: null,
 assigned_identity_id: null, assigned_to_me: false, legacy_context: true,
 conversation_messages: [], thread: [], order: null });
for (const privateNote of [false, true]) test(`stale ${privateNote ? 'note' : 'reply'} cannot reopen old ticket`, async () => {
 const doc = createFakeDocument('<section id="ticket-detail"></section>');
 const delayed = createDeferred(); const calls=[];
 const ui=createInboxUi(doc,{api:{getInboxTicket:async id => { calls.push(id);return detail(id);},
 replyTicket:()=>delayed.promise,noteTicket:()=>delayed.promise}});
 await ui.open(1);
 const root=doc.getElementById('ticket-detail');
 const form=root.querySelectorAll('form').at(privateNote ? -1 : -2);
 const input=form.querySelectorAll('textarea')[0];input.value='draft';
 const posting=form.dispatchEvent({type:'submit'});
 await ui.open(2); delayed.resolve({ok:true});await posting;
 assert.match(root.textContent,/Ticket #2/);assert.deepEqual(calls,[1,2]);
});
test('summary preserves reply/note drafts and ignores completion after clear',async()=>{
 const doc=createFakeDocument('<section id="ticket-detail"></section>');const delayed=createDeferred();
 const ui=createInboxUi(doc,{api:{getInboxTicket:async id=>detail(id),summarizeTicket:()=>delayed.promise}});
 await ui.open(1);const root=doc.getElementById('ticket-detail');
 for(const input of root.querySelectorAll('textarea')){input.value='keep';await input.dispatchEvent({type:'input'});}
 await root.querySelectorAll('button').find(b=>b.textContent==='Generate AI summary').click();
 assert.deepEqual(root.querySelectorAll('textarea').map(i=>i.value),['keep','keep']);
 ui.clear();delayed.resolve({summary:'late',label:'AI-generated summary'});
 await new Promise(r=>setTimeout(r,0));assert.equal(root.textContent,'');
});
for(const fail of [false,true]) test(`summary ${fail?'failure':'success'} preserves both drafts`,async()=>{
 const doc=createFakeDocument('<section id="ticket-detail"></section>'); const delayed=createDeferred();
 const ui=createInboxUi(doc,{api:{getInboxTicket:async id=>detail(id),summarizeTicket:()=>delayed.promise}});
 await ui.open(1);const root=doc.getElementById('ticket-detail');
 for(const input of root.querySelectorAll('textarea')){input.value='keep';await input.dispatchEvent({type:'input'});}
 await root.querySelectorAll('button').find(b=>b.textContent==='Generate AI summary').click();
 if(fail)delayed.reject(new Error('offline'));else delayed.resolve({summary:'done',label:'AI-generated summary'});
 await new Promise(r=>setTimeout(r,0));
 assert.deepEqual(root.querySelectorAll('textarea').map(i=>i.value),['keep','keep']);
});
for(const action of ['close','clear']) test(`late reply after ${action} stays closed`,async()=>{
 const doc=createFakeDocument('<section id="ticket-detail"></section>');const delayed=createDeferred();
 const ui=createInboxUi(doc,{api:{getInboxTicket:async id=>detail(id),replyTicket:()=>delayed.promise}});
 await ui.open(1);const root=doc.getElementById('ticket-detail');const form=root.querySelectorAll('form').at(-2);
 form.querySelectorAll('textarea')[0].value='reply';const posting=form.dispatchEvent({type:'submit'});
 ui[action]();delayed.resolve({ok:true});await posting;assert.equal(root.textContent,'');
});

test('stale reply cannot erase a newer draft after reopening the same ticket', async () => {
  const doc = createFakeDocument('<section id="ticket-detail"></section>');
  const delayed = createDeferred();
  const ui = createInboxUi(doc, { api: {
    getInboxTicket: async id => detail(id), replyTicket: () => delayed.promise,
    summarizeTicket: async () => ({ summary: 'done', label: 'AI-generated summary' }),
  } });
  await ui.open(1);
  const root = doc.getElementById('ticket-detail');
  const form = root.querySelectorAll('form').at(-2);
  form.querySelectorAll('textarea')[0].value = 'submitted';
  const posting = form.dispatchEvent({ type: 'submit' });
  await ui.open(1);
  const newer = root.querySelectorAll('textarea')[0];
  newer.value = 'new draft';
  await newer.dispatchEvent({ type: 'input' });
  delayed.resolve({ ok: true });
  await posting;
  await root.querySelectorAll('button').find(b => b.textContent === 'Generate AI summary').click();
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(root.querySelectorAll('textarea')[0].value, 'new draft');
});

for (const privateNote of [false, true]) {
  test(`pending ${privateNote ? 'note' : 'reply'} stays single-flight across summary renders`, async () => {
    const doc = createFakeDocument('<section id="ticket-detail"></section>');
    const delayed = createDeferred();
    const errors = [];
    let posts = 0;
    const send = () => { posts += 1; return delayed.promise; };
    const ui = createInboxUi(doc, { api: {
      getInboxTicket: async id => detail(id), replyTicket: send, noteTicket: send,
      summarizeTicket: async () => ({ summary: 'done', label: 'AI-generated summary' }),
    }, onError: message => errors.push(message) });
    await ui.open(1);
    const root = doc.getElementById('ticket-detail');
    const position = privateNote ? -1 : -2;
    const form = root.querySelectorAll('form').at(position);
    const input = form.querySelectorAll('textarea')[0];
    input.value = 'keep';
    await input.dispatchEvent({ type: 'input' });
    const posting = form.dispatchEvent({ type: 'submit' });
    await root.querySelectorAll('button').find(b => b.textContent === 'Generate AI summary').click();
    await new Promise(resolve => setTimeout(resolve, 0));
    const rebuilt = root.querySelectorAll('form').at(position);
    assert.equal(rebuilt.querySelectorAll('button')[0].disabled, true);
    assert.equal(rebuilt.querySelectorAll('textarea')[0].disabled, true);
    await rebuilt.dispatchEvent({ type: 'submit' });
    assert.equal(posts, 1);
    delayed.reject(new Error('Could not save this message'));
    await posting;
    assert.deepEqual(errors, ['Could not save this message']);
    const recovered = root.querySelectorAll('form').at(position);
    assert.equal(recovered.querySelectorAll('button')[0].disabled, false);
    assert.equal(recovered.querySelectorAll('textarea')[0].value, 'keep');
  });
}
