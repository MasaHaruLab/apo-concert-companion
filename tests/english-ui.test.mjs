import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {CM_SITE} from './fixtures/site.mjs';

const html=readFileSync(new URL('../src/concert_master/web/index.html',import.meta.url),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
function page({stored,url='https://preview.test/#/',storageDenied=false,body={}}={}) {
 const store=new Map(stored?[['cm-language',stored]]:[]), elements=new Map(), calls=[],opened=[],timers=[];
 const get=id=>{
  if(!elements.has(id))elements.set(id,{id,close(){this.open=false;},disabled:false,textContent:'',innerHTML:'',dataset:{},classList:{toggle(){}},querySelectorAll(){return []},closest(){return {hidden:false}}});
  return elements.get(id);
 };
 const location={href:url,hash:new URL(url).hash};
 const ctx=vm.createContext({URL,Date,Intl,Promise,crypto:{randomUUID:()=> 'new-request'},
  location, history:{replaceState(_a,_b,u){location.href=String(u);location.hash=new URL(u).hash;}},
  window:{CM_SITE,CM_STATIC:true,scrollY:50,scrollTo(){},open:(...args)=>opened.push(args)},
  localStorage:{getItem:k=>{if(storageDenied)throw Error('denied');return store.get(k)},setItem:(k,v)=>{if(storageDenied)throw Error('denied');store.set(k,v)}},
  footNext(){},document:{documentElement:{dataset:{}},getElementById:get,querySelector:()=>null,querySelectorAll:()=>[]},
  fetch:async (...args)=>{calls.push(args);return {ok:true,json:async()=>body}}, setTimeout(fn){timers.push(fn)},
 });
 vm.runInContext(script.slice(0,script.indexOf('document.querySelector(".totop")')),ctx);
 return {run:code=>vm.runInContext(code,ctx),store,get,calls,opened,ctx,timers,elements};
}

test('English choice persists, explicit language URLs win, and denied storage stays usable',async()=>{
 const p=page({stored:'en'});
 assert.equal(p.run('t("音乐背景")'),'Musical background');
 const q=page({stored:'en',url:'https://preview.test/?lang=zh#/archive'});
 assert.equal(q.run('t("音乐背景")'),'音乐背景');
 q.run('route=async()=>{}; selectedConcertIds=new Set(["2026-02-12-a"]);archiveYear="2026"');
 await q.run('setLanguage("en")');
 assert.equal(q.store.get('cm-language'),'en');
 assert.equal(q.run('location.hash'),'#/archive');
 assert.equal(q.run('archiveYear'),'2026');
 assert.equal(q.run('selectedConcertIds.has("2026-02-12-a")'),true);
 assert.match(q.run('location.href'),/lang=en/);
 const unavailable=page({storageDenied:true});
 unavailable.run('route=async()=>{}');
 await unavailable.run('setLanguage("en")');
 assert.equal(unavailable.run('t("聆听指南")'),'Listening guide');
});

test('a first visit opens in English and the switch offers Chinese',()=>{
 const p=page();
 assert.equal(p.run('language'),'en');
 assert.equal(p.run('t("音乐背景")'),'Musical background');
 assert.equal(page({stored:'bi'}).run('language'),'bi');
 assert.equal(page({url:'https://preview.test/?lang=zh#/'}).run('language'),'bi');
 assert.match(html,/<html lang="en" data-language="en">/);
 assert.match(html,/data-language="en" aria-pressed="true">English<\/button><button[^>]*data-language="bi"[^>]*>中文<\/button>/);
});

test('English reading shows Western digits and punctuation',()=>{
 const p=page();
 assert.equal(p.run('western("Nielsen：No 4，Op 29 ２０１３ ［[1](https://a.test/x)］。")'),'Nielsen: No 4, Op 29 2013 [[1](https://a.test/x)].');
});

test('complete English reading is rendered while unprepared editions preserve the entire original',async()=>{
 const original='## 原始章节\n\n完整原文。';
 const translated='## Complete section\n\nEvery original paragraph is translated.';
 for(const ready of [true,false]){
  const p=page({stored:'en',body:{concert:{id:'a',date:'2026-11-05',title:'Concert',stages:{}},meta:{},files:{'research.md':original},english:{files:ready?{'research.md':translated}:{}}}});
  await p.run('concert("a")');
  const text=p.get('view').innerHTML;
  if(ready){assert.match(text,/Every original paragraph/);assert.doesNotMatch(text,/still being prepared|完整原文/);}
  else {assert.match(text,/still being prepared/);assert.match(text,/完整原文/);assert.match(text,/lang="zh-CN"/);}
 }
});

test('English never unlocks private discussions or changes the protected discussion endpoint',()=>{
 const p=page({stored:'en'});
 p.run('startDiscussion(["2026-02-12-a"])');
 assert.equal(p.opened.length,0);
 assert.match(p.run('collectionActions()'),/disabled title="Private discussion/);
 p.run('ownerAuthenticated=true;startDiscussion(["2026-02-12-a"])');
 assert.equal(p.opened[0][0],'/api/action?session=discussion&concert_id=2026-02-12-a');
 assert.doesNotMatch(html,/chatgpt\.com/);
});

test('English labels keep partial, missing, waiting and confirmed gaps distinct',()=>{
 const p=page({stored:'en'});
 assert.match(p.run('progressDots({stages:{spotify:"done"},playlist:{missing_works:["Work"]}})'),/Playlist: Partly complete/);
 assert.match(p.run('lastCheck({started_at:"2026-10-15T00:00:00Z",state:"waiting",retry_at:"2026-10-15T10:08:51Z"})'),/Auckland time/);
 assert.match(p.run('reviewNotice({partial_reviews:{research:{state:"awaiting_human"}}})'),/Still incomplete/);
 assert.match(p.run('playlistNotice({playlist:{missing_works:["中文曲目"],missing_works_en:["English work"]}})'),/Not found on Spotify: English work/);
 assert.match(p.run('lastCheck({started_at:"2026-10-15T00:00:00Z",state:"partial",published_concerts:["a"]})'),/1 concerts published/);
});


test('language rerenders share one progress poll and update the current controls',async()=>{
 const p=page({stored:'bi',body:{state:'running',request_id:'same-job'}});
 const code='pollAction("season","same-job",document.getElementById("check-status"),document.getElementById("check-btn"))';
 await p.run(code);
 assert.equal(p.calls.length,1);
 assert.equal(p.timers.length,1);
 p.elements.delete('check-status');p.elements.delete('check-btn');
 p.run('language="en"');
 await p.run(code);
 assert.equal(p.calls.length,1);
 assert.equal(p.timers.length,1);
 p.timers.shift()();
 for(let i=0;i<10;i++)await Promise.resolve();
 assert.equal(p.calls.length,2);
 assert.match(p.get('check-status').textContent,/Preparing the new season/);
 assert.equal(p.get('check-btn').disabled,true);
 assert.equal(p.timers.length,1);
 assert.ok(p.calls.every(([,opts])=>!opts?.method || opts.method==='GET'));
});


test('canceling English owner sign-in clears the pending action without a request',()=>{
 const p=page({stored:'en'});
 p.run('pendingOnlineAction=()=>{throw Error("must not run")};document.getElementById("login-password").value="discarded";document.getElementById("login-dialog").open=true;cancelLogin()');
 assert.equal(p.get('login-dialog').open,false);
 assert.equal(p.get('login-password').value,'');
 assert.equal(p.run('pendingOnlineAction'),null);
 assert.equal(p.calls.length,0);
 assert.match(html,/type="button" id="login-cancel"/);
});
