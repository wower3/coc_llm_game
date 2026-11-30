import test from 'node:test';
import assert from 'node:assert/strict';
import { clearUnstartedPlaytestPointers, syncPlaytestRecovery } from '../../src_test/front/runtime/playtest-entry.mjs';
import { fingerprint } from '../../src_test/front/runtime/sse.mjs';

test('unstarted test room clears only its account and room reception pointers', async () => {
  const scope = await fingerprint(['http://localhost:15796/runtime/', 'owner', 'room']);
  const values = new Map([
    ['coc.page.v1:' + scope, 'old turn'], ['coc.feed.v1:' + scope, 'old cursor'],
    ['coc.page.v1:other-room', 'keep'], ['coc.ui.dossier-collapsed.v1', 'true']
  ]);
  await clearUnstartedPlaytestPointers({removeItem: key => values.delete(key)}, 'http://localhost:15796', 'owner', 'room');
  assert.deepEqual([...values], [['coc.page.v1:other-room', 'keep'], ['coc.ui.dossier-collapsed.v1', 'true']]);
});

test('a new recovery generation clears only this room, and the same generation preserves new pending work', async () => {
  const scope=await fingerprint(['http://localhost:15796/runtime/','owner','room']);
  const values=new Map([['coc.page.v1:'+scope,'removed turn'],['coc.feed.v1:'+scope,'old cursor'],
    ['coc.page.v1:other','keep'],['coc.ui.dossier-collapsed.v1','true']]);
  const storage={getItem:k=>values.get(k)??null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
  const args=[storage,'http://localhost:15796','owner','room','a'.repeat(32)];
  await syncPlaytestRecovery(...args);
  assert.equal(values.has('coc.page.v1:'+scope),false);assert.equal(values.has('coc.feed.v1:'+scope),false);
  assert.equal(values.get('coc.page.v1:other'),'keep');assert.equal(values.get('coc.ui.dossier-collapsed.v1'),'true');
  values.set('coc.page.v1:'+scope,'new pending command');
  await syncPlaytestRecovery(...args);assert.equal(values.get('coc.page.v1:'+scope),'new pending command');
  await syncPlaytestRecovery(storage,'http://localhost:15796','owner','room','b'.repeat(32));
  assert.equal(values.has('coc.page.v1:'+scope),false);
});

test('missing or invalid recovery generation cannot discard local pointers', async () => {
  let removed=0;const storage={removeItem:()=>removed++};
  await syncPlaytestRecovery(storage,'http://localhost:15796','owner','room',undefined);
  await assert.rejects(syncPlaytestRecovery(storage,'http://localhost:15796','owner','room','bad'));
  assert.equal(removed,0);
});
