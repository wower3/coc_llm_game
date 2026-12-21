'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {initial, transition} = require('../src/flow.cjs');
const start = (count = 2) => initial(Array.from({length: count}, (_, i) =>
  ({ id: String(i), dex: 80-i, side: i ? 'npc' : 'pc' })));
const move = (s, action, ...args) => transition(s, s.ctx.currentPlayer, action, args);
const sync = (s, ...disabled) => move(s, 'synchronize', {disabled});

for (const first of ['0','1']) {
  test('free reentry, first restored ' + first, () => {
    let s = sync(sync(start(), '0'), '0','1');
    assert.ok(s.G.waiting);
    s = sync(s, first === '0' ? '1' : '0');
    assert.equal(s.ctx.currentPlayer, first);
    s = sync(s);
    assert.equal(s.G.round, 1);
    assert.equal(s.ctx.currentPlayer, '0');
    assert.deepEqual(s.G.spent, []);
    s = move(s,'pass');
    assert.equal(s.ctx.currentPlayer, '1');
    assert.equal(move(s,'pass').G.round, 2);
  });
}
test('restoring a spent actor cannot grant a second turn in the same round', () => {
  let s = sync(move(start(),'pass'),'0','1');
  assert.ok(s.G.waiting);
  assert.equal(s.G.round,1);
  assert.deepEqual(s.G.spent,['0']);
  s = sync(s,'1');
  assert.equal(s.G.round,2);
  assert.equal(s.ctx.currentPlayer,'0');
  assert.deepEqual(s.G.spent,[]);
  s = sync(s);
  assert.equal(s.G.round,2);
  assert.equal(move(s,'pass').ctx.currentPlayer,'1');
});
test('the last unused participant leaving starts a new round exactly once', () => {
  let s = start(6);
  for (let i=0; i<5; i++) s = move(s,'pass');
  assert.equal(s.ctx.currentPlayer,'5');
  s = sync(s,'5');
  assert.equal(s.G.round,2);
  assert.equal(s.G.waiting,false);
  assert.equal(s.ctx.currentPlayer,'0');
  assert.deepEqual(s.G.spent,[]);
  assert.throws(() => move(s,'waitRound'));
  assert.equal(sync(s,'5').G.round,2);
});
test('suspending a middle actor keeps other unused turns in the same round', () => {
  const s = sync(move(start(3),'pass'),'1');
  assert.equal(s.G.round,1);
  assert.deepEqual(s.G.spent,['0']);
  assert.equal(s.ctx.currentPlayer,'2');
});
test('deferred review and pending response cannot cross a boundary', () => {
  let s = move(start(),'pass');
  s = move(s,'synchronize',{disabled:['1'],defer:true});
  assert.equal(s.G.round,1);
  assert.equal(sync(s,'1').G.round,2);
  s = move(move(start(),'pass'),'declare','0');
  s = transition(s,'0','synchronize',[{disabled:['1']}]);
  assert.equal(s.G.round,1);
  assert.equal(s.G.pending.defender,'0');
  s = transition(s,'0','respond',['dodge']);
  s = move(s,'settle',{disabled:['1']});
  assert.equal(s.G.round,2);
  assert.equal(s.ctx.currentPlayer,'0');
});
test('a skipped actor still has one turn before the next round', () => {
  let s = move(sync(start(3),'1'),'pass');
  assert.equal(s.ctx.currentPlayer,'2');
  s = sync(s);
  assert.equal(s.ctx.currentPlayer,'1');
  s = move(s,'pass');
  assert.equal(s.ctx.currentPlayer,'2');
  assert.equal(s.G.round,1);
  assert.equal(move(s,'pass').G.round,2);
});
test('settling a pending exchange consumes only the original active turn', () => {
  let s = move(start(),'declare','1');
  s = transition(s,'1','respond',['dodge']);
  s = move(s,'settle',{disabled:[]});
  assert.deepEqual(s.G.spent,['0']);
  s = sync(sync(s,'0','1'));
  assert.equal(s.G.round,1);
  assert.equal(s.ctx.currentPlayer,'1');
});
