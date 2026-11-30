"""Submit only a saved Director candidate through the existing review boundary."""

from src_test.domain.game.access import Principal
from src_test.domain.game.director import DirectorRun
from src_test.domain.game.settlement import SettlementConflict
from src_test.service.job_service import JobService
from src_test.service.settlement_service import SettlementService
from src_test.service.turn_service import TurnService
from .director_runner import work_id


class DirectorSettlement:
    def __init__(self, work_factory, *, reviewer=None, condition_agent=None):
        self.work_factory=work_factory
        self.settlements=SettlementService(work_factory,reviewer=reviewer,condition_agent=condition_agent)

    def submit(self, execution):
        claim=execution.claim
        with self.work_factory() as work:
            work.sessions.lock(claim.session_id)
            if claim.kind != "director":raise SettlementConflict("Director execution required")
            turn=work.turns.get(claim.session_id,claim.turn_id)
            if turn is None:raise SettlementConflict("Director turn missing")
            actor=Principal(user_id=turn.user_id)
            TurnService._owned(work,actor,turn.session_id,turn.turn_id)
            if turn.status != "completed":
                _,turn=JobService._current(work,claim)
            else:
                job=work.jobs.for_turn(turn.session_id,turn.turn_id,"director")
                if job is None or job.job_id!=claim.job_id:raise SettlementConflict("Director job disagrees")
            row=work.states.get(turn.session_id,"director",work_id(turn.turn_id))
            if row is None:raise SettlementConflict("saved Director candidate missing")
            record=DirectorRun.model_validate(row.payload)
            binding=work.session_bindings.get(turn.session_id)
            if (record.status!="draft_ready" or record.staged_proposal is None or binding is None
                    or (record.session_id,record.turn_id,record.character_id,record.base_state_version,record.bundle_hash)!=(
                        turn.session_id,turn.turn_id,turn.character_id,turn.command.expected_state_version,binding.bundle_hash)
                    or record.staged_proposal.expected_state_version!=record.base_state_version):
                raise SettlementConflict("Director candidate is not ready or its binding changed")
            proposal=record.staged_proposal
        return self.settlements.settle(actor,turn.session_id,turn.turn_id,execution_id=turn.execution_id,
            expected_revision=turn.revision,proposal=proposal)
