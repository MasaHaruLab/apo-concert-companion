import test from 'node:test';
import assert from 'node:assert/strict';
import { scryptSync, createHmac } from 'node:crypto';
import { makeHandler, cookieValid } from '../src/concert_master/online/action.mjs';
const env = { CM_GITHUB_ACTION_TOKEN:'fixture-only', CM_SESSION_SECRET:'fixture-session', CM_OWNER_HASH: `fixture-salt:${scryptSync('fixture-password', 'fixture-salt', 32).toString('hex')}` };
const id = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
const expiry = String(Date.now() + 100000);
const cookie = `cm_owner=${expiry}.${createHmac('sha256',env.CM_SESSION_SECRET).update(expiry).digest('hex')}`;
const c1 = '2026-02-12-gavrylyuk-rach-3', c2 = '2026-02-19-best-of-brahms';
async function invoke(handler, body, { method='POST', authenticated=true, origin='https://your-site.example', url='/api/action' }={}) {
  const result = {headers:{}};
  const res = {setHeader(k,v){result.headers[k]=v;},status(code){result.code=code;return this;},json(body){result.body=body;},end(){result.ended=true;}};
  await handler({method,url,body,headers:{origin, 'content-type':'application/json', cookie:authenticated ? cookie : ''}},res);
  return result;
}
test('anonymous and foreign-origin requests never dispatch',async()=>{
  const handler=makeHandler({env,fetcher:()=>{throw Error('must not call');}});
  assert.equal((await invoke(handler,{action:'season',request_id:id},{authenticated:false})).code,401);
  assert.equal((await invoke(handler,{action:'season',request_id:id},{origin:'https://other.example'})).code,403);
  assert.equal(cookieValid('cm_owner=9999999999999999.fake',env),false);
});
test('login issues an HttpOnly scoped cookie',async()=>{
  const handler=makeHandler({env}); const r=await invoke(handler,{password:'fixture-password'},{url:'/api/action?session=login',authenticated:false});
  assert.equal(r.code,200); assert.match(r.headers['Set-Cookie'],/HttpOnly; Secure; SameSite=Strict; Path=\/api/); assert.deepEqual(r.body,{authenticated:true});
});
test('dispatch fixes repository branch and workflow',async()=>{
  let call; const handler=makeHandler({env,fetcher:async(url,opts)=>{
    if (!opts.method) return {ok:true,status:200,json:async()=>({workflow_runs:[]})};
    call={url,opts};return {ok:true,status:204};}});
  const r=await invoke(handler,{action:'season',request_id:id,repo:'evil/repo',ref:'evil'});
  assert.equal(r.code,202); assert.equal(call.url,'https://api.github.com/repos/your-name/concert-master/actions/workflows/season-check.yml/dispatches'); assert.equal(JSON.parse(call.opts.body).ref,'main');
  assert.ok(!JSON.stringify(r.body).includes(env.CM_GITHUB_ACTION_TOKEN));
});
test('the retired single-concert writing action is refused before any dispatch',async()=>{
  const handler=makeHandler({env,loadIndex:async()=>({concerts:[{id:'2026-10-15-beethoven'}]}),fetcher:()=>{throw Error('must not dispatch');}});
  assert.equal((await invoke(handler,{action:'writing',request_id:id,concert_id:'2026-10-15-beethoven'})).code,400);
});
test('collection rejects empty, injected, duplicate and unknown ids before dispatch',async()=>{
  for (const concert_ids of [[], [c1,c1], ['2026-02-12-x;rm-rf'], ['2027-01-01-not-in-catalog']]) {
    let calls=0; const handler=makeHandler({env,loadIndex:async()=>({concerts:[{id:c1},{id:c2}]}),fetcher:async()=>{calls++;return {ok:true,status:200,json:async()=>({workflow_runs:[]})};}});
    const r=await invoke(handler,{action:'collection',request_id:id,concert_ids}); assert.ok([400,409].includes(r.code)); assert.equal(calls,concert_ids[0] === '2027-01-01-not-in-catalog' ? 0 : 0);
  }
});
test('collection accepts a maximum-size JSON request and rejects non-object request bodies',async()=>{
  const ids=Array.from({length:12},(_,n)=>`2026-02-${String(n + 1).padStart(2,'0')}-concert-${'x'.repeat(80 - String(n).length)}${n}`);
  const handler=makeHandler({env,loadIndex:async()=>({concerts:ids.map(id=>({id}))}),fetcher:async(url,opts)=>opts.method === 'POST' ? {ok:true,status:204} : {ok:true,status:200,json:async()=>({workflow_runs:[]})}});
  const body=JSON.stringify({action:'collection',request_id:id,concert_ids:ids}); assert.ok(body.length > 1024 && body.length < 4096);
  assert.equal((await invoke(handler,body)).code,202);
  assert.equal((await invoke(handler,[])).code,400);
});
test('collection does not duplicate active work and dispatches only fixed workflow',async()=>{
  let calls=[]; const handler=makeHandler({env,loadIndex:async()=>({concerts:[{id:c1},{id:c2}]}),fetcher:async(url,opts)=>{calls.push({url,opts});return {ok:true,status:200,json:async()=>({workflow_runs:[{status:'in_progress'}]})};}});
  const already=await invoke(handler,{action:'collection',request_id:id,concert_ids:[c1,c2]}); assert.equal(already.code,409); assert.match(already.body.error,/已有一篇草稿正在准备/); assert.equal(calls.length,1);
  calls=[]; const empty=makeHandler({env,loadIndex:async()=>({concerts:[{id:c1},{id:c2}]}),fetcher:async(url,opts)=>{calls.push({url,opts});return opts.method === 'POST' ? {ok:true,status:204} : {ok:true,status:200,json:async()=>({workflow_runs:[]})};}});
  const r=await invoke(empty,{action:'collection',request_id:id,concert_ids:[c1,c2]}); assert.equal(r.code,202); assert.match(calls[1].url,/collection-write\.yml\/dispatches$/); assert.deepEqual(JSON.parse(calls[1].opts.body).inputs.concert_ids, JSON.stringify([c1,c2]));
});
test('old run does not complete current request and GET exposes no logs',async()=>{
  const handler=makeHandler({env,fetcher:async()=>({ok:true,status:200,json:async()=>({workflow_runs:[{display_title:'collection:other',status:'completed',conclusion:'success',logs_url:'private'}]})})});
  const r=await invoke(handler,null,{method:'GET',url:`/api/action?action=collection&request_id=${id}`}); assert.deepEqual(r.body,{state:'queued'});
});
test('upstream errors never expose response bodies or credentials',async()=>{
  const handler=makeHandler({env,fetcher:async()=>{throw Error(env.CM_GITHUB_ACTION_TOKEN);}});
  const r=await invoke(handler,{action:'season',request_id:id}); assert.equal(r.code,502); assert.ok(!JSON.stringify(r.body).includes(env.CM_GITHUB_ACTION_TOKEN));
});
test('season GET correlates queued, running, done and failed states',async()=>{
  for(const [status,conclusion,state] of [['queued',null,'queued'],['in_progress',null,'running'],['completed','success','done'],['completed','failure','failed']]) {
    const handler=makeHandler({env,fetcher:async()=>({ok:true,status:200,json:async()=>({workflow_runs:[{display_title:`cm-season-${id}`,status,conclusion,created_at:'2026-10-11T00:00:00Z',id:123}]})})});
    const r=await invoke(handler,null,{method:'GET',url:`/api/action?action=season&request_id=${id}`}); assert.equal(r.body.state,state); assert.equal(r.body.started_at,'2026-10-11T00:00:00Z');
  }
});
test('health reports disabled actions without authentication or dispatch',async()=>{
  const handler=makeHandler({env:{},loadIndex:async()=>({concerts:[]}),fetcher:()=>{throw Error('must not dispatch');}});
  const r=await invoke(handler,null,{method:'GET',authenticated:false,url:'/api/action?health=1'}); assert.deepEqual(r.body,{archive_available:true,configured:false});
});

test('owner discussion is protected on the server, including forged cookies',async()=>{
  const handler=makeHandler({env,fetcher:()=>{throw Error('no dispatch');},loadIndex:async()=>({concerts:[{id:c1,date:'2026-02-12',title:'Concert A'}]})});
  const path=`/api/action?session=discussion&concert_id=${c1}`;
  const anonymous=await invoke(handler,null,{method:'GET',authenticated:false,url:path});
  assert.equal(anonymous.code,401);assert.equal(anonymous.headers.Location,undefined);
  const r=await invoke(handler,null,{method:'GET',url:path});
  assert.equal(r.code,302);
  const target=new URL(r.headers.Location);
  assert.match(target.origin,/chatgpt.com/);assert.match(target.searchParams.get('q'),/2026-02-12 · Concert A/);
  assert.match(target.searchParams.get('q'),/背景和已存讨论/);
  assert.equal(r.headers['Cache-Control'],'no-store');
  assert.equal(cookieValid(`cm_owner=${expiry}.forged`,env),false);
});
test('discussion redirects use catalog titles only and reject missing, duplicate or unknown ids',async()=>{
  const handler=makeHandler({env,loadIndex:async()=>({concerts:[{id:c1,date:'2026-02-12',title:'贝多芬 & 巴托克 #4',private_discussion:'PRIVATE CHAT'},{id:c2,date:'2026-02-19',title:'Brahms'}]})});
  for(const suffix of ['',`&concert_id=${c1}&concert_id=${c1}`,'&concert_id=2026-01-01-unknown']) {
    const r=await invoke(handler,null,{method:'GET',url:'/api/action?session=discussion'+suffix});
    assert.ok([400,409].includes(r.code));assert.equal(r.headers.Location,undefined);
  }
  const r=await invoke(handler,null,{method:'GET',url:`/api/action?session=discussion&concert_id=${c1}&concert_id=${c2}`});
  const prompt=new URL(r.headers.Location).searchParams.get('q');
  assert.match(prompt,/贝多芬 & 巴托克 #4/);assert.match(prompt,/Brahms/);assert.doesNotMatch(prompt,/PRIVATE CHAT/);
});
test('session status discloses only the owner boolean, with no project address',async()=>{
  for(const authenticated of [false,true]) {
    const r=await invoke(makeHandler({env}),null,{method:'GET',url:'/api/action?session=status',authenticated});
    assert.deepEqual(r.body,{authenticated});assert.equal(r.headers.Location,undefined);
  }
});

test('active season lookup is owner-only and returns the same pending request',async()=>{
 const request='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
 const handler=makeHandler({env,fetcher:async()=>({ok:true,status:200,json:async()=>({workflow_runs:[{display_title:'cm-season-'+request,status:'in_progress'}]})})});
 const anonymous=await invoke(handler,null,{method:'GET',authenticated:false,url:'/api/action?active=season'});
 assert.equal(anonymous.code,401);
 const owner=await invoke(handler,null,{method:'GET',url:'/api/action?active=season'});
 assert.deepEqual(owner.body,{state:'running',request_id:request});
});

test('collection success requires the current request business receipt for every selected concert', async()=>{
  const run={display_title:`collection:${id}`, status:'completed', conclusion:'success', id:12};
  const fetcher=async()=>({ok:true,status:200,json:async()=>({workflow_runs:[run]})});
  for(const [rows,expected] of [
    [[], 'result_unknown'],
    [[{request_id:'old',state:'sent_to_draft_box',selected_count:1}], 'result_unknown'],
    [[{request_id:id,state:'sent_to_draft_box',selected_count:2}], 'result_unknown'],
    [[{request_id:id,state:'failed',selected_count:2},{request_id:id,state:'failed',selected_count:2}], 'result_pending'],
    [[{request_id:id,state:'sent_to_draft_box',selected_count:1}], 'done']]) {
    const handler=makeHandler({env,fetcher,loadIndex:async()=>({concerts:rows.map(writing_progress=>({writing_progress}))})});
    const r=await invoke(handler,null,{method:'GET',url:`/api/action?action=collection&request_id=${id}`});
    assert.equal(r.body.state, expected);
  }
});
test('season is not dispatched twice while a run is active',async()=>{
  let dispatched=false; const handler=makeHandler({env,fetcher:async(url,opts)=>{
    if (opts.method) { dispatched=true; return {ok:true,status:204}; }
    return {ok:true,status:200,json:async()=>({workflow_runs:[{status:'in_progress',display_title:`cm-season-${id}`}]})};}});
  const r=await invoke(handler,{action:'season',request_id:'bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee'});
  assert.equal(r.code,409); assert.equal(dispatched,false);
});
test('logout clears the owner cookie without needing a valid session',async()=>{
  const handler=makeHandler({env,fetcher:()=>{throw Error('must not call');}});
  const r=await invoke(handler,{},{url:'/api/action?session=logout',authenticated:false});
  assert.equal(r.code,200); assert.match(r.headers['Set-Cookie'],/^cm_owner=; HttpOnly; Secure; SameSite=Strict; Path=\/api; Max-Age=0$/);
  assert.equal((await invoke(handler,{},{url:'/api/action?session=logout',authenticated:false,origin:'https://other.example'})).code,403);
});
test('repeated wrong passwords are throttled',async()=>{
  const handler=makeHandler({env});
  const attempt=async password=>{
    const result={headers:{}};
    const res={setHeader(k,v){result.headers[k]=v;},status(code){result.code=code;return this;},json(body){result.body=body;}};
    await handler({method:'POST',url:'/api/action?session=login',body:{password},headers:{origin:'https://your-site.example','content-type':'application/json','x-forwarded-for':'203.0.113.9'}},res);
    return result.code;
  };
  for (let i=0;i<10;i++) assert.equal(await attempt('wrong'),403);
  assert.equal(await attempt('fixture-password'),429);
});
