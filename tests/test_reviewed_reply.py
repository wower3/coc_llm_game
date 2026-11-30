"""No-event replies preserve world truth, old receipt hashes and review fences."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import unittest

from pydantic import ValidationError

from evals.vertical_slice.runner import load_registry, prepare_room, run_trajectory
from src_test.domain.game.director import DirectorRun
from src_test.domain.game.settlement import ApprovedDisclosure, ConstraintViolation, SettlementProposal
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.model_messages import redact_messages, validated_reply
from src_test.service.harness.director_runner import work_id
from src_test.service.runtime_history import read_states
from src_test.service.settlement_service import SettlementService
from tests.fakes_runtime import MemoryDatabase
from tests.reply_fixtures import reply_models
from tests.test_game_entry import settings


class ReviewedReplyTests(unittest.TestCase):
    def test_ordinary_settlement_tool_does_not_offer_or_accept_reply_basis(self):
        from src_test.domain.game.director_actions import ProposeSettlementQuery
        schema=json.dumps(ProposeSettlementQuery.model_json_schema())
        self.assertNotIn("context_basis",schema)
        with self.assertRaises(ValidationError):
            ProposeSettlementQuery.model_validate({"disclosures":[{"text":"候选","character_ids":["actor-a"],
                "source_event_ids":["one"],"context_basis":"current_turn"}]})
    def test_no_world_event_reply_runs_all_four_roles_and_keeps_private_reasoning_local(self):
        db=MemoryDatabase();evidence=[];captured=[];before=[]
        def builder(f,case):
            with db.work() as work:before.extend(read_states(work,f.room,namespaces=("world","character","npc","inventory","progress","knowledge")))
            models=reply_models(f,case,database=db,private_reasoning=True);captured.extend(models);return models
        result=run_trajectory(db.work,settings(),load_registry()["trajectories"][1],builder,
                              save=lambda name,value:evidence.append(value))
        self.assertEqual(result["steps"][0]["status"],"completed")
        snapshot=evidence[0]["snapshot"]
        self.assertEqual([e["payload"].get("record_type") for e in snapshot["events"]],["progress_revision","settlement_receipt"])
        self.assertEqual(snapshot["session"]["state_version"],2)
        self.assertEqual([r.model_dump(mode="json") for r in before],
            [r for r in snapshot["states"] if r["namespace"]!="director"])
        self.assertEqual(len(snapshot["messages"]),1)
        receipt=next(e["payload"] for e in snapshot["events"] if e["payload"].get("record_type")=="settlement_receipt")
        self.assertEqual(snapshot["messages"][0]["payload"]["text"],receipt["proposal"]["disclosures"][0]["text"])
        self.assertIn("PRIVATE_DIRECTOR_THINKING",json.dumps(captured[0].requests[1]))
        for model in captured[1:]:
            self.assertNotIn("PRIVATE_DIRECTOR_THINKING",json.dumps(model.requests))
        self.assertNotIn("PRIVATE_DIRECTOR_THINKING",json.dumps(snapshot))
        redacted=redact_messages(captured[0].requests[1])
        self.assertNotIn("PRIVATE_DIRECTOR_THINKING",json.dumps(redacted))

    def test_reply_is_not_automatically_approved_or_published(self):
        db=MemoryDatabase()
        result=run_trajectory(db.work,settings(),load_registry()["trajectories"][1],
            lambda f,t:reply_models(f,t,database=db,review="reject"))
        self.assertNotEqual(result["steps"][0]["status"],"completed")
        self.assertEqual(result["steps"][0]["settlement_count"],0)
        self.assertEqual(result["steps"][0]["prepared_messages"],0)

    def test_legacy_disclosure_and_saved_c009_receipt_hashes_keep_their_shape(self):
        raw={"text":"旧版披露","character_ids":["actor-a"],"source_event_ids":["event-a"]}
        parsed=ApprovedDisclosure.model_validate(raw)
        self.assertEqual(parsed.model_dump(mode="json"),raw)
        self.assertEqual(digest(raw),digest(parsed.model_dump(mode="json")))
        fixture=Path('.local/agent_evaluations/c009_20261104_run1/free_survey_at_opening_free_survey_evidence.json')
        if fixture.exists():
            from src_test.domain.game.settlement import SettlementReceipt
            values=json.loads(fixture.read_text(encoding="utf-8"))["snapshot"]["events"]
            old=next(e["payload"] for e in values if e["payload"].get("record_type")=="settlement_receipt")
            self.assertEqual(SettlementReceipt.model_validate(old).model_dump(mode="json"),old)

    def test_reply_basis_cannot_mix_occurrences_or_invent_empty_basis(self):
        for value in ({"source_event_ids":[]}, {"source_event_ids":["event-a"],"context_basis":"current_turn"}):
            with self.assertRaises(ValidationError):
                ApprovedDisclosure(text="候选",character_ids=("actor-a",),**value)

    def test_context_reply_rejects_world_operations_calculations_and_other_audiences(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        context=SimpleNamespace(history=(),progress=SimpleNamespace(state_version=1),session_id="room",
            turn=SimpleNamespace(turn_id="turn",character_id="actor-a"),states=(),checks=())
        ledger=SimpleNamespace(used_event_ids=set(),occurrences={},evidence=lambda *x:None,
            occurrence=lambda *x:None)
        cases=[{"check_ids":["check-one"]},
               {"steps":[{"kind":"update_world","elapsed_minutes":1,"evidence":[{"kind":"game_event","id":"one"}]}]},
               {"audience":["actor-b"]}]
        for case in cases:
            values=dict(case)
            data={"proposal_id":"one","expected_state_version":1,"disclosures":[{"text":"候选",
                "character_ids":values.pop("audience",["actor-a"]),"context_basis":"current_turn"}],**values}
            with patch('src_test.service.settlement_service.rebuild_history',return_value=(ledger,None)):
                with self.assertRaises(ConstraintViolation) as caught:
                    SettlementService._validate(None,context,SettlementProposal.model_validate(data))
            self.assertEqual(caught.exception.code,"context_reply_requires_no_effects_and_current_actor")

    def test_conclusion_hash_must_bind_current_saved_proposal_and_pending_ids_stay_untrusted(self):
        from tests.director_fixtures import draft_data
        proposal=SettlementProposal(proposal_id="test",expected_state_version=0)
        from types import SimpleNamespace
        record=SimpleNamespace(staged_proposal=proposal)
        data={"assessment":draft_data()["assessment"],"action":draft_data()["proposal"]["action"],
              "staged_proposal_hash":"0"*64}
        self.assertEqual(DirectorActions.conclusion(record,data)[1],("conclusion.staged_proposal_hash_mismatch",))
        data["staged_proposal_hash"]=proposal.content_hash
        draft,paths=DirectorActions.conclusion(record,data)
        self.assertFalse(paths)
        self.assertEqual(draft.proposal.facts,())
        self.assertEqual(DirectorActions.conclusion(SimpleNamespace(staged_proposal=None),data)[1],
                         ("conclusion.needs_prepared_reply_or_settlement",))
        from src_test.service.harness.director_exposure import Exposure
        exposure=Exposure();exposure.add("phase_ids","phase_a");exposure.add("source_excerpt_ids","quote")
        draft=draft.model_copy(update={"assessment":draft.assessment.model_copy(update={"supporting_event_ids":("pending-id",)})})
        frame=SimpleNamespace(data={"runtime_confirmed":{"progress":{"confirmed_phase_id":"phase_a"}}})
        self.assertIn("assessment.supporting_event_ids_not_provided",exposure.validate(draft,frame))
