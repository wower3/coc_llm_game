"""Actual repositories rebuild private recipes without modifying run truth."""

import os
import unittest
from uuid import uuid4

from src_test.domain.game.summary import SummaryConflict
from src_test.service.harness.summary_context import SummaryContextManager
from src_test.service.runtime_history import read_history, read_states
from src_test.service.settlement_service import SettlementService
from tests import test_mysql_director as storage_fixture
from tests.context_fixtures import begin_director, finish_output
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLSummaryMemoryTests(unittest.TestCase):
    setUpClass = classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace = classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work = classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_recipe_rebuild_audience_and_idempotency_leave_formal_memory_unchanged(self):
        prefix = uuid4().hex[:12] + "-"
        room = prefix + "room-a"
        with self.work() as work:
            _, player, _ = seed_settlement_rooms(work, prefix=prefix, actual=True)
            work.commit()
        claim = begin_director(self.work, player, room, ttl=900)
        with self.work() as work:
            turn = work.turns.get(room, claim.turn_id)
        grants = [{"kind":"grant_knowledge", "value":{"knowledge_id":key, "source_event_id":"summary-event",
            "disclosed_text":text, "character_ids":audience}} for key, text, audience in (
                ("a-private", "甲获准的说法", ["actor-a"]),
                ("b-private", "乙获准的说法", ["actor-b"]),
                ("shared", "双方已知的说法", ["actor-a", "actor-b"]))]
        plan = proposal(occurrence("summary-event", "event_open_conversation", category="npc_statement",
            evidence=[{"kind":"source_excerpt", "id":"ex_arrival"}]), *grants,
            version=turn.command.expected_state_version)
        SettlementService(self.work, reviewer=TestReviewer()).settle(player, room, turn.turn_id,
            execution_id=turn.execution_id, expected_revision=turn.revision, proposal=plan)
        finish_output(self.work, room, turn.turn_id, player)
        claim = begin_director(self.work, player, room, ttl=900)
        contexts = SummaryContextManager(self.work)
        frame = contexts.build(claim)
        def snapshot(work):
            return (work.sessions.get(room), read_states(work, room), read_history(work, room),
                work.states.get(room, "progress", "current"), work.outbox.pending(room))
        with self.work() as work:
            before = snapshot(work)
        sources = contexts.invoke(claim, frame.binding, "memory_sources", {}).data["items"]
        request = {"items":[{"note":"GM-only derived note; never send to players.",
            "sources":[s["reference"] for s in sources]}]}
        saved = contexts.invoke(claim, frame.binding, "memory_save", request)
        sid = saved.data["summary_id"]
        with self.work() as work:
            first_row = work.states.get(room, "director", sid)
        recreated = SummaryContextManager(self.work)
        rebuilt = recreated.invoke(claim, frame.binding, "memory_read", {"summary_id":sid})
        self.assertEqual(rebuilt.data, saved.data)
        self.assertEqual(recreated.invoke(claim, frame.binding, "memory_save", request), saved)
        again = recreated.build(claim)
        self.assertEqual(again.data["derived_memory_not_facts"]["summaries"], [saved.data])
        self.assertEqual(again.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_cemetery_visit")
        with self.work() as work:
            _, _, reader, history, ledger, _ = contexts._load(work, claim)
            row = work.states.get(room, "director", sid)
            self.assertEqual(row, first_row)
            a = contexts.memory.audience_in(work, reader, history, ledger, row, ("actor-a",))
            shared = contexts.memory.audience_in(work, reader, history, ledger, row, ("actor-a", "actor-b"))
            self.assertEqual(a["texts"], ["甲获准的说法", "双方已知的说法"])
            self.assertEqual(shared["texts"], ["双方已知的说法"])
            self.assertNotIn("GM-only", str(a))
            self.assertEqual(snapshot(work), before)
        other = begin_director(self.work, player, prefix+"room-b", ttl=900)
        other_frame = recreated.build(other)
        with self.assertRaises(SummaryConflict):
            recreated.invoke(other, other_frame.binding, "memory_read", {"summary_id":sid})
        print({"summary_memory":"actual_repositories_with_explicit_review_double",
            "recipe_reconstructed":True, "repeat_save_no_write":True,
            "whole_group_audience_checked":True, "formal_state_or_event_changes":0}, flush=True)
