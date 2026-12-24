import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../src/concert_master/web/index.html',import.meta.url),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const start=script.indexOf('const STAGE ='),end=script.indexOf('function season()');
const ctx=vm.createContext({language:"bi",t:s=>s,dual:zh=>zh,esc:s=>String(s).replaceAll('<','&lt;').replaceAll('"','&quot;')});
vm.runInContext(script.slice(start,end),ctx);
// Regression: deleted state renderers hid completion and partial playlist results.
// Found by /qa on 2026-10-15; scope: concert completion UI.
test('missing work overrides completed Spotify state without changing other completion',()=>{
 ctx.c={stages:{extract:'done',spotify:'done',research:'done',guide:'done',recordings:'partial'},playlist:{missing_works:['This Midnight Hour']}};
 const dots=vm.runInContext('progressDots(c)',ctx);
 assert.equal((dots.match(/class="dot /g)||[]).length,5);
 assert.match(dots,/歌单：部分完成/);assert.match(dots,/研究资料：完成/);
 assert.match(vm.runInContext('playlistNotice(c)',ctx),/没在 Spotify 找到：This Midnight Hour/);
 assert.equal(ctx.c.stages.spotify,'done');
});
test('pending, failed, skipped and complete stages stay distinct; unsafe work titles escaped',()=>{
 ctx.c={stages:{extract:'done',recordings:'failed',spotify:'skipped'},playlist:{missing_works:['<script>']}};
 assert.match(vm.runInContext('progressDots(c)',ctx),/class="dot failed"/);
 assert.match(vm.runInContext('progressDots({stages:{spotify:"skipped"}})',ctx),/class="dot skipped"/);
 assert.match(vm.runInContext('progressDots({})',ctx),/聆听指南：待处理/);
 assert.match(vm.runInContext('playlistNotice(c)',ctx),/&lt;script>/);
 assert.equal(vm.runInContext('playlistNotice({})',ctx),'');
});
