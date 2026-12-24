import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../src/concert_master/web/index.html',import.meta.url),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
function context(store=new Map()){const ctx=vm.createContext({localStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)}});
 vm.runInContext(script.slice(script.indexOf('const completionSeen'),script.indexOf('function showCompletion()')),ctx);
 return ctx;
}
const c=id=>({id,date:'2027-02-12',files:['research.md','listening-guide.md'],stages:Object.fromEntries(['extract','recordings','spotify','research','guide','issue'].map(s=>[s,'done']))});
test('celebration waits for the entire latest season including human verification and published guides',()=>{
 const ctx=context();ctx.list=[c('a'),c('b')];const key=vm.runInContext('completionKey(list)',ctx);assert.ok(key);
 ctx.list[1].stages.spotify='partial';assert.equal(vm.runInContext('completionKey(list)',ctx),null);
 ctx.list[1].partial_reviews={spotify:{state:'awaiting_human'}};assert.equal(vm.runInContext('completionKey(list)',ctx),null);
 ctx.list[1].partial_reviews.spotify.state='closed_by_human';assert.equal(vm.runInContext('completionKey(list)',ctx),key);
 ctx.list[1].files=[];assert.equal(vm.runInContext('completionKey(list)',ctx),null);
});
test('one acknowledgement survives page contexts and new concerts need new acknowledgement',()=>{
 const store=new Map(),ctx=context(store);ctx.list=[c('a')];ctx.key=vm.runInContext('completionKey(list)',ctx);
 assert.equal(vm.runInContext('completionWasSeen(key)',ctx),false);vm.runInContext('rememberCompletion(key)',ctx);
 assert.equal(vm.runInContext('completionWasSeen(key)',ctx),true);
 const reloaded=context(store);reloaded.key=ctx.key;assert.equal(vm.runInContext('completionWasSeen(key)',reloaded),true);
 ctx.list.push(c('b'));assert.notEqual(vm.runInContext('completionKey(list)',ctx),ctx.key);
});

test('missing works block celebration even when a stale stage says done',()=>{
 const ctx=context();ctx.list=[c('a')];ctx.list[0].playlist={missing_works:['This Midnight Hour']};
 assert.equal(vm.runInContext('completionKey(list)',ctx),null);
});
