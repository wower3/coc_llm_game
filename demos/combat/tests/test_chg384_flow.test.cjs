'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { initial, transition: move } = require('../src/flow.cjs');

const duel = [
  { id: '0', dex: 60, side: 'pc', can_participate: true },
  { id: '1', dex: 50, side: 'enemy', can_participate: true },
];

test('0.11.0: settle with advance:false clears pending & activePlayers without advancing turn', () => {
  let s = initial(duel);
  s = move(s, '0', 'declare', ['1']);
  s = move(s, '1', 'respond', ['dodge']);
  assert.deepEqual(s.ctx.activePlayers, { '0': 'resolve' });
  s = move(s, '0', 'settle', [{ disabled: [], advance: false }]);
  assert.equal(s.G.pending, null);
  assert.equal(s.ctx.activePlayers, null);
  assert.equal(s.ctx.currentPlayer, '0');
  assert.equal(s.G.round, 1);
  assert.equal(s.ctx.gameover, undefined);
});

test('0.11.0: explicit synchronize end:true ends game and blocks further moves', () => {
  let s = initial(duel);
  s = move(s, '0', 'synchronize', [{ disabled: ['1'], end: true }]);
  assert.deepEqual(s.ctx.gameover, { reason: 'director_ended' });
  assert.throws(() => move(s, '0', 'pass'));
  assert.throws(() => move(s, '0', 'declare', ['1']));
});

test('0.11.0: synchronize end:true is rejected while pending exchange exists', () => {
  let s = initial(duel);
  s = move(s, '0', 'declare', ['1']);
  assert.throws(() => move(s, '1', 'synchronize', [{ disabled: [], end: true }]));
  s = move(s, '1', 'respond', ['dodge']);
  assert.throws(() => move(s, '0', 'synchronize', [{ disabled: [], end: true }]));
});

test('0.11.0: disabling all participants enters waiting instead of auto gameover, recovery resumes', () => {
  let s = initial(duel);
  s = move(s, '0', 'synchronize', [{ disabled: ['0', '1'], end: false }]);
  assert.equal(s.G.waiting, true);
  assert.equal(s.ctx.gameover, undefined);
  assert.equal(s.ctx.activePlayers, null);
  // Recover player 1 -> should advance to 1 and clear waiting
  s = move(s, s.ctx.currentPlayer, 'synchronize', [{ disabled: ['0'], end: false }]);
  assert.equal(s.G.waiting, false);
  assert.equal(s.ctx.currentPlayer, '1');
  assert.equal(s.ctx.gameover, undefined);
});

test('0.11.0: disabling only enemy does not auto end game; target cannot be declared while disabled', () => {
  let s = initial(duel);
  s = move(s, '0', 'synchronize', [{ disabled: ['1'], end: false }]);
  assert.equal(s.ctx.gameover, undefined);
  assert.equal(s.G.waiting, false);
  assert.throws(() => move(s, '0', 'declare', ['1']));
  // Passing when only '0' is active wraps round to 2 and stays on '0'
  s = move(s, '0', 'pass');
  assert.equal(s.ctx.currentPlayer, '0');
  assert.equal(s.G.round, 2);
});

test('0.11.0: synchronize defer:true updates disabled without advancing currentPlayer', () => {
  let s = initial(duel);
  s = move(s, '0', 'synchronize', [{ disabled: ['0'], defer: true, end: false }]);
  assert.equal(s.ctx.currentPlayer, '0');
  assert.deepEqual(s.G.disabled, ['0']);
  assert.equal(s.G.waiting, false);
});

test('0.11.0: initial can_participate:false initializes disabled list', () => {
  let s = initial([
    { id: '0', dex: 60, side: 'pc', can_participate: true },
    { id: '1', dex: 50, side: 'enemy', can_participate: false },
    { id: '2', dex: 40, side: 'enemy', can_participate: true },
  ]);
  assert.deepEqual(s.G.disabled, ['1']);
  assert.throws(() => move(s, '0', 'declare', ['1']));
  s = move(s, '0', 'pass');
  assert.equal(s.ctx.currentPlayer, '2');
});

test('waiting crosses one boundary, reentry after waiting starts in turn order', () => {
  let s = initial(duel);
  assert.throws(() => move(s, '0', 'waitRound'));
  s = move(s, '0', 'synchronize', [{disabled: ['0', '1']}]);
  s = move(s, '0', 'waitRound');
  assert.equal(s.G.round, 2);
  assert.equal(s.G.waiting, true);
  s = move(s, '0', 'synchronize', [{disabled: []}]);
  assert.equal(s.ctx.currentPlayer, '0');
  assert.equal(s.G.round, 2);
  s = move(s, '0', 'pass');
  assert.equal(s.ctx.currentPlayer, '1');
  s = move(s, '1', 'pass');
  assert.equal(s.G.round, 3);
});
