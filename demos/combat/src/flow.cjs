// boardgame.io is a pure transition calculator here. Python owns persistence.
'use strict';
const { InitializeGame, CreateGameReducer } = require('boardgame.io/internal');
const { INVALID_MOVE } = require('boardgame.io/core');

function revise({ G, events }, preserve) {
  if (!G.pending) return INVALID_MOVE;
  if (preserve) {
    G.pending.response = null;
    events.setActivePlayers({ value: { [G.pending.defender]: 'respond' } });
  } else {
    G.pending = null;
    events.setActivePlayers({ value: {} });
  }
}

// Only advance() spends a turn. Removing the last unused turn can also
// complete a round, but a fully suspended roster must wait for reentry.
function selectTurn({ G, ctx, events }) {
  const enabled = G.order.filter(id => !G.disabled.includes(id));
  let next = enabled.find(id => !G.spent.includes(id));
  const roundComplete = next === undefined && enabled.length > 0;
  if (roundComplete) {
    G.round++;
    G.spent = [];
    next = enabled[0];
  }
  G.waiting = next === undefined;
  if (G.waiting) {
    events.setActivePlayers({ value: {} });
  } else if (roundComplete || ctx.currentPlayer !== next) {
    events.endTurn({ next });
  }
}

function advance(context) {
  const { G, ctx } = context;
  if (G.opening || G.waiting || G.spent.includes(ctx.currentPlayer)) return INVALID_MOVE;
  G.pending = null;
  G.spent.push(ctx.currentPlayer);
  selectTurn(context);
}

function synchronize(context, result) {
  const { G, ctx, events } = context;
  G.disabled = result.disabled;
  if (result.end) {
    if (G.pending) return INVALID_MOVE;
    G.waiting = false;
    events.endGame({ reason: 'director_ended' });
  } else if (!G.opening && !result.defer && !G.pending) {
    selectTurn(context);
  }
}

const game = {
  name: 'coc-combat-proof',
  setup: ({ ctx }, data) => ({
    order: data.order, sides: data.sides, round: 1, opening: data.opening, spent: [], pending: null, disabled: data.disabled, waiting: false,
  }),
  turn: {
    order: { playOrder: ({ G }) => G.order, first: () => 0,
      next: ({ ctx }) => (ctx.playOrderPos + 1) % ctx.numPlayers },
    stages: {
      respond: { moves: {
        revise,
        synchronize,
        respond: ({ G, events }, response) => {
          if (!G.pending || !['dodge', 'fight_back', 'yield'].includes(response)) return INVALID_MOVE;
          G.pending.response = response;
          events.setActivePlayers({ value: { [G.pending.attacker]: 'resolve' } });
        },
      } },
      resolve: { moves: {
        revise,
        synchronize,
        settle: (context, result) => {
          if (!context.G.pending?.response) return INVALID_MOVE;
          context.G.disabled = result.disabled;
          if (result.advance === false) {
            context.G.pending = null;
            context.events.setActivePlayers({ value: {} });
          } else advance(context);
        },
      } },
    },
  },
  moves: {
    synchronize,
    beginRounds: context => {
      const { G } = context;
      if (!G.opening || G.pending || G.spent.length) return INVALID_MOVE;
      G.opening = false;
      selectTurn(context);
    },
    waitRound: context => {
      const { G } = context;
      if (G.opening || !G.waiting || G.pending) return INVALID_MOVE;
      G.round++;
      G.spent = [];
      selectTurn(context);
    },
    declare: ({ G, ctx, events }, target) => {
      if (G.opening || G.waiting || G.pending || target === ctx.currentPlayer || !G.order.includes(target)
          || G.disabled.includes(ctx.currentPlayer) || G.disabled.includes(target)
          || G.sides[target] === G.sides[ctx.currentPlayer]) return INVALID_MOVE;
      G.pending = { attacker: ctx.currentPlayer, defender: target, response: null };
      events.setActivePlayers({ value: { [target]: 'respond' } });
    },
    pass: advance,
  },
};
const reducer = CreateGameReducer({ game, isClient: false });
function initial(participants, opening = false) {
  if (!Array.isArray(participants) || participants.length < 2) throw Error('participants required');
  const ordered = [...participants].sort((a,b) => b.dex-a.dex || (b.combatSkill ?? 0)-(a.combatSkill ?? 0) || (a.lot ?? 0)-(b.lot ?? 0));
  return InitializeGame({ game, numPlayers: ordered.length, setupData: {
    opening, order: ordered.map(p => p.id), sides: Object.fromEntries(ordered.map(p => [p.id, p.side])),
    disabled: ordered.filter(p => p.can_participate === false).map(p => p.id),
  } });
}
function transition(state, playerID, name, args = []) {
  if (state.ctx.gameover !== undefined) throw Error('combat already ended');
  const next = reducer(state, { type: 'MAKE_MOVE', payload: {
    type: name, args, playerID, credentials: null,
  } });
  if (next._stateID === state._stateID || next.transients?.error) throw Error('illegal combat action');
  return JSON.parse(JSON.stringify(next));
}
module.exports = { game, initial, transition };

if (require.main === module) {
  const readline = require('node:readline');
  // Reserve stdout for the line protocol; library diagnostics go to stderr.
  console.log = (...args) => console.error(...args);
  readline.createInterface({ input: process.stdin }).on('line', line => {
    try {
      const request = JSON.parse(line);
      const result = request.op === 'initial' ? initial(request.participants, request.opening)
        : transition(request.state, request.player, request.move, request.args);
      process.stdout.write(JSON.stringify({ ok: true, state: result }) + '\n');
    } catch (_) { process.stdout.write(JSON.stringify({ ok: false, error: 'illegal combat transition' }) + '\n'); }
  });
}
