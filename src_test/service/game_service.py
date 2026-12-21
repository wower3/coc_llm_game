"""Shared formal command/confirmation entry and safe processing projections."""

from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.conversation import PlayerActionHistory, PlayerActionView
from src_test.domain.game.gameplay import ActiveTurnView, GameTurnView, TurnProcessing
from src_test.domain.game.turns import ConfirmationReply
from .confirmed_rolls import TurnRolls
from .session_service import SessionService
from .turn_service import TurnService
from .harness.case_status import case_status_in


class GameService:
    def __init__(self, work_factory, *, read_work_factory=None, command_labels=None):
        self.work_factory = work_factory
        self._read_factory = read_work_factory
        self.command_labels = dict(command_labels or {})
        self.turns = TurnService(work_factory, require_initialized=True, view_builder=self._view)

    @property
    def read_factory(self):
        return self._read_factory or self.work_factory

    def _view(self, work, turn):
        view = TurnService._view(work, turn)
        records = work.jobs.for_turn_all(turn.session_id, turn.turn_id)
        jobs = {job.kind: job.status for job in records}
        statuses = {}
        for kind in ("director", "narration", "publication"):
            statuses[kind] = jobs.get(kind, "not_queued")
        _, rolls = TurnRolls.read(work, turn)
        from .continuation_service import offer_in
        return GameTurnView(**view.model_dump(), continuation=offer_in(work,turn,records), processing=TurnProcessing(**statuses,
            needs_attention="failed" in statuses.values()),
            public_rolls=tuple(view for operation in rolls.operations for view in operation.views))

    def get(self, actor, session_id, turn_id):
        with self.read_factory() as work:
            return self._view(work, self.turns._owned(work, actor, session_id, turn_id))

    def current(self, actor, session_id, character_id):
        """Reload recovery: room occupancy is public, another actor's turn is not."""
        with self.read_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            from .combat_return import awaiting_publication
            turn = work.turns.active(session_id) or awaiting_publication(work,session_id)
            owned = turn is not None and turn.user_id == actor.user_id and turn.character_id == character_id
            return ActiveTurnView(busy=turn is not None, turn=self._view(work, turn) if owned else None)

    def action_history(self, actor, session_id, *, offset=0, limit=20):
        if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid action history range")
        with self.read_factory() as work:
            SessionService.require_member(work, actor, session_id)
            rows = work.turns.player_actions(session_id, actor.user_id, limit=limit + 1, offset=offset)
            controlled = {row.character_id for row in work.controls.for_user(session_id, actor.user_id)}
            names, items = {}, []
            for row in rows[:limit]:
                character = row["character_id"]
                if character not in names:
                    state = work.states.get(session_id, "character", character) if character in controlled else None
                    names[character] = state.payload["current"]["sheet"]["name"] if state else "调查员"
                items.append(PlayerActionView(**{**row, "name": names[character],
                    "text": self.command_labels.get(row["command_id"], row["text"])}))
            return PlayerActionHistory(session_id=session_id, items=tuple(items),
                next_offset=offset + len(items), has_more=len(rows) > limit)

    def play_view(self, actor, session_id, character_id):
        """One locked version/current read; another actor's turn stays private."""
        with self.read_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            session = work.sessions.get(session_id)
            from .combat_return import awaiting_publication
            turn = work.turns.active(session_id) or awaiting_publication(work,session_id)
            owned = turn is not None and turn.user_id == actor.user_id and turn.character_id == character_id
            return {"schema_version": "play-view-2", "session": session, "case_status": case_status_in(work,session_id),
                "current": ActiveTurnView(busy=turn is not None, turn=self._view(work, turn) if owned else None)}

    def by_command(self, actor, session_id, character_id, command_id):
        """Read a lost response without submitting, replaying, or exposing command text."""
        with self.read_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            turn = work.turns.by_command(session_id, command_id)
            if turn is None or turn.user_id != actor.user_id or turn.character_id != character_id:
                return None
            return self._view(work, turn)

    def submit(self, actor, session_id, character_id, command):
        command = PlayerCommand.model_validate(command.model_dump())
        return self.turns.submit(actor, session_id, character_id, command)

    def respond(self, actor, session_id, turn_id, reply):
        reply = ConfirmationReply.model_validate(reply.model_dump())
        return self.turns.respond(actor, session_id, turn_id, reply)

    def continue_turn(self, actor, session_id, turn_id, request):
        from .continuation_service import ContinuationService
        ContinuationService(self.work_factory).request(actor, session_id, turn_id, request)
        return self.get(actor, session_id, turn_id)
