"""Explicit internal coordination: Director -> independent review -> finite revision."""

from src_test.domain.game.contracts import Contract, RecordID, Version
from src_test.domain.game.director import DirectorConflict,DirectorRun
from src_test.domain.game.review import ReviewConflict,ReviewFeedback,ReviewWork,ReviewUnavailable
from src_test.domain.game.runtime_budget import used
from src_test.domain.game.settlement import ReviewRejected
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService
from src_test.service.settlement_service import SettlementService
from .director_runner import changed,work_id
from .turn_scope import TurnScope
from .director_settlement import DirectorSettlement
from .semantic_reviewer import change,review_work_id,candidate_number
from .scene_condition_agent import SceneConditionUnavailable


class ReviewedTurnResult(Contract):
    status: str
    turn_id: RecordID
    receipt_id: RecordID | None = None
    review_id: RecordID | None = None
    state_version: Version | None = None
    error_code: str | None = None


class ReviewedDirector:
    def __init__(self,work_factory,director,reviewer,*,condition_agent=None):
        if director.actions is None:raise ValueError("reviewed workflow requires controlled Director tools")
        self.work_factory,self.director,self.reviewer=work_factory,director,reviewer
        self.condition_agent=condition_agent

    def _request_revision(self,execution,evaluation):
        with self.work_factory() as work:
            _,turn=JobService._current(work,execution.claim)
            rr=work.states.get(turn.session_id,"director",review_work_id(turn.turn_id),for_update=True)
            dr=work.states.get(turn.session_id,"director",work_id(turn.turn_id),for_update=True)
            if rr is None or dr is None:raise ReviewConflict("saved review or candidate missing")
            review=ReviewWork.model_validate(rr.payload);director=DirectorRun.model_validate(dr.payload)
            saved=next((r for r in review.results if r.decision.review_id==evaluation.decision.review_id),None)
            if (saved!=evaluation or not self.reviewer.accepts_profile(review.profile)
                    or saved.result.verdict!="revise" or director.status!="draft_ready" or director.staged_proposal is None
                    or director.staged_proposal.content_hash!=saved.proposal_hash):
                raise ReviewConflict("feedback is not a stored revision of this candidate")
            if saved.decision.review_id in review.applied_feedback_ids:return "revision_stalled"
            # Refresh all inputs before applying feedback, including checks added without a room-version change.
            from src_test.domain.game.access import Principal
            _,context,_=SettlementService(self.work_factory)._prepare(work,Principal(user_id=turn.user_id),
                turn.session_id,turn.turn_id,turn.execution_id,turn.revision,director.staged_proposal)
            if context.request_hash!=saved.request_hash:raise ReviewConflict("revision feedback inputs changed")
            if (used(review,"semantic_revisions",len(review.applied_feedback_ids))>=review.profile.limits.max_semantic_revisions
                    or used(director,"revisions")>=director.profile.limits.max_revisions):return "revision_budget"
            label_mode=self.reviewer.candidate_label_mode(review.profile)
            feedback=ReviewFeedback(review_id=saved.decision.review_id,request_hash=saved.request_hash,
                proposal_hash=saved.proposal_hash,summary=saved.result.summary,issues=saved.result.issues,
                proposal=director.staged_proposal,
                candidate_labels=label_mode,
                candidate_version=candidate_number(review,director.staged_proposal) if label_mode == "numbered" else None)
            director=changed(director,status="revision_pending",draft=None,staged_proposal=None,attempt_id=None,
                active_call_id=None,error_code=None,review_feedback=feedback,revisions=director.revisions+1)
            review=change(review,applied_feedback_ids=(*review.applied_feedback_ids,saved.decision.review_id))
            work.states.put(turn.session_id,"director",dr.entity_id,director.model_dump(mode="json"),expected_version=dr.version)
            work.states.put(turn.session_id,"director",rr.entity_id,review.model_dump(mode="json"),expected_version=rr.version)
            work.commit()
            return "requested"

    def run(self,execution,*,retry_failed=False):
        bound=self.reviewer.bind(execution,retry_failed=retry_failed)
        condition_agent=self.condition_agent.bind(execution) if self.condition_agent else None
        with self.work_factory() as work:
            turn=work.turns.get(execution.claim.session_id,execution.claim.turn_id)
            completed=turn is not None and turn.status=="completed"
            if condition_agent is not None:
                saved=work.states.get(execution.claim.session_id,"director",review_work_id(execution.claim.turn_id))
                if saved is not None:
                    profile=ReviewWork.model_validate(saved.payload).profile
                    if self.reviewer.accepts_profile(profile):
                        condition_agent=condition_agent.for_approval_profile(digest(profile.model_dump(mode="json")))
        submit=DirectorSettlement(self.work_factory,reviewer=bound,condition_agent=condition_agent)
        if completed:
            receipt=submit.submit(execution)
            return ReviewedTurnResult(status="completed",turn_id=receipt.turn_id,receipt_id=receipt.receipt_id,
                review_id=receipt.review.review_id,state_version=receipt.state_version)
        turn_scope = TurnScope()
        while True:
            candidate=self.director.run(execution,retry_failed=retry_failed,turn_scope=turn_scope)
            if candidate.status=="waiting_input":return ReviewedTurnResult(status="waiting_input",turn_id=candidate.turn_id)
            if candidate.status!="draft_ready":return ReviewedTurnResult(status="director_stopped",turn_id=candidate.turn_id,error_code=candidate.error_code)
            if candidate.staged_proposal is None:return ReviewedTurnResult(status="no_settlement_proposal",turn_id=candidate.turn_id)
            try:
                if hasattr(bound, "branch"):
                    bound.branch = turn_scope.branch
                receipt=submit.submit(execution)
                return ReviewedTurnResult(status="completed",turn_id=receipt.turn_id,receipt_id=receipt.receipt_id,
                    review_id=receipt.review.review_id,state_version=receipt.state_version)
            except (ReviewUnavailable, SceneConditionUnavailable) as error:
                return ReviewedTurnResult(status="review_unavailable",turn_id=candidate.turn_id,error_code=error.code)
            except ReviewRejected:
                evaluation=bound.last_evaluation
                if evaluation is None:raise ReviewConflict("review adapter returned no bound evaluation")
                verdict=evaluation.result.verdict
                if verdict in ("reject","uncertain"):
                    return ReviewedTurnResult(status="rejected" if verdict=="reject" else "needs_evidence",
                        turn_id=candidate.turn_id,review_id=evaluation.decision.review_id)
                if verdict!="revise":raise ReviewConflict("rejected approval disagrees with saved verdict")
                state=self._request_revision(execution,evaluation)
                if state!="requested":return ReviewedTurnResult(status=state,turn_id=candidate.turn_id,review_id=evaluation.decision.review_id)
