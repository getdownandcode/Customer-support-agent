import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError, createApi } from '../api.js';

test('same-session showcase eligibility and explicit setup never trust a client customer ID', async () => {
  const sent = [];
  const api = createApi(async (url, options) => {
    sent.push([url, options]);
    return Response.json(url.endsWith('/me') ? { authenticated:true, local_demo:false, role:'customer',
      customer:{id:7,name:'Tester'}, csrf_token:'session-token', login_url:'/auth/login', auth_configured:true }
      : options.method === 'POST' ? {ok:true} : {eligible:true});
  });
  await api.getMe();
  assert.deepEqual(await api.getShowcase(),{eligible:true}); assert.deepEqual(await api.loadShowcase(),{ok:true});
  for (const [url, init] of sent.slice(1)) {
    assert.equal(url,'/api/orders/showcase'); assert.equal(init.headers['X-CSRF-Token'],'session-token');
    assert.equal(init.body,undefined); assert.equal(init.cache,'no-store');
  }
  assert.deepEqual(sent.slice(1).map(([,init])=>init.method),['GET','POST']);
});

test('malformed showcase results are never treated as eligibility or committed writes', async () => {
  const api = createApi(async () => Response.json({eligible:'yes',ok:false}));
  await assert.rejects(api.getShowcase(), ApiError); await assert.rejects(api.loadShowcase(),ApiError);
});
