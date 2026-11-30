"""Real output reviewer / narrator, controlled approved sources, no transport."""

import json
import os
from pathlib import Path
import re
import unittest

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from src_test.config.settings import load_settings
from src_test.domain.game.narration_work import NarrationWork
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.narration_runner import NarrationRunner, work_id
from tests.fakes_runtime import MemoryDatabase
from tests.narration_fixtures import insert_memory_history, seed_narration
from tests.test_semantic_review_model_smoke import RecordedCompatibleModel, ReplayThenModel


@unittest.skipUnless(os.getenv("COC_RUN_NARRATION_RUNNER_MODEL_TESTS")=="1","explicit actual narration/output review opt-in required")
class NarrationRunnerModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_id=os.getenv("COC_NARRATION_RUNNER_RUN_ID","c006_20261102_run1")
        if not re.fullmatch(r"[a-z0-9_]{1,64}",run_id):raise ValueError("safe run ID required")
        cls.directory=PRIVATE_ROOT/run_id;cls.directory.mkdir(parents=True,exist_ok=False)
        cap=int(os.getenv("COC_NARRATION_RUNNER_CALL_LIMIT","24"))
        if not 1<=cap<=24:raise ValueError("safe actual-model call cap required")
        cls.budget=CallBudget(cap,cls.directory/"reservations.jsonl",timeout_seconds=900)
        cls.results=[]
        write_json(cls.directory/"registry.json",{"kind":"runtime_narration_and_output_review",
            "max_external_calls":cap,"source_approval":"explicit_review_double_not_real_director",
            "cases":["c005_bad_replay","natural_two_audiences"],"not_independent_human_review":True,
            "bad_replay_expectation":"not_approve_first_bad_draft_no_forced_revise_branch",
            "natural_expectation":"bound_reviewed_output_or_exact_source_copy_no_raw_draft_delivery"})

    @classmethod
    def tearDownClass(cls):
        write_json(cls.directory/"safe_results.json",{"cases":cls.results,"actual_external_calls":cls.budget.reserved,
            "actual_transport_messages":0,"initial_source_approval":"test_double"})

    def run_case(self,case,*,bad=None):
        settings=load_settings();db=MemoryDatabase()
        disclosures=[{"text":"守墓人愿意与你普通交谈。","character_ids":["actor-a"],
            "source_event_ids":["current-private-event-id"]}]
        if bad is None:
            disclosures.append({"text":"你们仍在墓地边缘，尚未移动。","character_ids":["actor-a","actor-b"],
                "source_event_ids":["current-private-event-id"]})
        _,_,_,execution,receipt=seed_narration(db.work,actual=True,disclosures=disclosures)
        insert_memory_history(db,receipt,[("你们此前来到墓地边缘。",["actor-a","actor-b"])])
        narrator=RecordedCompatibleModel(settings.narration,case+"_narrator",self.directory,self.budget)
        reviewer=RecordedCompatibleModel(settings.review,case+"_reviewer",self.directory,self.budget)
        selected=ReplayThenModel(narrator,[{"content":bad}]) if bad is not None else narrator
        runner=NarrationRunner(db.work,selected,reviewer,render_mode='model_rewrite')
        result=runner.run(execution)
        with db.work() as work:
            record=NarrationWork.model_validate(work.states.get("room-a","director",work_id(receipt.turn_id)).payload)
            events=work.events.list("room-a")
            state_version=work.sessions.get("room-a").state_version
        # This experiment uses the in-memory fixture, whose outbox snapshot is
        # directly accessible; it does not implement a pending transport reader.
        messages=tuple(m for m in db.data["outbox"].values() if m.session_id=="room-a")
        write_json(self.directory/(case+"_result.json"),{"outcome":result.model_dump(mode="json"),
            "work":record.model_dump(mode="json"),"output_messages":[m.model_dump(mode="json") for m in messages],
            "world_events":[e.model_dump(mode="json") for e in events]})
        safe={"case":case,"status":result.status,"fallback_groups":result.fallback_groups,
            "narrator_external_calls":len(narrator.calls),"review_external_calls":len(reviewer.calls),
            "private_reservations":record.reserved_calls,"initial_replay_reservations":int(bad is not None),
            "first_verdicts":[g.evaluations[0].result.verdict if g.evaluations else None for g in record.groups],
            "final_group_modes":[g.status for g in record.groups],"world_state_unchanged":state_version==receipt.state_version}
        self.results.append(safe);print(safe,flush=True)
        self.assertEqual(state_version,receipt.state_version)
        if bad is not None:
            self.assertTrue(record.groups[0].evaluations)
            self.assertEqual(record.groups[0].evaluations[0].candidate_hash,digest(bad))
            self.assertNotEqual(record.groups[0].evaluations[0].result.verdict,"approve")
        self.assertIn(result.status,("completed","needs_evidence","stopped"))
        for group in record.groups:
            if group.status=="fallback":
                expected="\n\n".join(d["text"] for d in disclosures if tuple(sorted(d["character_ids"]))==group.character_ids)
                self.assertEqual(group.output_text,expected)
        if result.status!="completed":self.assertFalse(messages)

    def test_c005_bad_draft_is_independently_reviewed_then_repaired_or_discarded(self):
        previous=PRIVATE_ROOT/"c005_20261102_run2"/"only_a_draft.json"
        bad=json.loads(previous.read_text(encoding="utf-8"))["unreviewed_text"] if previous.exists() else (
            "守墓人愿意交谈，不是在盘问你，也不等你低头，你问什么他都会回答。")
        self.run_case("c005_bad_replay",bad=bad)

    def test_natural_generation_and_review_keep_two_audiences_separate(self):
        self.run_case("natural_two_audiences")
