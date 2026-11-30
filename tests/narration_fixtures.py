"""Explicit reviewed-settlement fixtures, never natural model approvals."""

from src_test.domain.game.settlement import SettlementProposal, SettlementReceipt, SettlementReviewDecision, receipt_id
from src_test.domain.game.storage import GameEventRecord
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.settlement_service import SettlementService
from tests.fakes_runtime import MemoryDatabase
from tests.context_fixtures import begin_director
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms


def seed_narration(work_factory, *, prefix="", actual=False, disclosures=None, ttl=300):
    room = prefix + "room-a"
    with work_factory() as work:
        owner, player, other = seed_settlement_rooms(work, prefix=prefix, actual=actual)
        work.commit()
    claim = begin_director(work_factory, player, room, ttl=ttl)
    with work_factory() as work:
        run = work.turns.get(room, claim.turn_id)
    source = "ex_arrival" if actual else "quote"
    event = "event_open_conversation" if actual else "event_aux"
    plan = proposal(occurrence("current-private-event-id", event,
        evidence=[{"kind":"source_excerpt", "id":source}]), disclosures=disclosures if disclosures is not None else [
        {"text": "守墓人愿意与你普通交谈。", "character_ids": ["actor-a"], "source_event_ids": ["current-private-event-id"]}])
    receipt = SettlementService(work_factory, reviewer=TestReviewer()).settle(player, room, run.turn_id,
        execution_id=run.execution_id, expected_revision=run.revision, proposal=plan)
    claim = JobService(work_factory).claim(room, job_id(room, run.turn_id, "narration"), worker_id="test-narrator", ttl_seconds=ttl)
    return owner, player, other, JobExecution(JobService(work_factory), claim), receipt


def history_receipt(current, key, disclosures, *, version=2):
    turn = "history-turn-" + key
    plan = SettlementProposal(proposal_id="history-plan-" + key, expected_state_version=version-1,
        disclosures=tuple({"text": text, "character_ids": audience, "source_event_ids": ["private-history-event-" + key]}
            for text, audience in disclosures))
    value = SettlementReceipt(receipt_id=receipt_id(current.session_id, turn), session_id=current.session_id,
        turn_id=turn, user_id=current.user_id, character_id=current.character_id,
        release_id=current.release_id, bundle_hash=current.bundle_hash, state_version=version,
        proposal_hash=plan.content_hash, review=SettlementReviewDecision(review_id="test-history-review-"+key,
            request_hash="test-history-input", verdict="approve", reason="PRIVATE_REVIEW_REASON"), proposal=plan)
    return GameEventRecord(session_id=value.session_id, event_id=value.receipt_id, turn_id=turn,
        state_version=version, category="world_change", payload=value.model_dump(mode="json"))


def memory_context(*, disclosures=None):
    db = MemoryDatabase()
    owner, player, other, execution, receipt = seed_narration(db.work, disclosures=disclosures)
    return db, owner, player, other, execution, receipt


def insert_memory_history(db, receipt, *items):
    # Place explicit historical receipts before the current immutable receipt.
    # Only MemoryDatabase fixtures edit storage; production does not reorder history.
    with db.work() as work:
        for index, item in enumerate(items):
            row = history_receipt(receipt, str(index), item)
            work.events.append(row)
        work.commit()
    rows = db.data["events"]
    current_key = (receipt.session_id, receipt.receipt_id)
    current = rows[current_key]
    historical = [k for k, v in rows.items() if v.turn_id and v.turn_id.startswith("history-turn-")]
    for n, key in enumerate(historical):
        rows[key] = rows[key].model_copy(update={"sequence": current.sequence + n})
    rows[current_key] = current.model_copy(update={"sequence": current.sequence + len(historical)})
