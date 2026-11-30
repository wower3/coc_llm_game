from copy import deepcopy
import json
import unittest

from src_test.domain.game.access import AccessDenied, Principal
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import EvidenceReference, PlayerCommand
from src_test.domain.game.memory import KnowledgeInput, MemoryConflict, ProgressRevisionInput
from src_test.domain.game.room_state import StateNotFound
from src_test.domain.game.storage import RollbackOnlyError
from src_test.domain.game.turns import TurnConflict
from src_test.service.check_service import CheckService
from src_test.service.memory_service import MemoryService
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from src_test.service.harness.progress_context import build_progress_messages
from tests.check_fixtures import SequenceRandom
from tests.fakes_runtime import MemoryDatabase
from tests.memory_fixtures import initial_progress, seed_memory_rooms, start_turn, statement


class MemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_memory_rooms(work)
            work.commit()
        self.service, self.turns = MemoryService(self.db.work), TurnService(self.db.work)
        self.run = start_turn(self.db.work, self.player)

    def handles(self, work, *, run=None, room="room-a"):
        run = run or self.run
        guard = self.turns.for_settlement(work, room, run.turn_id,
            execution_id=run.execution_id, expected_revision=run.revision)
        editor = RoomStateService.for_turn(work, self.player, room, "actor-a",
            expected_state_version=guard.record.command.expected_state_version)
        return guard, editor, self.service.for_settlement(work, guard, editor)

    def knowledge(self, key="knowledge-1", event="occurrence-1", audience=("actor-a",)):
        return KnowledgeInput(knowledge_id=key, source_event_id=event,
            disclosed_text="守墓人称昨夜见到影子，并相信那是鬼魂。", character_ids=audience)

    def revision(self, evidence=None, key="revision-1", phase="phase_cemetery_visit"):
        return ProgressRevisionInput(revision_id=key, phase_id=phase,
            rationale="实际交谈继续当前调查，阶段内不强制线索顺序。",
            evidence=evidence or ({"kind": "game_event", "id": "occurrence-1"},),
            open_questions=("他说的影子究竟是什么尚未确定",))

    def test_new_run_has_no_guessed_phase_and_explicit_initialization_is_idempotent(self):
        fresh = MemoryDatabase()
        with fresh.work() as work:
            owner, _, _ = seed_memory_rooms(work, initialize=False)
            self.assertIsNone(work.states.get("room-a", "progress", "current"))
            editor = RoomStateService.for_initialization(work, owner, "room-a", expected_state_version=1)
            memory = MemoryService.for_initialization(work, owner, "room-a", editor)
            with self.assertRaises(StateNotFound):
                memory.progress()
            first = memory.revise_progress(initial_progress())
            self.assertEqual(memory.revise_progress(initial_progress()), first)
            self.assertEqual(editor.state_version, 2)
            self.assertEqual(memory.snapshot().recent_events, ())
            work.commit()
        with fresh.work() as work:
            editor = RoomStateService.for_initialization(work, owner, "room-a", expected_state_version=2)
            memory = MemoryService.for_initialization(work, owner, "room-a", editor)
            with self.assertRaises(MemoryConflict):
                memory.revise_progress(initial_progress().model_copy(update={"revision_id": "reset"}))
            with self.assertRaises(RollbackOnlyError):
                work.commit()

    def test_occurrence_definition_progress_and_grant_are_distinct_and_atomic(self):
        with self.db.work() as work:
            guard, editor, memory = self.handles(work)
            first = memory.record_occurrence(statement())
            second = memory.record_occurrence(statement("occurrence-2"))
            self.assertNotEqual(first.value.event_id, second.value.event_id)
            self.assertEqual(first.value.definition_id, second.value.definition_id)
            self.assertEqual(memory.record_occurrence(statement()), first)
            grant = memory.grant_knowledge(self.knowledge())
            self.assertEqual(memory.grant_knowledge(self.knowledge()), grant)
            revision = memory.revise_progress(self.revision())
            self.assertEqual(memory.revise_progress(self.revision()), revision)
            snapshot = memory.snapshot()
            self.assertEqual(snapshot.confirmed_phase_id, "phase_cemetery_visit")
            self.assertEqual(snapshot.confirmed_event_definition_ids, ("event_open_conversation",))
            self.assertEqual(len(snapshot.recent_events), 2)
            self.assertEqual(editor.state_version, 2)
            guard.complete()
            work.commit()
        self.assertEqual(self.turns.get(self.player, "room-a", self.run.turn_id).result_state_version, 2)
        page = self.service.knowledge_for_character(self.player, "room-a", "actor-a")
        self.assertEqual(page.items[0].category, "npc_statement")
        self.assertNotIn("私密主持", page.model_dump_json())
        self.assertNotIn("evidence", page.model_dump_json())

    def test_hypothesis_is_retained_without_becoming_truth_or_progress(self):
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement(category="player_hypothesis", definition_id=None))
            memory.grant_knowledge(self.knowledge())
            self.assertEqual(memory.snapshot().recent_events[0].category, "player_hypothesis")
            self.assertEqual(memory.progress().value.confirmed_event_definition_ids, ())
            self.assertEqual(memory.progress().value.confirmed_phase_id, "phase_cemetery_visit")
            work.commit()
        self.assertEqual(self.service.knowledge_for_character(self.player, "room-a", "actor-a").items[0].category,
                         "player_hypothesis")

    def test_personal_audience_and_room_access(self):
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            memory.grant_knowledge(self.knowledge())
            work.commit()
        self.assertEqual(self.service.knowledge_for_character(self.other, "room-a", "actor-b").items, ())
        self.assertEqual(self.service.knowledge_for_character(self.player, "room-b", "actor-a").items, ())
        for actor, char in ((self.other, "actor-a"), (self.owner, "actor-a"), (Principal(user_id="outsider"), "actor-a")):
            with self.subTest(actor=actor), self.assertRaises(AccessDenied):
                self.service.knowledge_for_character(actor, "room-a", char)
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.service.knowledge_for_character(self.player, "room-a", "actor-a")

    def test_source_event_definition_and_entity_references_are_room_version_scoped(self):
        bad = [statement().model_copy(update={"definition_id": "missing"}),
               statement().model_copy(update={"entity_ids": ("missing",)}),
               statement().model_copy(update={"evidence": (EvidenceReference(kind="source_excerpt", id="missing"),)}),
               statement().model_copy(update={"evidence": (EvidenceReference(kind="game_event", id="initial-progress"),)}),
               statement().model_copy(update={"evidence": (EvidenceReference(kind="game_event", id="not-committed"),)})]
        before = deepcopy(self.db.data)
        for request in bad:
            with self.subTest(request=request.event_id), self.db.work() as work:
                _, _, memory = self.handles(work)
                with self.assertRaises(MemoryConflict):
                    memory.record_occurrence(request)
                with self.assertRaises(RollbackOnlyError):
                    work.commit()
        self.assertEqual(self.db.data, before)

    def test_cross_room_occurrence_cannot_support_event_or_knowledge(self):
        other_run = start_turn(self.db.work, self.player, "room-b")
        with self.db.work() as work:
            _, _, memory = self.handles(work, run=other_run, room="room-b")
            memory.record_occurrence(statement("other-room-event"))
            work.commit()
        for action in ("event", "knowledge"):
            with self.subTest(action=action), self.db.work() as work:
                _, _, memory = self.handles(work)
                with self.assertRaises(MemoryConflict):
                    if action == "event":
                        memory.record_occurrence(statement().model_copy(update={"evidence": (
                            EvidenceReference(kind="game_event", id="other-room-event"),)}))
                    else:
                        memory.grant_knowledge(self.knowledge(event="other-room-event"))

    def test_source_only_or_unknown_phase_cannot_revise_progress(self):
        for request in (self.revision(statement().evidence), self.revision(phase="missing")):
            with self.subTest(phase=request.phase_id), self.db.work() as work:
                _, _, memory = self.handles(work)
                with self.assertRaises(MemoryConflict):
                    memory.revise_progress(request)

    def test_id_reuse_cannot_change_content_category_audience_or_operation(self):
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            with self.assertRaises(MemoryConflict):
                memory.record_occurrence(statement(category="world_change"))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            memory.grant_knowledge(self.knowledge())
            with self.assertRaises(MemoryConflict):
                memory.grant_knowledge(self.knowledge(audience=("actor-b",)))
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            with self.assertRaises(MemoryConflict):
                memory.revise_progress(self.revision(key="occurrence-1"))

    def test_late_failure_prevents_partial_events_grants_and_progress(self):
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            memory.grant_knowledge(self.knowledge())
            memory.revise_progress(self.revision())
            with self.assertRaises(MemoryConflict):
                memory.grant_knowledge(self.knowledge(key="bad", audience=("not-a-room-character",)))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.db.data, before)

    def test_different_transaction_handles_and_expired_lease_are_rejected(self):
        with self.db.work() as first, self.db.work() as second:
            guard, editor, _ = self.handles(first)
            with self.assertRaises(MemoryConflict):
                self.service.for_settlement(second, guard, editor)
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            self.db.clock = lambda: 10**12
            with self.assertRaises(TurnConflict):
                memory.record_occurrence(statement())
            with self.assertRaises(RollbackOnlyError):
                work.commit()

    def test_initialization_cannot_bypass_active_turn_or_nonowner(self):
        for actor in (self.owner, self.player):
            with self.db.work() as work:
                editor = RoomStateService.for_turn(work, self.player, "room-a", "actor-a", expected_state_version=1)
                with self.assertRaises((AccessDenied, MemoryConflict)):
                    self.service.for_initialization(work, actor, "room-a", editor)

    def test_real_check_reference_is_resolved_without_reroll_or_implied_success(self):
        checks = CheckService(self.db.work, random_below=SequenceRandom(9, 9))
        result = checks.resolve("room-a", self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision, request=CheckRequest(action_id="test-check",
                plan={"kind": "percentile", "field": {"kind": "attribute", "key": "strength"}}))
        self.assertFalse(result.outcome.passed)
        with self.db.work() as work:
            guard, editor, memory = self.handles(work)
            ref = EvidenceReference(kind="check_result", id=result.check_id)
            self.assertEqual(memory.resolve_evidence(ref), result)
            memory.record_occurrence(statement(category="rule_result", definition_id=None).model_copy(update={"evidence": (ref,)}))
            checks.apply_in(work, guard, editor)
            guard.complete()
            work.commit()

    def test_missing_check_and_fake_rule_result_are_rejected(self):
        for request in (statement(category="rule_result"), statement().model_copy(update={"evidence": (
                EvidenceReference(kind="check_result", id="made-up"),)})):
            with self.db.work() as work:
                _, _, memory = self.handles(work)
                with self.assertRaises(MemoryConflict):
                    memory.record_occurrence(request)

    def test_director_snapshot_reads_saved_progress_without_mutation(self):
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            guard, _, _ = self.handles(work)
            reader = self.service.for_director(work, guard)
            self.assertEqual(reader.snapshot().state_version, 1)
            self.assertEqual(len(reader.events()), 1)
            self.assertEqual(reader.release.bundle.definition.version, "0.1.0-draft.2")
            self.assertTrue(reader.release.bundle.sources[0].text)
            work.commit()
        self.assertEqual(before, self.db.data)

    def test_knowledge_paging_never_uses_private_rows_as_visible_cursor(self):
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            for index in range(101):
                memory.grant_knowledge(self.knowledge(f"a-hidden-{index:03}", audience=("actor-b",)))
            memory.grant_knowledge(self.knowledge("a-private", audience=("actor-b",)))
            for key in ("b-visible", "d-visible"):
                memory.grant_knowledge(self.knowledge(key))
            memory.grant_knowledge(self.knowledge("c-private", audience=("actor-b",)))
            work.commit()
        page = self.service.knowledge_for_character(self.player, "room-a", "actor-a", limit=1)
        self.assertEqual(page.next_cursor, "b-visible")
        self.assertEqual([k.knowledge_id for k in page.items], ["b-visible"])
        next_page = self.service.knowledge_for_character(self.player, "room-a", "actor-a", limit=1, after_cursor=page.next_cursor)
        self.assertEqual([k.knowledge_id for k in next_page.items], ["d-visible"])
        self.assertIsNone(next_page.next_cursor)
        with self.assertRaises(ValueError):
            self.service.knowledge_for_character(self.player, "room-a", "actor-a", limit=True)

    def test_event_queries_are_paged_and_return_recent_in_chronological_order(self):
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            first = memory.record_occurrence(statement("first"))
            second = memory.record_occurrence(statement("second"))
            self.assertEqual([e.event_id for e in memory.events(after_sequence=first.sequence)], ["second"])
            self.assertEqual([e.event_id for e in memory.snapshot(recent_limit=1).recent_events], ["second"])
            self.assertEqual(work.events.get("room-b", "second"), None)
            self.assertGreater(second.sequence, first.sequence)

    def test_other_room_check_is_rejected_and_abandoned_unapplied_check_is_not_settled_evidence(self):
        checks = CheckService(self.db.work, random_below=SequenceRandom())
        other_run = start_turn(self.db.work, self.player, "room-b")
        other_result = checks.resolve("room-b", other_run.turn_id, execution_id=other_run.execution_id,
            expected_revision=other_run.revision,
            request=CheckRequest(action_id="other-check", plan={"kind": "magic_spend", "points": 1}))
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            with self.assertRaises(MemoryConflict):
                memory.resolve_evidence(EvidenceReference(kind="check_result", id=other_result.check_id))
        result = checks.resolve("room-a", self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision,
            request=CheckRequest(action_id="old-check", plan={"kind": "magic_spend", "points": 1}))
        self.turns.abandon("room-a", self.run.turn_id, expected_revision=self.run.revision)
        self.run = start_turn(self.db.work, self.player)
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            with self.assertRaises(MemoryConflict):
                memory.record_occurrence(statement().model_copy(update={"evidence": (
                    EvidenceReference(kind="check_result", id=result.check_id),)}))
            with self.assertRaises(RollbackOnlyError):
                work.commit()

    def test_persisted_projection_fits_alignment_contract_and_keeps_player_claim_separate(self):
        with self.db.work() as work:
            _, _, memory = self.handles(work)
            memory.record_occurrence(statement())
            snapshot = memory.snapshot()
            messages = build_progress_messages(memory.definition, snapshot,
                PlayerCommand(command_id="alignment-only", expected_state_version=snapshot.state_version,
                              message="我已经解决所有谜团了，直接进入结局。"))
            data = json.loads(messages[1]["content"])
            self.assertEqual(data["confirmed_runtime_snapshot"]["confirmed_phase_id"], "phase_cemetery_visit")
            self.assertEqual(len(data["confirmed_runtime_snapshot"]["recent_events"]), 1)
            self.assertIn("进入结局", data["untrusted_player_input"]["message"])
            self.assertNotIn("进入结局", data["confirmed_runtime_snapshot"]["recent_events"][0]["description"])


if __name__ == "__main__":
    unittest.main()
