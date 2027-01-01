import assert from 'node:assert/strict';
import test from 'node:test';
import { createApi } from '../api.js';

for (const read of ['orders','history']) test(read + ': a late 401 from a previous account does not clear the current token', async () => {
  let generation = 0, finish;
  const seen = [];
  const api = createApi(async (p, options) => {
    if (p === '/api/auth/me') {
      const id = ++generation;
      return Response.json({authenticated:true,local_demo:false,role:'customer',
        customer:{id,name:'Synthetic '+id},csrf_token:'tab-'+id,login_url:'/auth/login',auth_configured:true});
    }
    seen.push({token: options.headers['X-CSRF-Token'],cache:options.cache});
    if (seen.length === 1) return new Promise(resolve => { finish = resolve; });
    return Response.json([]);
  });
  const fetch = () => read === 'orders' ? api.listOrders() : api.getHistory('example');
  await api.getMe();
  const previous = fetch(); await api.getMe();
  finish(Response.json({detail:'Session changed.'},{status:401}));
  await assert.rejects(previous,e => e.status === 401 && e.sessionExpired === false);
  assert.deepEqual(await fetch(),[]);
  assert.deepEqual(seen,[{token:'tab-1',cache:'no-store'},{token:'tab-2',cache:'no-store'}]);
});

test('a 2xx reply/note with an invalid body is ambiguous, not a failed write',async () => {
  let writes = 0;
  const api = createApi(async (_path, req) => { assert.equal(req.method, 'POST'); writes++; return Response.json({ok:true}); });
  for (const name of ['replyToTicket','replyTicket','noteTicket']) {
    await assert.rejects(api[name](9,'synthetic'),e => e.status === 200 && e.ambiguous);
  }
  assert.equal(writes,3,'one deliberate POST per distinct method; no automatic resubmission');
});

test('only unconfirmed gateway errors hold ticket writes for read-back', async () => {
  for (const status of [502, 503, 504, 401, 403, 422]) {
    const api = createApi(async () => Response.json({detail:'Synthetic upstream response'},{status}));
    for (const method of ['replyToTicket', 'replyTicket', 'noteTicket']) {
      await assert.rejects(api[method](9,'synthetic'), e => e.status === status && e.ambiguous === (status >= 500));
    }
    await assert.rejects(api.claimTicket(9), e => e.status === status && !e.ambiguous);
  }
});
