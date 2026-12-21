const {test} = require('node:test');
const assert = require('node:assert/strict');
const {initial, transition} = require('../src/flow.cjs');
const people = [
  {id:'0',dex:50,combatSkill:50,lot:1,side:'pc'},
  {id:'1',dex:50,combatSkill:50,lot:0,side:'enemy'},
  {id:'2',dex:50,combatSkill:60,lot:2,side:'pc'},
];

test('skill breaks dex ties then persisted lots survive reload', () => {
  const s=initial(people,true);
  assert.deepEqual(s.G.order,['2','1','0']);
  const restored=JSON.parse(JSON.stringify(s));
  assert.deepEqual(transition(restored,'2','beginRounds').G.order,s.G.order);
});

test('no regular action before opening, no skipped turn or extra round', () => {
  let s=initial(people,true);
  for (const [name,args] of [['pass',[]],['declare',['1']],['waitRound',[]]]) {
    assert.throws(()=>transition(s,'2',name,args));
  }
  s=transition(s,'2','beginRounds');
  assert.throws(()=>transition(s,'2','beginRounds'));
  for (const id of ['2','1','0']) {
    assert.equal(s.G.round,1);
    assert.equal(s.ctx.currentPlayer,id);
    s=transition(s,id,'pass');
  }
  assert.equal(s.G.round,2);
});

test('a departing character is skipped on unlocking round one', () => {
  let s=initial(people,true);
  s=transition(s,'2','synchronize',[{disabled:['2'],defer:true}]);
  s=transition(s,'2','beginRounds');
  assert.equal(s.ctx.currentPlayer,'1');
  assert.deepEqual(s.G.spent,[]);
  assert.equal(s.G.round,1);
});
