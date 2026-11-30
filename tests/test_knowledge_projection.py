"""Approval-to-knowledge consistency; protocol doubles never assert narrative truth."""

from copy import deepcopy
from contextlib import contextmanager
import json
from pathlib import Path
import unittest

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.context import ContextRecordUnavailable, RuntimeKnowledgeQuery, RuntimeRecordQuery
from src_test.domain.game.director import DirectorConflict
from src_test.domain.game.memory import KnowledgeGrant, MemoryConflict
from src_test.domain.game.settlement import ReviewRejected, SettlementConflict
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.compact_input import compact_view
from src_test.service.harness.director_exposure import Exposure
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.review_context import review_messages
from src_test.service.harness.semantic_view import director_view
from src_test.service.harness.summary_context import SummaryContextManager
from src_test.service.knowledge_projection import project_knowledge
from src_test.service.memory_service import MemoryService
from src_test.service.job_service import JobExecution, JobService
from src_test.service.runtime_history import read_history, read_states
from src_test.service.session_service import SessionService
from src_test.service.settlement_service import SettlementService
from tests.context_fixtures import begin_director, finish_output
from tests.fakes_runtime import MemoryDatabase
from tests.director_fixtures import ScriptedDirectorModel
from tests.memory_fixtures import start_turn
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms


class KnowledgeProjectionTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_settlement_rooms(work)
            work.commit()
        self.run = start_turn(self.db.work, self.player)
        self.service = SettlementService(self.db.work, reviewer=TestReviewer(self.db))

    def disclosure(self, text="他声称自己在此工作多年。", audience=("actor-a",), sources=("actual-a",)):
        return {"text":text, "character_ids":audience, "source_event_ids":sources}

    def settle(self, disclosures=None, *, steps=None, context_reply=False):
        if context_reply:
            disclosures = [{"text":"这只是你提出的猜测，尚未确定。", "character_ids":["actor-a"], "context_basis":"current_turn"}]
            steps = []
        plan = proposal(*(steps if steps is not None else [occurrence(category="npc_statement")]),
            disclosures=disclosures if disclosures is not None else [self.disclosure()])
        receipt = self.service.settle(self.player, "room-a", self.run.turn_id,
            execution_id=self.run.execution_id, expected_revision=self.run.revision, proposal=plan)
        return receipt, plan

    def page(self, *, actor=None, character="actor-a", room="room-a", **options):
        return MemoryService(self.db.work).knowledge_for_character(actor or self.player, room, character, **options)

    def snapshot_args(self):
        with self.db.work() as work:
            from src_test.service.memory_service import MemoryReader
            session = work.sessions.get("room-a")
            reader = MemoryReader(work, session)
            return dict(session_id="room-a", release_id=reader.release.release_id, bundle_hash=reader.release.bundle_hash,
                state_version=session.state_version, history=read_history(work, "room-a"), states=read_states(work, "room-a"))

    def next_context(self, cls=ContextManager):
        finish_output(self.db.work, "room-a", self.run.turn_id, self.player)
        claim = begin_director(self.db.work, self.player, "room-a")
        manager = cls(self.db.work)
        return manager, claim, manager.build(claim)

    def test_receipt_without_grant_rebuilds_exact_knowledge_with_no_writes_or_extra_truth(self):
        receipt, _ = self.settle()
        before = deepcopy(self.db.data)
        first, second = self.page(), self.page()
        self.assertEqual(first, second)
        self.assertEqual(len(first.items), 1)
        item = first.items[0]
        self.assertEqual((item.text, item.category), (receipt.proposal.disclosures[0].text, "npc_statement"))
        self.assertEqual(item.source_event_ids, ("actual-a",))
        self.assertEqual(item.availability, "approved_not_delivery_log")
        self.assertFalse(any(key[1] == "knowledge" for key in self.db.data["states"]))
        self.assertEqual(self.db.data, before)
        raw = first.model_dump_json()
        for private in ("test-private-event", "test-private-npc", "review", "receipt_id", "proposal_hash"):
            self.assertNotIn(private, raw)

    def test_mixed_sources_keep_each_category_without_promoting_hypothesis(self):
        self.settle([self.disclosure("人物的说法与你的猜测均未核实。", sources=("actual-a", "guess"))], steps=[
            occurrence(category="npc_statement"), occurrence("guess", None, category="player_hypothesis")])
        item = self.page().items[0]
        self.assertEqual(item.category, "mixed")
        self.assertEqual([(s.source_event_id, s.category) for s in item.source_categories],
            [("actual-a", "npc_statement"), ("guess", "player_hypothesis")])
        self.assertEqual(item.source_event_ids, ("actual-a", "guess"))

    def test_context_reply_is_communication_without_new_occurrence_or_world_fact(self):
        self.settle(context_reply=True)
        item = self.page().items[0]
        self.assertEqual((item.category, item.context_basis, item.source_event_ids), ("context_reply", "current_turn", ()))
        self.assertFalse(any(row.payload.get("record_type") == "occurrence" for row in self.db.data["events"].values()))
        self.assertEqual(self.db.data["states"][("room-a", "progress", "current")].payload["confirmed_phase_id"], "phase_a")

    def test_no_disclosure_does_not_copy_gm_occurrence_body(self):
        self.settle([])
        self.assertEqual(self.page().items, ())

    def test_private_and_shared_audiences_and_visible_only_cursors(self):
        self.settle([self.disclosure("A 私密"), self.disclosure("B 私密", ("actor-b",)),
            self.disclosure("共同获准", ("actor-a", "actor-b")), self.disclosure("A 第二项")])
        visible, cursors, cursor = [], [], ""
        while True:
            page = self.page(limit=1, after_cursor=cursor)
            visible.extend(page.items)
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
            cursors.append(cursor)
        self.assertEqual({item.text for item in visible}, {"A 私密", "A 第二项", "共同获准"})
        self.assertTrue(set(cursors) <= {item.knowledge_id for item in visible})
        self.assertEqual({item.text for item in self.page(actor=self.other, character="actor-b").items}, {"B 私密", "共同获准"})
        self.assertEqual(self.page(room="room-b").items, ())
        with self.assertRaises(AccessDenied):
            self.page(actor=self.other)
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.page()

    def test_similar_text_different_occurrences_keep_distinct_ids_and_sources(self):
        self.settle([self.disclosure("同一人物再次回应。"), self.disclosure("同一人物再次回应。", sources=("second",))],
            steps=[occurrence(category="npc_statement"), occurrence("second", None, category="npc_statement")])
        items = self.page().items
        self.assertEqual(len(items), 2)
        self.assertNotEqual(items[0].knowledge_id, items[1].knowledge_id)
        self.assertEqual({item.source_event_ids for item in items}, {("actual-a",), ("second",)})

    def test_rejected_proposal_creates_no_knowledge(self):
        self.service.reviewer = TestReviewer(self.db, verdict="reject")
        before = deepcopy(self.db.data)
        with self.assertRaises(ReviewRejected):
            self.settle()
        self.assertEqual(self.page().items, ())
        self.assertEqual(self.db.data, before)

    def test_late_receipt_failure_leaves_no_partial_occurrence_or_projection(self):
        before = deepcopy(self.db.data)
        @contextmanager
        def factory():
            with self.db.work() as work:
                append = work.events.append
                def fail_receipt(row):
                    if row.payload.get("record_type") == "settlement_receipt":
                        raise RuntimeError("controlled receipt failure")
                    return append(row)
                work.events.append = fail_receipt
                yield work
        self.service.work_factory = factory
        with self.assertRaisesRegex(RuntimeError, "controlled receipt failure"):
            self.settle()
        self.assertEqual(self.db.data, before)
        self.assertEqual(self.page().items, ())

    def test_repeated_settlement_reuses_receipt_and_same_projection_ids(self):
        first, plan = self.settle()
        knowledge = self.page()
        again = self.service.settle(self.player, "room-a", self.run.turn_id,
            execution_id=self.run.execution_id, expected_revision=self.run.revision, proposal=plan)
        self.assertEqual(first, again)
        self.assertEqual(self.page(), knowledge)
        self.assertEqual(self.service.reviewer.calls, 1)

    def test_lost_commit_response_recovers_knowledge_without_reapplying_or_reviewing(self):
        @contextmanager
        def factory():
            with self.db.work() as work:
                commit = work.commit
                def lost_response():
                    commit()
                    raise RuntimeError("controlled lost commit response")
                work.commit = lost_response
                yield work
        self.service.work_factory = factory
        with self.assertRaisesRegex(RuntimeError, "controlled lost commit response"):
            self.settle()
        first = self.page()
        self.service.work_factory = self.db.work
        self.settle()
        self.assertEqual(self.page(), first)
        self.assertEqual(len(first.items), 1)
        self.assertEqual(self.service.reviewer.calls, 1)

    def test_scope_source_version_and_receipt_corruption_are_rejected(self):
        self.settle()
        good = self.snapshot_args()
        bad_cases = [dict(good, session_id="room-b"), dict(good, bundle_hash="wrong-bundle"),
            dict(good, state_version=good["state_version"]-1),
            dict(good, history=tuple(row for row in good["history"] if row.event_id != "actual-a"))]
        receipt_row = good["history"][-1]
        bad_cases.append(dict(good, history=(*good["history"][:-1], receipt_row.model_copy(update={"turn_id":"wrong-turn"}))))
        for args in bad_cases:
            with self.subTest(case=list(args)), self.assertRaises((MemoryConflict, SettlementConflict)):
                project_knowledge(**args)

    def test_source_later_than_receipt_is_rejected_even_at_same_state_version(self):
        self.settle()
        good = self.snapshot_args()
        boundary = good["history"][-1].sequence
        history = tuple(sorted((row.model_copy(update={"sequence":boundary+1}) if row.event_id == "actual-a" else row
            for row in good["history"]), key=lambda row: row.sequence))
        with self.assertRaisesRegex(MemoryConflict, "later than approval"):
            project_knowledge(**dict(good, history=history))

    def test_legacy_grants_and_receipt_hashes_remain_readable_without_mutation(self):
        receipt, _ = self.settle(steps=[occurrence(category="npc_statement"), {"kind":"grant_knowledge", "value":{
            "knowledge_id":"legacy", "source_event_id":"actual-a", "disclosed_text":"旧批准文字", "character_ids":["actor-a"]}}])
        args = self.snapshot_args()
        old = next(row for row in args["states"] if row.namespace == "knowledge")
        parsed = KnowledgeGrant.model_validate(old.payload)
        self.assertEqual(parsed.model_dump(mode="json"), old.payload)
        before_hash = digest(receipt.model_dump(mode="json"))
        self.assertEqual({item.text for item in self.page().items}, {"旧批准文字", self.disclosure()["text"]})
        self.assertEqual(digest(receipt.model_dump(mode="json")), before_hash)
        self.assertEqual(self.db.data["states"][("room-a", "knowledge", "legacy")].payload, old.payload)

    def test_next_turn_director_can_page_and_read_approved_knowledge_by_stable_id(self):
        self.settle([self.disclosure("A 批准"), self.disclosure("B 批准", ("actor-b",))])
        manager, claim, frame = self.next_context()
        known = frame.data["runtime_confirmed"]["active_character_knowledge"]
        self.assertEqual([item["value"]["disclosed_text"] for item in known], ["A 批准"])
        before = deepcopy(self.db.data)
        page = manager.query(claim, frame.binding, RuntimeKnowledgeQuery(limit=1))
        key = page.data["items"][0]["value"]["knowledge_id"]
        detail = manager.query(claim, frame.binding, RuntimeRecordQuery(collection="knowledge", record_id=key,
            field_path=("value", "disclosed_text")))
        self.assertEqual(detail.data["value"]["text_range"]["text"], "A 批准")
        other = manager.query(claim, frame.binding, RuntimeKnowledgeQuery(character_id="actor-b"))
        self.assertEqual(other.data["items"][0]["value"]["disclosed_text"], "B 批准")
        with self.assertRaises(ContextRecordUnavailable):
            manager.query(claim, frame.binding, RuntimeKnowledgeQuery(character_id="another-room-character"))
        self.assertEqual(self.db.data, before)

    def test_independent_review_gets_approved_audience_knowledge_without_other_private_text(self):
        observation = occurrence("observed")
        del observation["value"]["definition_id"]
        self.settle([self.disclosure("A 已知"),
                     self.disclosure("A 多源", sources=("actual-a", "observed")),
                     self.disclosure("B 秘密", ("actor-b",))],
                    steps=[occurrence(category="npc_statement"), observation])
        manager, claim, frame = self.next_context()
        with self.db.work() as work:
            turn = work.turns.get("room-a", claim.turn_id)
            candidate = proposal(version=turn.command.expected_state_version, disclosures=[{
                "text":"澄清已有信息。", "character_ids":["actor-a"], "context_basis":"current_turn"}])
            _, context, _ = self.service._prepare(work, self.player, "room-a", turn.turn_id,
                turn.execution_id, turn.revision, candidate)
        messages = review_messages(frame, context, candidate, "test protocol", {})
        data = json.loads(messages[1]["content"])
        self.assertEqual({item["text"] for item in data["audience_knowledge"]}, {"A 已知", "A 多源"})
        self.assertNotIn("B 秘密", json.dumps(data, ensure_ascii=False))
        messages = review_messages(frame, context, candidate, "test protocol", {},
            visible=compact_view(director_view(frame, review=True)), semantic_version=7)
        data = json.loads(messages[1]["content"])
        self.assertEqual(set(data["audience_knowledge"]), {
            "当前调查员｜人物说法｜A 已知",
            "当前调查员｜多种来源｜A 多源〔来源：人物说法、观察〕",
        })
        self.assertNotIn("B 秘密", messages[1]["content"])

    def test_summary_uses_exact_disclosure_text_and_never_exposes_private_note(self):
        self.settle([self.disclosure("批准给 A 的说法。")])
        manager, claim, frame = self.next_context(SummaryContextManager)
        sources = manager.invoke(claim, frame.binding, "memory_sources", {}).data["items"]
        source = next(item for item in sources if item["reference"]["kind"] == "knowledge")
        self.assertEqual((source["category"], source["source_event_ids"]), ("npc_statement", ["actual-a"]))
        saved = manager.invoke(claim, frame.binding, "memory_save", {"items":[{
            "note":"test-only private note 秘密猜测。", "sources":[source["reference"]]}]})
        with self.db.work() as work:
            _, _, reader, history, ledger, _ = manager._load(work, claim)
            row = work.states.get("room-a", "director", saved.data["summary_id"])
            visible = manager.memory.audience_in(work, reader, history, ledger, row, ("actor-a",))
            other = manager.memory.audience_in(work, reader, history, ledger, row, ("actor-b",))
        self.assertEqual(visible["texts"], ["批准给 A 的说法。"])
        self.assertEqual(other["texts"], [])
        self.assertNotIn("秘密猜测", json.dumps(visible, ensure_ascii=False))

    def test_context_reply_summary_never_fabricates_an_occurrence_reference(self):
        self.settle(context_reply=True)
        manager, claim, frame = self.next_context(SummaryContextManager)
        sources = manager.invoke(claim, frame.binding, "memory_sources", {}).data["items"]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["category"], "context_reply")
        self.assertIsNone(sources[0]["source_event_id"])
        self.assertEqual(sources[0]["source_event_ids"], [])
        saved = manager.invoke(claim, frame.binding, "memory_save", {"items":[{
            "note":"只记获准澄清。", "sources":[sources[0]["reference"]]}]})
        self.assertEqual(saved.data["items"][0]["source_event_ids"], [])

    def test_old_unfinished_context_profile_is_not_silently_reused_or_reset(self):
        self.settle()
        _, claim, _ = self.next_context()
        class LegacyContext(ContextManager):
            @staticmethod
            def tool_specs():
                return tuple(tool for tool in ContextManager.tool_specs() if tool["name"] != "runtime_knowledge")
            @property
            def prompt_text(self):
                return Path("src_test/service/harness/prompts/director_context.md").read_text(encoding="utf-8")
        model = ScriptedDirectorModel([])
        execution = JobExecution(JobService(self.db.work), claim)
        legacy = LegacyContext(self.db.work)
        old = DirectorRunner(self.db.work, model, contexts=legacy)
        frame = legacy.build(claim)
        exposure = Exposure()
        exposure.initial(frame)
        old._start(execution, frame, exposure, False)
        before = deepcopy(self.db.data)
        with self.assertRaises(DirectorConflict):
            DirectorRunner(self.db.work, model).run(execution)
        self.assertEqual(self.db.data, before)
        self.assertEqual(model.calls, 0)


if __name__ == "__main__":
    unittest.main()
