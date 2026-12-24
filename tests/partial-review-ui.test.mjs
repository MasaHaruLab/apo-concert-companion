import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../src/concert_master/web/index.html',import.meta.url),'utf8');
const s=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const ctx=vm.createContext({language:"bi",SITE:{short_name:"APO"},t:s=>s,dual:zh=>zh,esc:s=>String(s).replaceAll('<','&lt;')});
vm.runInContext(s.slice(s.indexOf('const STAGE ='),s.indexOf('function season()')),ctx);
test('research and guide gaps stay visible without internal review vocabulary',()=>{
 ctx.c={partial_reviews:{research:{state:'awaiting_human'},guide:{state:'pending'},spotify:{state:'closed_by_human'}}};
 const out=vm.runInContext('reviewNotice(c)',ctx);
 assert.match(out,/研究资料：待补齐/);
 assert.match(out,/聆听指南：自动复查中/);
 assert.doesNotMatch(out,/核验|结案|歌单/);
 assert.equal(vm.runInContext('reviewNotice({})',ctx),'');
});
