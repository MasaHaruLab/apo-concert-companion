import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import {CM_SITE} from './fixtures/site.mjs';

const html = readFileSync(new URL('../src/concert_master/web/index.html', import.meta.url), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const drain = async () => { for (let i = 0; i < 8; i += 1) await Promise.resolve(); };

function response(body, status = 200) { return { ok: status >= 200 && status < 300, status, json: async () => body }; }
function page(fetcher, now, bootstrap = false) {
  const calls = [], timers = [], elements = new Map(), opened = [], copied = [];
  const events = new Map(), location = {href:'https://example.test/?lang=zh#/', hash:'#/'};
  const firstChoice = {dataset:{},focus(){this.focused=true;},scrollIntoView(){this.scrolled=true;}};
  const get = id => {
    if (!elements.has(id)) elements.set(id, {
      disabled:false, textContent:'', innerHTML:'', value:'', dataset:{}, parent:{hidden:false},
      showModal(){ this.open = true; }, close(){ this.open = false; }, focus(){ this.focused = true; },
      querySelectorAll(){ return []; }, classList:{toggle(){}}, closest(){ return this.parent; }, addEventListener(){}, remove(){},
    });
    return elements.get(id);
  };
  const Clock = now ? class extends Date { constructor(...args) { super(...(args.length ? args : [now])); } } : Date;
  const context = vm.createContext({
    Date:Clock, Intl, Promise, URL, crypto:{randomUUID:()=> 'fixture-request-id'},
    location, history:{replaceState(_state,_unused,url){location.href=String(url);location.hash=new URL(url).hash;}},
    window:{CM_SITE,CM_STATIC:true, open(...args){opened.push(args);}, scrollTo(){}, addEventListener(name,fn){events.set(name,fn);}}, navigator:{clipboard:{writeText:async text=>copied.push(text)}},
    document:{documentElement:{dataset:{}},getElementById:get,querySelector:()=>firstChoice,querySelectorAll:selector=>selector==='.owner-discussion'?[get("single-discuss"),get("collection-discuss")]:[]}, confirm:()=>true, setTimeout:fn=>timers.push(fn),
    fetch:async(...args)=>{ calls.push(args); return fetcher(...args); },
    sessionStorage:new Proxy({}, {get(){ throw new Error('password/sessionStorage must not be used'); }}),
  });
  vm.runInContext(bootstrap ? script : script.slice(0, script.indexOf('document.querySelector(".totop")')), context);
  return {run:code=>vm.runInContext(code, context), calls, timers, get, opened, copied, firstChoice, events, location};
}

const upcomingConcert = {id:'2026-11-05-pictures',date:'2026-11-05',title:'Pictures at an Exhibition',title_zh:'图画展览会',program_items:[],artist_items:[]};
const indexFixture = {concerts:[upcomingConcert],articles:[]};

test('bootstrap catches an initial index network failure and offers retry instead of an empty season', async()=>{
  const p=page(async()=>{throw Error('offline');},'2026-10-17T00:00:00Z',true);
  await drain();
  assert.match(p.get('view').innerHTML,/无法加载/);
  assert.match(p.get('view').innerHTML,/index-retry/);
  assert.doesNotMatch(p.get('view').innerHTML,/没有后续场次|No further concerts/);
  assert.equal(typeof p.get('index-retry').onclick,'function');
  assert.equal(typeof p.events.get('hashchange'),'function');
  assert.equal(p.calls.filter(([url])=>url==='concerts/index.json').length,1);
});

test('retry loads the index once, restores the next-concert footer and renders real concerts',async()=>{
  let reads=0,finish;
  const p=page(async url=>url==='concerts/index.json' ? (++reads===1 ? Promise.reject(Error('offline')) : new Promise(resolve=>finish=resolve)) : response({}), '2026-10-17T00:00:00Z',true);
  await drain();
  assert.equal(p.get('foot-next').parent.hidden,true);
  const retry=p.get('index-retry').onclick(); await drain();
  assert.match(p.get('view').innerHTML,/正在加载/);
  await p.run('loadIndex()');
  assert.equal(reads,2);
  finish(response(indexFixture)); await retry; await drain();
  assert.match(p.get('view').innerHTML,/Pictures at an Exhibition/);
  assert.equal(p.get('foot-next').parent.hidden,false);
  assert.equal(p.get('foot-next').href,'#/c/2026-11-05-pictures');
  assert.equal(p.calls[1][1].cache,'no-store');
  assert.ok(p.calls.every(([,options])=>!options?.method || options.method==='GET'));
});

test('failed retries, non-OK responses and malformed indexes keep the retry error visible',async()=>{
  for (const failure of [()=>Promise.reject(Error('offline')),()=>response({},503),()=>response({}),()=>response({concerts:null}),()=>({ok:true,json:async()=>{throw Error('bad JSON');}})]) {
    const p=page(async()=>failure(),'2026-10-17T00:00:00Z',true);await drain();
    await p.get('index-retry').onclick();await drain();
    assert.match(p.get('view').innerHTML,/无法加载/);
    assert.match(p.get('view').innerHTML,/index-retry/);
    assert.doesNotMatch(p.get('view').innerHTML,/没有后续场次|No further concerts/);
    assert.equal(p.calls.length,2);
  }
});

test('language and route changes preserve loading and error states until a successful retry',async()=>{
  let finish,reads=0;
  const p=page(async url=>url==='concerts/index.json' ? (++reads===1 ? new Promise(resolve=>finish=resolve) : response(indexFixture)) : response({}), '2026-10-17T00:00:00Z',true);
  await drain();await p.run("setLanguage('en')");
  assert.match(p.get('view').innerHTML,/Loading concerts/);
  p.location.hash='#/archive';await p.events.get('hashchange')();
  assert.doesNotMatch(p.get('view').innerHTML,/No further concerts|No past concerts/);
  finish(response({},503));await drain();
  assert.match(p.get('view').innerHTML,/Unable to load concerts/);
  await p.run("setLanguage('bi')");
  assert.match(p.get('view').innerHTML,/无法加载/);
  assert.equal(reads,1);
  p.location.hash='#/';await p.get('index-retry').onclick();await drain();
  assert.match(p.get('view').innerHTML,/图画展览会/);
});

test('a successful truly empty index renders the existing empty-season message without retry',async()=>{
  const p=page(async url=>response(url==='concerts/index.json'?{concerts:[],articles:[]}:{}),'2026-10-17T00:00:00Z',true);
  await drain();
  assert.match(p.get('view').innerHTML,/没有后续场次/);
  assert.doesNotMatch(p.get('view').innerHTML,/index-retry|无法加载|正在加载/);
});

test('normal bootstrap and detail hash navigation still load the public detail route',async()=>{
  const detail={concert:upcomingConcert,files:{},meta:{},english:{}};
  const p=page(async url=>response(url==='concerts/index.json'?indexFixture:url.startsWith('concerts/')?detail:{}),'2026-10-17T00:00:00Z',true);
  await drain();
  assert.match(p.get('view').innerHTML,/data-id="2026-11-05-pictures"/);
  p.location.hash='#/c/2026-11-05-pictures';await p.events.get('hashchange')();
  assert.ok(p.calls.some(([url])=>url==='concerts/2026-11-05-pictures.json'));
  assert.match(p.get('view').innerHTML,/<h1>/);
  assert.match(p.get('view').innerHTML,/Pictures at an Exhibition/);
});

test('anonymous single and collection discussion stay locked even when handlers are invoked directly', async()=>{
  const p=page(async()=>response({authenticated:false}));
  assert.match(p.run('collectionActions()'),/id="collection-discuss" disabled/);
  p.run("selectedConcertIds=new Set(['2026-02-12-a']); startDiscussion(['2026-02-12-a']); startCollectionDiscussion();");
  assert.equal(p.opened.length,0);
  await p.run('checkOwnerSession()');
  assert.equal(p.get('single-discuss').disabled,true);
  assert.equal(p.get('collection-discuss').disabled,true);
  assert.doesNotMatch(html,/chatgpt\.com|CM_CHATGPT_PROJECT_URL/);
});

test('owner session enables both discussion controls and opens only the protected server path',async()=>{
  const p=page(async()=>response({authenticated:true}));
  await p.run('checkOwnerSession()');
  assert.equal(p.get('single-discuss').disabled,false);
  assert.equal(p.get('collection-discuss').disabled,false);
  p.run("selectedConcertIds=new Set(['2026-02-12-a','2026-02-19-b']); startCollectionDiscussion();");
  assert.equal(p.opened.length,1);
  assert.equal(p.opened[0][0],'/api/action?session=discussion&concert_id=2026-02-12-a&concert_id=2026-02-19-b');
  assert.equal(p.copied.length,0);
});

test('session check fails closed on network and server failures',async()=>{
  for (const fetcher of [async()=>{throw Error('offline');},async()=>response({},503)]) {
    const p=page(fetcher); p.run('ownerAuthenticated=true');
    await p.run('checkOwnerSession()');
    p.run("startDiscussion(['2026-02-12-a'])");
    assert.equal(p.opened.length,0);
  }
});

test('authenticated empty collection still guides selection without dispatching anything',async()=>{
  const p=page(async()=>response({}));p.run('ownerAuthenticated=true');
  p.run('startCollectionDiscussion()');
  assert.match(p.get('collection-status').textContent,/先勾选/);
  assert.equal(p.opened.length,0);
  assert.equal(p.calls.length,0);
});

test('online season login uses password dialog then same-origin cookie action without storing the password', async () => {
  let loggedIn = false;
  const p = page(async (url, options) => {
    if (url === '/api/action?session=login') { loggedIn = true; return response({ok:true}); }
    if (url === '/api/action') return loggedIn ? response({state:'queued', request_id:'fixture-request-id'}, 202) : response({},401);
    return response({state:'running', request_id:'fixture-request-id'});
  });
  await p.run('startCheck()');
  assert.equal(p.get('login-dialog').open, true);
  p.get('login-password').value = 'not-retained';
  await p.run('loginAndContinue({preventDefault(){}})');
  await drain();
  assert.equal(p.calls[0][0], '/api/action');
  assert.equal(p.calls[1][0], '/api/action?session=login');
  assert.deepEqual(JSON.parse(p.calls[1][1].body), {password:'not-retained'});
  assert.equal(p.calls[2][0], '/api/action');
  assert.deepEqual(JSON.parse(p.calls[2][1].body), {action:'season', request_id:'fixture-request-id', concert_ids:[]});
  assert.equal(p.calls[3][0], '/api/action?action=season&request_id=fixture-request-id');
  assert.equal(p.get('login-password').value, '');
});

test('a valid server cookie starts a collection after page reload without asking for the password again', async()=> {
  const p = page(async (url, options)=>options?.method==='POST' ? response({state:'queued'},202) : response({state:'running'}));
  p.run(`selectedConcertIds=new Set(['2026-02-12-gavrylyuk-rach-3']);`);
  await p.run('startCollectionWrite()'); await drain();
  assert.equal(p.calls[0][0],'/api/action');
  assert.notEqual(p.get('login-dialog').open,true);
});

test('expired authentication resumes polling the same job after login without dispatching another job', async()=>{
  let loggedIn=false;
  const p=page(async url=>{
    if(url==='/api/action?session=login'){loggedIn=true;return response({ok:true});}
    return loggedIn ? response({state:'running'}) : response({},401);
  });
  await p.run(`pollAction('collection','existing-request',document.getElementById('collection-status'),document.getElementById('collection-write'))`);
  p.get('login-password').value='not-retained';
  await p.run('loginAndContinue({preventDefault(){}})'); await drain();
  assert.deepEqual(p.calls.map(c=>c[0]),['/api/action?action=collection&request_id=existing-request','/api/action?session=login','/api/action?action=collection&request_id=existing-request']);
});

test('collection polls its own request id and never accepts a stale response', async () => {
  const p = page(async (url, options) => {
    if (options?.method === 'POST') return response({state:'queued', request_id:'fixture-request-id'}, 202);
    return response({state:'requested', request_id:'other-request-id'});
  });
  p.run('selectedConcertIds=new Set(["2026-02-12-gavrylyuk-rach-3"]);');
  await p.run('startCollectionWrite()');
  await drain();
  assert.equal(p.calls[0][0], '/api/action');
  assert.deepEqual(JSON.parse(p.calls[0][1].body), {
    action:'collection', request_id:'fixture-request-id', concert_ids:['2026-02-12-gavrylyuk-rach-3'],
  });
  assert.equal(p.calls[1][0], '/api/action?action=collection&request_id=fixture-request-id');
  assert.equal(p.timers.length, 1);
});

test('transient progress failure retries the same job and never enables duplicate generation', async () => {
  let reads=0;
  const p=page(async (url,options)=>{
    if(options?.method==='POST')return response({state:'queued',request_id:'fixture-request-id'},202);
    return ++reads===1 ? response({},502) : response({state:'running',request_id:'fixture-request-id'});
  });
  p.run('selectedConcertIds=new Set(["2026-02-12-gavrylyuk-rach-3"]);');
  await p.run('startCollectionWrite()');await drain();
  assert.equal(p.get('collection-write').disabled,true);
  assert.match(p.get('collection-status').textContent,/重新连接/);
  assert.equal(p.timers.length,1);
  p.timers.shift()();await drain();
  assert.equal(p.calls.filter(([,o])=>o?.method==='POST').length,1);
  assert.equal(p.calls[1][0],p.calls[2][0]);
  assert.equal(p.get('collection-write').disabled,true);
});
test('a page revisit resumes the active season request without dispatching a new batch',async()=>{
 const p=page(async url=> url==='/api/action?active=season' ? response({state:'running',request_id:'existing-request'}) : response({state:'running',request_id:'existing-request'}));
 await p.run('pollCheck(false)');await drain();
 assert.equal(p.calls[0][0],'/api/action?active=season');
 assert.equal(p.calls[1][0],'/api/action?action=season&request_id=existing-request');
 assert.equal(p.get('check-btn').disabled,true);
 assert.ok(!p.calls.some(([,o])=>o?.method==='POST'));
});

test('static page uses the exported concert path and keeps public article interactions separate from row navigation', () => {
  assert.match(html, /STATIC \? `concerts\/\$\{id\}\.json`/);
  assert.match(html, /e\.target\.closest\("a, input, button"\)/);
  assert.match(html, /article-card:hover \.article-preview, \.article-card:focus-within \.article-preview/);
  assert.doesNotMatch(html, /cm-admin-token|CM_SEASON_URL|github\.com.*actions/);
});

test('archive opens the latest past year and orders that year from February to December', () => {
  const p = page(async()=>response({}), '2028-01-01T00:00:00Z');
  p.run(`concerts = [
    {id:'2026-dec', date:'2026-12-10', title:'December old year'},
    {id:'2027-sep', date:'2027-09-09', title:'September latest year'},
    {id:'2028-future', date:'2028-03-02', title:'Future concert'},
    {id:'2026-feb', date:'2026-02-12', title:'February old year'},
    {id:'2027-feb', date:'2027-02-11', title:'February latest year'}
  ]; archive();`);
  let rendered = p.get('view').innerHTML;
  assert.ok(rendered.indexOf('data-archive-year="2027"') < rendered.indexOf('data-archive-year="2026"'));
  assert.match(rendered, /data-archive-year="2027" aria-pressed="true"/);
  assert.ok(rendered.indexOf('data-id="2027-feb"') < rendered.indexOf('data-id="2027-sep"'));
  assert.doesNotMatch(rendered, /data-id="2026-|Future concert/);
  p.run(`archiveYear='2026'; selectedConcertIds.add('2027-feb'); archive();`);
  rendered = p.get('view').innerHTML;
  assert.ok(rendered.indexOf('data-id="2026-feb"') < rendered.indexOf('data-id="2026-dec"'));
  assert.match(rendered, /已选择 1 场音乐会/);
  assert.doesNotMatch(rendered, /data-id="2027-/);
  p.run(`archiveYear='2027'; archive();`);
  assert.match(p.get('view').innerHTML, /value="2027-feb" checked/);
});

test('the morning after an Auckland concert, yesterday is already in the archive', () => {
  const p = page(async()=>response({}), '2026-10-15T20:00:00Z');
  p.run(`concerts=[
    {id:'2026-10-15-last-night',date:'2026-10-15',title:'Last night'},
    {id:'2026-10-16-tonight',date:'2026-10-16',title:'Tonight'}
  ]; archive();`);
  assert.match(p.get('view').innerHTML, /2026-10-15-last-night/);
  assert.doesNotMatch(p.get('view').innerHTML, /2026-10-16-tonight/);
});

test('archive only shows published articles associated with the selected year', () => {
  const p = page(async()=>response({}), '2028-01-01T00:00:00Z');
  p.run(`concerts=[{id:'2026-a',date:'2026-02-12',title:'Old'}, {id:'2027-a',date:'2027-02-11',title:'New'}];
    articles=[{id:'old-article',title:'Old year article',url:'https://example.com/old',concert_ids:['2026-a']},
              {id:'new-article',title:'New year article',url:'https://example.com/new',concert_ids:['2027-a']}]; archive();`);
  const rendered = p.get('view').innerHTML;
  assert.match(rendered, /New year article/);
  assert.doesNotMatch(rendered, /Old year article/);
  p.run(`archiveYear='2026'; archive();`);
  assert.match(p.get('view').innerHTML, /Old year article/);
  assert.doesNotMatch(p.get('view').innerHTML, /New year article/);
});


test('partial and interrupted season results never claim full completion', ()=>{
  const p=page(async()=>response({}));
  const partial = p.run('lastCheck({state:"partial",finished_at:"2026-10-15T01:00:00Z",published_concerts:[{id:"one"}]})');
  assert.match(partial,/1 场/); assert.match(partial,/待补齐/);
  assert.doesNotMatch(partial,/准备好了/);
  assert.match(p.run('lastCheck({state:"interrupted",finished_at:"2026-10-15T01:00:00Z"})'),/内容保留/);
});

test('missing works are named in the reader language with composer and the owner sees how to clear them', ()=>{
  const p=page(async()=>response({}));
  p.run(`language='zh'; c={playlist:{missing_works:['中文曲目'],missing_items:[{work:'中文曲目',composer:'Salina Fisher',position:1}]}}`);
  assert.match(p.run('playlistNotice(c)'),/没在 Spotify 找到：Salina Fisher: 中文曲目/);
  assert.match(p.run('playlistNotice(c)'),/owner-only">你找到了就加进歌单/);
  p.run(`language='en'; c={playlist:{missing_works:['中文曲目'],missing_works_en:['English work'],missing_items:[{work:'中文曲目',composer:'Salina Fisher',position:1}]}}`);
  assert.match(p.run('playlistNotice(c)'),/Not found on Spotify: Salina Fisher: English work/);
  p.run(`language='zh'; c={program_items:[{composer:'Debussy',work:'Jeux'},{composer:'Salina Fisher',work:'Violin Concerto'}],playlist:{unavailable_items:[{work:'Violin Concerto',position:1}]}}`);
  const programme=p.run('programList(c)');
  assert.equal((programme.match(/Playlist 里暂无/g)||[]).length,1);
  assert.match(programme,/Violin Concerto<\/span><\/span> <span class="note playlist-none">Playlist 里暂无|Violin Concerto[^<]*(<[^>]+>)*\s*<span class="note playlist-none">Playlist 里暂无/);
  p.run(`c.playlist.unavailable_items[0].reason='premiere'`);
  assert.match(p.run('programList(c)'),/Playlist 里暂无 · 首演作品，尚无出版录音/);
  p.run(`language='en'`);
  assert.match(p.run('programList(c)'),/Not on the playlist · premiere, no released recording yet/);
});

test('human-confirmed pre-listening plan is rendered separately from a verified Spotify playlist', async()=>{
  const detail={concert:{id:'2027-hisaishi',date:'2027-08-27',time:'19:30',title:'Joe Hisaishi',title_zh:'久石让',
    stages:{spotify:'partial'}, program_items:[], artist_items:[], partial_reviews:{spotify:{state:'programme_pending',reason:'programme_pending'}},
    prelistening_playlist:{url:'https://open.spotify.com/playlist/6YTNAKQAaLxWYcPElpIA4H',name:'久石讓 in 武道館',verified:false,items_state:'not_requested_for_prelistening',reference_only:true,label:'human_confirmed_prelistening'}},files:{},meta:{},english:{}};
  const p=page(async()=>response(detail));
  await p.run("concert('2027-hisaishi')");
  const zh=p.get('view').innerHTML;
  assert.match(zh,/我挑的预听歌单/);
  assert.match(zh,/歌单是我挑的，曲目和顺序我都看过；不是武道馆现场录音，选版可能有差异。/);
  assert.match(zh,/聆听指南：APO节目待公布。|：APO节目待公布。/);
  assert.match(zh,/· 等曲目公布/); assert.doesNotMatch(zh,/部分完成/);
  assert.doesNotMatch(zh,/外部预听参考|曲目未获读取验证/);
  p.run("language='en'");
  await p.run("concert('2027-hisaishi')");
  assert.match(p.get('view').innerHTML,/A pre-listening playlist I picked · APO programme pending/);
  assert.match(p.get('view').innerHTML,/This is not the Budokan live recording; recording choices may differ/);
});

test('what the own playlist lacks, and where a piece missing on Spotify can be heard', async()=>{
  const detail={concert:{id:'2026-gap',date:'2026-02-26',time:'19:30',title:'Gap',stages:{spotify:'partial'},program_items:[{composer:'Maria Grenfell',work:'Hinemoa'}],artist_items:[],
    recording_gaps:[{composer:'Maria Grenfell',work:'Hinemoa',listen_elsewhere:{url:'https://example.org/h',name:'RNZ'}}],
    user_linked_playlist:{url:'https://open.spotify.com/playlist/5HvXOIGIUCmP7uicDCWvKf',missing:[{zh:'第三乐章',en:'third movement'}]},
    partial_reviews:{research:{state:'programme_pending',reason:'programme_pending'},guide:{state:'programme_pending',reason:'programme_pending'}}},files:{},meta:{},english:{}};
  const p=page(async()=>response(detail));
  await p.run("concert('2026-gap')");
  const html=p.get('view').innerHTML;
  assert.match(html,/这份歌单里还缺：第三乐章/);
  assert.match(html,/Spotify 上没有：Maria Grenfell: Hinemoa。可以在这里听：<a href="https:\/\/example.org\/h"/);
  assert.doesNotMatch(html,/没找到可以听的录音/);
  assert.equal(html.split('APO节目待公布').length-1,1);
});

test('user-linked existing playlist appears in Chinese and English', async()=>{
  const detail={concert:{id:'2026-picture',date:'2026-11-05',time:'19:30',title:'Pictures',stages:{spotify:'skipped'},program_items:[],artist_items:[],recording_gaps:[{composer:'Maria Grenfell',work:'Hinemoa'}],user_linked_playlist:{url:'https://open.spotify.com/playlist/5HvXOIGIUCmP7uicDCWvKf',source:'user_provided',verified:false}},files:{},meta:{},english:{}};
  const p=page(async()=>response(detail));
  await p.run("concert('2026-picture')");
  assert.match(p.get('view').innerHTML,/收听我自己排的歌单/);
  assert.match(p.get('view').innerHTML,/5HvXOIGIUCmP7uicDCWvKf/);
  p.run("language='en'");
  await p.run("concert('2026-picture')");
  assert.match(p.get('view').innerHTML,/Listen to the playlist I made/);
  assert.match(p.get('view').innerHTML,/they may differ from the ones in the listening guide/);
  assert.match(p.get('view').innerHTML,/No recording found to listen to: Maria Grenfell: Hinemoa/);
});


test('pending human plan avoids the legacy 2026 no-playlist message', async()=>{
  const detail={concert:{id:'2027-hisaishi',date:'2027-08-27',time:'19:30',title:'Joe Hisaishi',title_zh:'久石让',stages:{spotify:'partial'},program_items:[],artist_items:[],partial_reviews:{spotify:{state:'programme_pending',reason:'programme_pending'}},prelistening_pending:{label:'human_confirmed_prelistening_pending'}},files:{},meta:{},english:{}};
  const p=page(async()=>response(detail)); await p.run("concert('2027-hisaishi')");
  assert.match(p.get('view').innerHTML,/预听的曲目顺序已经定好；歌单链接暂时核不到；APO节目待公布。/);
  assert.doesNotMatch(p.get('view').innerHTML,/手工完成/);
});

test('visitors get no owner controls and #owner opens the existing sign-in dialog',async()=>{
  assert.match(html,/body:not\(\.owner\) \.owner-only \{ display:none !important; \}/);
  for (const marker of ['class="check owner-only"','class="archive-actions owner-only"','class="arch-pick owner-only"><input class="arch-select"','id="owner-logout"'])
    assert.ok(html.includes(marker),marker);
  assert.doesNotMatch(html,/id="owner-entry"/);
  const p=page(async url=>url==='/api/action?session=status'?response({authenticated:false}):response({}));
  p.location.hash='#owner';
  await p.run('route()'); await drain();
  assert.equal(p.get('login-dialog').open,true);
  assert.equal(p.location.hash,'#/');
  const q=page(async url=>url==='/api/action?session=status'?response({authenticated:true}):response({}));
  q.location.hash='#owner';
  await q.run('route()'); await drain();
  assert.notEqual(q.get('login-dialog').open,true);
  assert.equal(q.run('ownerAuthenticated'),true);
});

test('archive rows keep their columns for visitors and stack on phones', ()=>{
  // The owner's select box is hidden for visitors; cells are placed by name so nothing shifts into the date column.
  assert.match(html, /class="arch-pick owner-only"/);
  assert.match(html, /body:not\(\.owner\) \.arch \{ grid-template-columns:80px [^}]*grid-template-areas:"date prog who"/);
  const phone = html.slice(html.indexOf('@media (max-width: 760px)'));
  assert.match(phone, /body:not\(\.owner\) \.arch \{ grid-template-columns:54px minmax\(0,1fr\); grid-template-areas:"date prog" "\. who" "\. notes"; \}/);
  assert.match(phone, /\.arch \{ grid-template-columns:22px 54px minmax\(0,1fr\); grid-template-areas:"pick date prog" "\. \. who" "\. \. notes"/);
});
