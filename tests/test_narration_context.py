from copy import deepcopy
from contextlib import contextmanager
import json
import unittest

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.narration import (
    NarrationBinding, NarrationBudget, NarrationBudgetExceeded, NarrationContextError,
    NarrationHistoryQuery, NarrationStyle,
)
from src_test.domain.game.settlement import SettlementConflict
from src_test.domain.game.storage import GameEventRecord
from src_test.service.harness.narration_context import NarrationContextManager
from src_test.service.job_service import JobService
from tests.narration_fixtures import history_receipt, insert_memory_history, memory_context


def disclosure(text, *audience):
    return {"text":text, "character_ids":audience, "source_event_ids":["current-private-event-id"]}


class NarrationContextTests(unittest.TestCase):
    def setUp(self):
        self.db, _, _, _, self.execution, self.receipt = memory_context(disclosures=[
            disclosure("仅甲获准知道的当前信息", "actor-a"),
            disclosure("仅乙获准知道的当前信息", "actor-b"),
            disclosure("本轮共同获准信息", "actor-b", "actor-a")])
        self.contexts = NarrationContextManager(self.db.work)

    def frame(self, audience=("actor-a",), contexts=None):
        return (contexts or self.contexts).build(self.execution.claim, character_ids=audience)

    def read(self, frame=None, **query):
        frame = frame or self.frame()
        return self.contexts.query(self.execution.claim, frame.binding, NarrationHistoryQuery(**query))

    def historical(self):
        insert_memory_history(self.db, self.receipt,
            [("历史甲私密", ["actor-a"]), ("历史乙私密", ["actor-b"])],
            [("历史共同可见", ["actor-a", "actor-b"])])

    def test_current_disclosures_are_partitioned_by_exact_audience(self):
        self.assertEqual(self.contexts.groups(self.execution.claim), (("actor-a",), ("actor-b",), ("actor-a","actor-b")))
        for audience, expected in [(("actor-a",),"仅甲"), (("actor-b",),"仅乙"), (("actor-a","actor-b"),"共同")]:
            data = self.frame(audience).data["current_approved_disclosures"]
            self.assertEqual(len(data), 1)
            self.assertIn(expected, data[0]["text"])

    def test_expression_identifies_single_or_group_without_exposing_character_ids(self):
        self.assertEqual(self.frame().data["expression"]["audience_form"], "single_character")
        self.assertEqual(self.frame(("actor-a","actor-b")).data["expression"]["audience_form"], "shared_group")
        self.assertNotIn("actor-a", json.dumps(self.frame().messages))

    def test_model_messages_never_include_private_state_metadata_or_director_input(self):
        with self.db.work() as work:
            work.states.put("room-a", "director", "private-work", {"secret":"FORBIDDEN_DRAFT_AND_REVIEW"})
            work.commit()
        value = self.frame()
        messages = json.dumps(value.messages, ensure_ascii=False)
        for private in ("test-private-event", "test-private-npc", "keeper_notes", "FORBIDDEN_DRAFT_AND_REVIEW",
                        "current-private-event-id", "actor-a", "phase_a", self.receipt.review.reason,
                        self.receipt.receipt_id, self.receipt.bundle_hash):
            self.assertNotIn(private, messages)
        self.assertNotIn("binding", value.model_dump())
        self.assertEqual(len(value.messages), 2)
        self.assertNotIn("仅乙", messages)
        self.assertNotIn("共同获准", messages)

    def test_group_history_requires_visibility_for_every_recipient(self):
        self.historical()
        frame = self.frame(("actor-a", "actor-b"))
        text = json.dumps(frame.data, ensure_ascii=False)
        self.assertIn("历史共同可见", text)
        self.assertNotIn("历史甲私密", text)
        self.assertNotIn("历史乙私密", text)
        self.assertNotIn("PRIVATE_REVIEW_REASON", text)
        self.assertEqual([v.text for v in self.read(frame).items], ["历史共同可见"])

    def test_single_recipient_can_read_common_and_own_history_but_not_anothers(self):
        self.historical()
        text = json.dumps(self.frame().data, ensure_ascii=False)
        self.assertIn("历史甲私密", text)
        self.assertIn("历史共同可见", text)
        self.assertNotIn("历史乙私密", text)
        self.assertEqual(len(self.read().items), 2)

    def test_history_is_explicitly_not_a_delivery_record_or_raw_event(self):
        self.historical()
        page = self.read()
        self.assertEqual(page.history_kind, "approved_disclosures_not_delivery_log")
        for item in page.items:
            self.assertEqual(set(item.model_dump()), {"ref", "text"})
            self.assertTrue(item.ref.startswith("disclosure-"))
        self.assertNotIn("private-history-event", page.model_dump_json())

    def test_tool_schema_cannot_select_audience_room_receipt_or_file(self):
        tools = self.contexts.tool_specs()
        self.assertEqual([t["name"] for t in tools], ["narration_history"])
        self.assertFalse(tools[0]["parameters"]["additionalProperties"])
        for key in ("character_ids", "session_id", "receipt_id", "path", "field_path"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                self.contexts.invoke(self.execution.claim, self.frame().binding, "narration_history", {key:"private"})

    def test_director_rule_and_write_tools_are_rejected(self):
        for name in ("scenario_excerpt", "source_search", "source_range", "runtime_record", "runtime_history",
                     "calculate_check", "propose_settlement", "request_check_confirmation", "sql"):
            with self.subTest(name=name), self.assertRaises(AccessDenied):
                self.contexts.invoke(self.execution.claim, self.frame().binding, name, {})

    def test_unapproved_partial_union_unsorted_or_duplicate_audience_is_rejected(self):
        for group in ((), ("actor-z",), ("actor-a","actor-b","actor-z"), ("actor-b","actor-a"), ("actor-a","actor-a")):
            with self.subTest(group=group), self.assertRaises(AccessDenied):
                self.frame(group)

    def test_reading_does_not_change_world_jobs_events_or_outbox(self):
        self.historical()
        before = deepcopy(self.db.data)
        self.contexts.groups(self.execution.claim)
        frame = self.frame()
        self.read(frame)
        self.assertEqual(self.db.data, before)

    def test_heartbeat_keeps_binding_valid_but_old_claim_is_rejected(self):
        frame = self.frame()
        old = self.execution.claim
        self.execution.heartbeat()
        self.read(frame)
        with self.assertRaises(JobConflict):
            self.contexts.query(old, frame.binding, NarrationHistoryQuery())

    def test_expired_or_taken_over_execution_cannot_read(self):
        frame = self.frame()
        old = self.execution.claim
        self.db.clock = lambda:old.lease_until
        with self.assertRaises(JobConflict):self.read(frame)
        self.execution.claim = JobService(self.db.work).claim("room-a", old.job_id, worker_id="new-worker")
        with self.assertRaises(AccessDenied):self.read(frame)
        self.assertEqual(self.frame().data, frame.data)

    def test_binding_cannot_be_reused_for_another_group_or_room(self):
        original = self.frame().binding
        for changed in ({"character_ids":("actor-b",)}, {"session_id":"room-b"}, {"receipt_id":"invented"}):
            binding = NarrationBinding.model_validate({**original.model_dump(), **changed})
            with self.assertRaises(AccessDenied):
                self.contexts.query(self.execution.claim, binding, NarrationHistoryQuery())

    def test_profile_change_invalidates_previous_context(self):
        frame = self.frame()
        changed = NarrationContextManager(self.db.work, style=NarrationStyle(person="third"))
        with self.assertRaises(AccessDenied):
            changed.query(self.execution.claim, frame.binding, NarrationHistoryQuery())

    def test_current_receipt_change_cannot_reuse_previous_binding(self):
        frame = self.frame()
        key = ("room-a", self.receipt.receipt_id)
        row = self.db.data["events"][key]
        payload = deepcopy(row.payload)
        payload["review"]["reason"] = "changed private explanation"
        self.db.data["events"][key] = row.model_copy(update={"payload":payload})
        with self.assertRaises(AccessDenied):self.read(frame)

    def test_wrong_job_kind_and_legacy_narration_without_receipt_fail_closed(self):
        key = ("room-a", self.execution.claim.job_id)
        job = self.db.data["jobs"][key]
        for changes, error in (({"kind":"publication"}, AccessDenied), ({"input_refs":{}}, NarrationContextError)):
            changed = job.model_copy(update=changes)
            self.db.data["jobs"][key] = changed
            with self.assertRaises(error):self.contexts.groups(changed)
        self.db.data["jobs"][key] = job

    def test_receipt_column_or_input_version_mismatch_is_rejected(self):
        key = ("room-a", self.execution.claim.job_id)
        job = self.db.data["jobs"][key]
        changed = job.model_copy(update={"input_refs":{**job.input_refs,"state_version":"999"}})
        self.db.data["jobs"][key] = changed
        with self.assertRaises(NarrationContextError):self.contexts.groups(changed)
        self.db.data["jobs"][key] = job
        event_key = ("room-a", self.receipt.receipt_id)
        self.db.data["events"][event_key] = self.db.data["events"][event_key].model_copy(update={"turn_id":"other"})
        with self.assertRaises(SettlementConflict):self.frame()

    def test_pagination_only_accepts_visible_opaque_cursors(self):
        self.historical()
        frame = self.frame()
        first = self.read(frame, limit=1)
        self.assertEqual(first.next_cursor, first.items[0].ref)
        second = self.read(frame, after_ref=first.next_cursor, limit=1)
        self.assertEqual(second.items[0].text, "历史共同可见")
        self.assertIsNone(second.next_cursor)
        private = self.read(self.frame(("actor-b",)), limit=1).items[0].ref
        for cursor in (private, "invented", "private-history-event-0"):
            with self.assertRaises(AccessDenied):self.read(frame, after_ref=cursor)

    def test_later_receipts_never_enter_an_earlier_narration_context(self):
        before = self.frame()
        with self.db.work() as work:
            work.events.append(history_receipt(self.receipt, "future", [("FUTURE_UNAVAILABLE", ["actor-a"])], version=4))
            work.commit()
        self.assertEqual(self.frame(), before)
        self.assertFalse(self.read(before).items)

    def test_current_disclosures_over_budget_are_not_truncated_or_silently_dropped(self):
        db, _, _, _, execution, _ = memory_context(disclosures=[disclosure("批准内容" * 3000, "actor-a")])
        contexts = NarrationContextManager(db.work, budget=NarrationBudget(max_context_chars=4000))
        with self.assertRaises(NarrationBudgetExceeded):contexts.build(execution.claim, character_ids=("actor-a",))

    def test_context_can_omit_whole_history_but_query_preserves_full_text(self):
        text = "历史信息" * 900
        insert_memory_history(self.db, self.receipt, [(text, ["actor-a"])])
        contexts = NarrationContextManager(self.db.work, budget=NarrationBudget(max_context_chars=4000))
        frame = self.frame(contexts=contexts)
        self.assertTrue(frame.data["has_earlier_visible_history"])
        self.assertEqual(frame.data["approved_history_not_delivery_log"], [])
        self.assertEqual(contexts.query(self.execution.claim, frame.binding, NarrationHistoryQuery()).items[0].text, text)

    def test_history_item_exceeding_query_budget_does_not_advance_or_shorten(self):
        text = "完整历史" * 800
        insert_memory_history(self.db, self.receipt, [(text, ["actor-a"])])
        frame = self.frame()
        with self.assertRaises(NarrationBudgetExceeded):self.read(frame, max_chars=1000)
        self.assertEqual(self.read(frame, max_chars=8000).items[0].text, text)

    def test_scan_budget_stops_even_if_only_private_events_were_found(self):
        current_key = ("room-a", self.receipt.receipt_id)
        old = self.db.data["events"][current_key]
        for i in range(105):
            key = "synthetic-private-"+str(i)
            self.db.data["events"][("room-a",key)] = GameEventRecord(session_id="room-a",event_id=key,
                state_version=2,category="observation",payload={"private":"HIDDEN"},sequence=100+i)
        self.db.data["events"][current_key] = old.model_copy(update={"sequence":1000})
        contexts = NarrationContextManager(self.db.work, budget=NarrationBudget(max_scan_records=100))
        with self.assertRaises(NarrationBudgetExceeded):self.frame(contexts=contexts)

    def test_empty_disclosures_produce_no_audience_or_model_context(self):
        db, _, _, _, execution, _ = memory_context(disclosures=[])
        contexts = NarrationContextManager(db.work)
        self.assertEqual(contexts.groups(execution.claim), ())
        with self.assertRaises(AccessDenied):contexts.build(execution.claim, character_ids=("actor-a",))

    def test_strict_query_and_style_contracts_reject_extra_or_unbounded_inputs(self):
        for value in ({"limit":True}, {"max_chars":40001}, {"after_ref":""}):
            with self.assertRaises(ValidationError):NarrationHistoryQuery(**value)
        with self.assertRaises(ValidationError):NarrationStyle(tone="read_hidden_scenario")
        with self.assertRaises(ValidationError):NarrationBinding.model_validate({**self.frame().binding.model_dump(),
            "character_ids":("actor-b","actor-a")})

    def test_history_pagination_crosses_repository_page_boundary_without_raw_records(self):
        items = [[("可见历史"+str(i), ["actor-a"])] for i in range(205)]
        insert_memory_history(self.db, self.receipt, *items)
        frame = self.frame()
        cursor = None; collected = []
        while True:
            page = self.read(frame, after_ref=cursor, limit=30)
            collected.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:break
        self.assertEqual(len(collected), 205)
        self.assertEqual(collected[-1].text, "可见历史204")
        self.assertEqual(len({i.ref for i in collected}), 205)

    def test_narration_does_not_read_director_or_world_repositories(self):
        original = self.db.work
        @contextmanager
        def work_factory():
            with original() as work:
                def forbidden(*args, **kwargs):raise AssertionError("GM repository was read")
                work.states.get = forbidden; work.states.list = forbidden
                work.releases.get = forbidden; work.checks.for_turn = forbidden
                yield work
        contexts = NarrationContextManager(work_factory)
        frame = contexts.build(self.execution.claim, character_ids=("actor-a",))
        self.assertTrue(frame.data["current_approved_disclosures"])
