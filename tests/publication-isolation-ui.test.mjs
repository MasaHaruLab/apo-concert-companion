import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../src/concert_master/web/index.html',import.meta.url),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const context=vm.createContext({t:s=>s,dual:(zh,en)=>en});
vm.runInContext(script.slice(script.indexOf('function lastCheck('),script.indexOf('async function pollCheck(')),context);
test('blocked publication never renders as normal completion',()=>{
 const message=vm.runInContext('lastCheck({state:"publication_blocked",finished_at:"2026-10-16T01:00:00Z",preparation_state:"done"})',context);
 assert.match(message,/publication is blocked/);
 assert.match(message,/playlists are saved/);
 assert.doesNotMatch(message,/No new concerts/);
});

test('retained editions do not hide successful current publications',()=>{
 const message=vm.runInContext('lastCheck({state:"publication_blocked",published_concerts:[{id:"fresh"}],finished_at:"2026-10-16T01:00:00Z"})',context);
 assert.match(message,/1 concerts published with current content/);
 assert.match(message,/previous bilingual editions are retained together/);
});
