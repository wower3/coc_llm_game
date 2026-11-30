from copy import deepcopy
import unittest

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.memory import ProgressState
from src_test.domain.game.room_state import StateInvariantError
from src_test.domain.game.settlement import ConstraintViolation, ReviewRejected, ReviewRequired, SettlementConflict, SettlementProposal
from src_test.domain.game.storage import OutboxRecord, VersionConflict
from src_test.domain.game.turns import TurnConflict
from src_test.service.check_service import CheckService
from src_test.service.job_service import JobService, job_id
from src_test.service.memory_service import MemoryService
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.settlement_service import SettlementService, receipt_id
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.fakes_runtime import MemoryDatabase
from tests.memory_fixtures import start_turn, statement
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, revision, seed_settlement_rooms


class SettlementTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_settlement_rooms(work)
            work.commit()
        self.run = start_turn(self.db.work, self.player)
        self.reviewer = TestReviewer(self.db)
        self.service = SettlementService(self.db.work, reviewer=self.reviewer)

    def settle(self, plan, service=None, actor=None):
        return (service or self.service).settle(actor or self.player, "room-a", self.run.turn_id,
            execution_id=self.run.execution_id, expected_revision=self.run.revision, proposal=plan)

    def full_plan(self, checks=()):
        steps = [occurrence(), revision("revision-b", "phase_b", "actual-a"),
            occurrence("actual-b", "event_b"), revision("revision-c", "phase_c", "actual-b"),
            occurrence("actual-c", "event_c"),
            {"kind":"grant_knowledge", "value":{"knowledge_id":"known-c", "source_event_id":"actual-c",
                "disclosed_text":"批准公开的测试线索", "character_ids":["actor-a"]}}]
        return proposal(*steps, checks=checks, disclosures=[{"text":"批准的公开回应", "character_ids":["actor-a"],
            "source_event_ids":["actual-c"]}])

    def test_atomic_receipt_progress_knowledge_jobs_and_no_transaction_during_review(self):
        receipt = self.settle(self.full_plan())
        self.assertEqual(receipt.state_version, 3)
        self.assertEqual(self.reviewer.calls, 1)
        with self.db.work() as work:
            state = ProgressState.model_validate(work.states.get("room-a", "progress", "current").payload)
            self.assertEqual(state.confirmed_phase_id, "phase_c")
            self.assertEqual(state.confirmed_event_definition_ids, ("event_a", "event_b", "event_c"))
            self.assertEqual(work.sessions.get("room-b").state_version, 2)
            self.assertEqual(work.turns.get("room-a", self.run.turn_id).status, "completed")
            self.assertEqual(work.jobs.for_turn("room-a", self.run.turn_id, "narration").input_refs["settlement_event_id"], receipt.receipt_id)
        page = MemoryService(self.db.work).knowledge_for_character(self.player, "room-a", "actor-a")
        self.assertEqual(next(item for item in page.items if item.knowledge_id == "known-c").text, "批准公开的测试线索")
        self.assertEqual({item.text for item in page.items}, {"批准公开的测试线索", "批准的公开回应"})
        self.assertEqual(MemoryService(self.db.work).knowledge_for_character(self.other, "room-a", "actor-b").items, ())

    def test_missing_rejected_or_wrong_binding_review_never_writes(self):
        before = deepcopy(self.db.data)
        with self.assertRaises(ReviewRequired):
            self.settle(proposal(occurrence()), SettlementService(self.db.work))
        for verdict in ("revise", "reject"):
            with self.assertRaises(ReviewRejected):
                self.settle(proposal(occurrence()), SettlementService(self.db.work, reviewer=TestReviewer(self.db, verdict=verdict)))
        class WrongBinding(TestReviewer):
            def review(self, context, plan):
                return super().review(context, plan).model_copy(update={"request_hash":"not-the-reviewed-request"})
        with self.assertRaises(SettlementConflict):
            self.settle(proposal(occurrence()), SettlementService(self.db.work, reviewer=WrongBinding(self.db)))
        self.assertEqual(before, self.db.data)

    def test_no_self_approval_or_arbitrary_resource_mutation_in_proposal(self):
        with self.assertRaises(ValidationError):
            SettlementProposal.model_validate({**proposal().model_dump(), "approved":True})
        with self.assertRaises(ValidationError):
            proposal({"kind":"move_character", "character_id":"actor-a", "from_location_id":None,
                "to_location_id":"loc_x", "vitals":{"sanity":99}, "evidence":[{"kind":"game_event","id":"actual-a"}]})

    def test_transitive_phase_predecessors_and_unentered_future_events_are_rejected(self):
        cases = [proposal(occurrence(), revision("skip", "phase_c", "actual-a")),
            proposal(occurrence("too-early", "event_c")),
            proposal(revision("fiction", "phase_b", "not-happened"))]
        before = deepcopy(self.db.data)
        for plan in cases:
            with self.subTest(plan=plan.proposal_id), self.assertRaises(ConstraintViolation):
                self.settle(plan)
        self.assertEqual(self.reviewer.calls, 0)
        self.assertEqual(before, self.db.data)

    def test_event_predecessor_cannot_be_filled_from_later_step(self):
        plan = proposal(occurrence("free", None), revision("b", "phase_b", "free"),
            revision("c", "phase_c", "free"), occurrence("too-early", "event_c"), occurrence())
        with self.assertRaises(ConstraintViolation) as error:
            self.settle(plan)
        self.assertEqual(error.exception.code, "missing_event_predecessor")

    def test_once_event_and_ordered_phase_regression_are_rejected(self):
        for plan in (proposal(occurrence(), occurrence("again", "event_a")),
                     proposal(occurrence(), revision("b", "phase_b", "actual-a"), revision("back", "phase_a", "actual-a"))):
            with self.assertRaises(ConstraintViolation):
                self.settle(plan)

    def test_stage_internal_order_is_free_and_critical_flag_is_not_collect_all(self):
        # Array order and a critical marker create no new routing requirements.
        plan = proposal(occurrence(), occurrence("aux", "event_aux"), revision("b", "phase_b", "actual-a"))
        receipt = self.settle(plan)
        self.assertEqual(receipt.state_version, 3)

    def test_critical_marker_does_not_invent_an_undeclared_phase_requirement(self):
        self.settle(proposal(occurrence("free-action",None),revision("b","phase_b","free-action")))
        with self.db.work() as work:
            value=work.states.get("room-a","progress","current").payload
            self.assertEqual(value["confirmed_phase_id"],"phase_b")
            self.assertEqual(value["confirmed_event_definition_ids"],[])

    def test_repeatable_past_phase_visit_keeps_current_phase(self):
        plan = self.full_plan()
        plan = proposal(*plan.steps, occurrence("revisit-b", "event_b"))
        self.settle(plan)
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a", "progress", "current").payload["confirmed_phase_id"], "phase_c")

    def test_hypothesis_and_audit_cannot_impersonate_actual_key_event(self):
        for plan in (proposal(occurrence(category="player_hypothesis")),
                     proposal(occurrence(evidence=[{"kind":"game_event","id":"initial-progress"}]))):
            with self.assertRaises(ConstraintViolation):
                self.settle(plan)
        self.settle(proposal(occurrence(definition=None, category="player_hypothesis")))
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a", "progress", "current").payload["confirmed_event_definition_ids"], [])

    def test_unknown_source_future_evidence_and_disclosure_references_are_rejected(self):
        for plan in (proposal(occurrence(evidence=[{"kind":"source_excerpt","id":"unknown"}])),
            proposal(occurrence(evidence=[{"kind":"game_event","id":"later"}]), occurrence("later", "event_aux")),
            proposal(occurrence(), disclosures=[{"text":"x","character_ids":["actor-b"],"source_event_ids":["missing"]}]),
            proposal(occurrence(), disclosures=[{"text":"x","character_ids":["outside-character"],"source_event_ids":["actual-a"]}]),
            proposal(occurrence(receipt_id("room-a",self.run.turn_id),None))):
            with self.assertRaises(ConstraintViolation):
                self.settle(plan)

    def test_same_turn_retry_reuses_receipt_without_review_even_after_later_changes(self):
        plan = self.full_plan()
        receipt = self.settle(plan)
        before = deepcopy(self.db.data)
        self.assertEqual(self.settle(plan, SettlementService(self.db.work)), receipt)
        self.assertEqual(self.reviewer.calls, 1)
        self.assertEqual(before, self.db.data)
        with self.assertRaises(SettlementConflict):
            self.settle(proposal(*plan.steps, key="changed"))
        with self.assertRaises(AccessDenied):
            self.settle(plan, actor=self.owner)

    def test_lost_commit_response_reuses_durable_receipt_without_reapplying(self):
        db = self.db
        def lost_factory():
            work = db.work()
            commit = work.commit
            def lost():
                commit()
                raise RuntimeError("test-lost-commit-response")
            work.commit = lost
            return work
        plan = self.full_plan()
        with self.assertRaisesRegex(RuntimeError, "test-lost-commit-response"):
            self.settle(plan, SettlementService(lost_factory, reviewer=self.reviewer))
        before = deepcopy(self.db.data)
        receipt = self.settle(plan, SettlementService(self.db.work))
        self.assertEqual(receipt.state_version, 3)
        self.assertEqual(before, self.db.data)

    def test_resource_checks_applied_once_and_movement_preserves_numeric_results(self):
        check = CheckService(self.db.work, random_below=SequenceRandom()).resolve("room-a", self.run.turn_id,
            execution_id=self.run.execution_id, expected_revision=self.run.revision,
            request=CheckRequest(action_id="spend", plan={"kind":"magic_spend","points":2}))
        with self.assertRaises(SettlementConflict):
            self.settle(proposal(occurrence()))
        move = {"kind":"move_character","character_id":"actor-a","from_location_id":None,
            "to_location_id":"loc_y","evidence":[{"kind":"game_event","id":"actual-a"}]}
        plan = proposal(occurrence(), move, checks=(check.check_id,))
        self.settle(plan)
        self.settle(plan)
        with self.db.work() as work:
            state = work.states.get("room-a", "character", "actor-a").payload
            self.assertEqual(state["current"]["sheet"]["vitals"]["magic_points"], 6)
            self.assertEqual(state["current"]["location_id"], "loc_y")
            self.assertEqual(state["baseline"]["sheet"]["vitals"]["magic_points"], 8)

    def test_late_bad_location_rolls_back_rules_events_and_turn_completion(self):
        check = CheckService(self.db.work, random_below=SequenceRandom()).resolve("room-a", self.run.turn_id,
            execution_id=self.run.execution_id, expected_revision=self.run.revision,
            request=CheckRequest(action_id="spend", plan={"kind":"magic_spend","points":2}))
        before = deepcopy(self.db.data)
        plan = proposal(occurrence(), {"kind":"move_character","character_id":"actor-a","from_location_id":None,
            "to_location_id":"missing", "evidence":[{"kind":"game_event","id":"actual-a"}]}, checks=(check.check_id,))
        with self.assertRaises(StateInvariantError):
            self.settle(plan)
        self.assertEqual(before, self.db.data)

    def test_review_state_change_or_new_calculation_invalidates_approval(self):
        def add_check(context, plan):
            CheckService(self.db.work, random_below=SequenceRandom()).resolve("room-a", self.run.turn_id,
                execution_id=self.run.execution_id, expected_revision=self.run.revision,
                request=CheckRequest(action_id="new-check", plan={"kind":"magic_spend","points":1}))
        with self.assertRaises(SettlementConflict):
            self.settle(proposal(occurrence()), SettlementService(self.db.work, reviewer=TestReviewer(self.db, hook=add_check)))
        with self.db.work() as work:
            self.assertIsNone(work.events.get("room-a", "actual-a"))
            self.assertEqual(work.sessions.get("room-a").state_version, 2)

    def test_external_state_change_after_review_cannot_be_committed_as_old_proposal(self):
        def change_state(context,plan):
            with self.db.work() as work:
                editor=RoomStateService.for_turn(work,self.player,"room-a","actor-a",expected_state_version=2)
                current=editor.world()
                editor.put_world(current.value.model_copy(update={"elapsed_minutes":1}),expected_version=current.version)
                work.commit()
        with self.assertRaises(VersionConflict):
            self.settle(proposal(occurrence()),SettlementService(self.db.work,reviewer=TestReviewer(self.db,hook=change_state)))
        with self.db.work() as work:
            self.assertIsNone(work.events.get("room-a","actual-a"))
            self.assertEqual(work.states.get("room-a","world","current").payload["elapsed_minutes"],1)

    def test_reviewer_mutation_of_its_copy_cannot_change_committed_proposal(self):
        step={"kind":"update_world","variables":{"weather":"rain"},"evidence":[{"kind":"game_event","id":"actual-a"}]}
        def mutate_copy(context,plan):
            plan.steps[1].variables["weather"]="reviewer-mutated-copy"
        self.settle(proposal(occurrence(),step),SettlementService(self.db.work,reviewer=TestReviewer(self.db,hook=mutate_copy)))
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a","world","current").payload["variables"]["weather"],"rain")

    def test_prior_once_event_and_receipt_survive_a_new_turn(self):
        first_plan=proposal(occurrence())
        first_run=self.run
        first=self.settle(first_plan)
        jobs=JobService(self.db.work)
        claim=jobs.claim("room-a",job_id("room-a",self.run.turn_id,"narration"),worker_id="test-output")
        with self.db.work() as work:
            _,publication=jobs.finish_narration_in(work,claim,approved_narration_id="test-only-output",
                approved_messages=(OutboxRecord(session_id="room-a",message_id="test-message",topic="test-only",
                    payload={"text":"test-only delivery fixture; no transport"},audience=(self.player.user_id,)),))
            work.commit()
        claim=jobs.claim("room-a",publication.job_id,worker_id="test-output")
        with self.db.work() as work:
            jobs.finish_in(work,claim,result_refs={"receipt_id":"test-only-no-transport"})
            work.commit()
        self.run=start_turn(self.db.work,self.player)
        with self.assertRaises(ConstraintViolation) as error:
            self.settle(proposal(occurrence("same-definition-new-id"),version=3))
        self.assertEqual(error.exception.code,"once_event_already_occurred")
        self.settle(proposal(occurrence("free-new-action",None),version=3))
        old=self.service.settle(self.player,"room-a",first_run.turn_id,execution_id=first_run.execution_id,
            expected_revision=first_run.revision,proposal=first_plan)
        self.assertEqual(old,first)

    def test_expired_lease_and_revoked_control_after_review_cannot_commit(self):
        for hook in (lambda c,p:setattr(self.db,"clock",lambda:10**12),
                     lambda c,p:SessionService(self.db.work).remove_member(self.owner,"room-a",self.player.user_id)):
            # Each hook changes external state, so use a fresh fixture per case.
            self.setUp()
            with self.assertRaises((TurnConflict, AccessDenied)):
                self.settle(proposal(occurrence()), SettlementService(self.db.work, reviewer=TestReviewer(self.db, hook=hook)))
            with self.db.work() as work:
                self.assertIsNone(work.events.get("room-a", "actual-a"))

    def test_inventory_world_and_npc_changes_compose_without_card_overwrite(self):
        evidence=[{"kind":"game_event","id":"actual-a"}]
        plan=proposal(occurrence(), {"kind":"update_world","add_location_ids":["loc_z"],"elapsed_minutes":3,
            "variables":{"weather":"rain"},"evidence":evidence},
            {"kind":"update_npc","npc_id":"npc-1","location_id":"loc_z","conditions":["waiting"],
             "variables":{"mood":"alert"},"evidence":evidence},
            {"kind":"transfer_item","item_id":"item-1","expected_holder":{"kind":"location","id":"loc_x"},
             "destination":{"kind":"character","id":"actor-a"},"evidence":evidence})
        self.settle(plan)
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a","world","current").payload["elapsed_minutes"],3)
            self.assertEqual(work.states.get("room-a","npc","npc-1").payload["keeper_notes"],["test-private-npc"])
            self.assertEqual(work.states.get("room-a","inventory","item-1").payload["quantity"],1)

    def test_other_character_movement_and_inventory_transfer_are_rejected(self):
        evidence=[{"kind":"game_event","id":"actual-a"}]
        for step in ({"kind":"move_character","character_id":"actor-b","from_location_id":None,"to_location_id":"loc_y","evidence":evidence},
            {"kind":"transfer_item","item_id":"item-1","expected_holder":{"kind":"character","id":"actor-b"},
             "destination":{"kind":"character","id":"actor-a"},"evidence":evidence}):
            with self.assertRaises(AccessDenied):
                self.settle(proposal(occurrence(),step))

    def test_duplicate_information_and_forward_grants_are_rejected(self):
        grant={"kind":"grant_knowledge","value":{"knowledge_id":"k1","source_event_id":"actual-a",
            "disclosed_text":"公开","character_ids":["actor-a"]}}
        second=deepcopy(grant);second["value"]["knowledge_id"]="k2"
        for plan in (proposal(grant, occurrence()), proposal(occurrence(), grant, second)):
            with self.assertRaises(ConstraintViolation):
                self.settle(plan)

    def test_tampered_progress_snapshot_cannot_stand_in_for_history(self):
        with self.db.work() as work:
            row=work.states.get("room-a","progress","current")
            work.states.put("room-a","progress","current",{**row.payload,"confirmed_event_definition_ids":["event_a"]},expected_version=row.version)
            work.commit()
        with self.assertRaises(ConstraintViolation):
            self.settle(proposal())

    def test_narration_receives_only_approved_projection_and_requires_live_job(self):
        with self.db.work() as work:
            director=work.jobs.for_turn("room-a",self.run.turn_id,"director")
        with self.assertRaises(AccessDenied):
            self.service.narration_input(director)
        receipt=self.settle(self.full_plan())
        claim=JobService(self.db.work).claim("room-a",job_id("room-a",self.run.turn_id,"narration"),worker_id="test-narrator")
        value=self.service.narration_input(claim)
        self.assertEqual(value.receipt_id,receipt.receipt_id)
        output=value.model_dump_json()
        for secret in ("test-private-event","keeper_notes","scenario","review","evidence","test-only-private-keeper-material"):
            self.assertNotIn(secret,output)
        self.assertIn("批准的公开回应",output)
        self.db.clock=lambda:10**12
        with self.assertRaises(JobConflict):
            self.service.narration_input(claim)


if __name__=="__main__":unittest.main()
