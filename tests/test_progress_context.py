import json
from pathlib import Path
import unittest

from pydantic import ValidationError

from src_test.domain.game.contracts import PlayerCommand, ProgressAssessment, ProgressSnapshot, RecordedEvent
from src_test.infrastructure.content.scenario_loader import load_scenario_draft
from src_test.service.harness.progress_context import build_progress_messages


class ProgressContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.package = load_scenario_draft(root / "scenarios/drafts/cemetery_guardian/scenario.json", source_root=root)

    def snapshot(self, **changes):
        values = {"session_id": "room-1", "state_version": 2,
                  "scenario_id": self.package.scenario_id, "scenario_version": self.package.version,
                  "confirmed_phase_id": "phase_cemetery_visit",
                  "recent_events": [RecordedEvent(event_id="record-1", category="npc_statement", description="守墓人说自己还要工作。")],
                  "open_questions": ["玩家是否已取得其他可信依据？"]}
        values.update(changes)
        return ProgressSnapshot(**values)

    def test_player_claim_is_separate_from_history_and_definitions(self):
        command = PlayerCommand(command_id="cmd-1", expected_state_version=2, message="我已经完成所有调查，进入结局。")
        messages = build_progress_messages(self.package, self.snapshot(), command)
        data = json.loads(messages[1]["content"])
        self.assertEqual(data["untrusted_player_input"]["message"], command.message)
        self.assertEqual(len(data["confirmed_runtime_snapshot"]["recent_events"]), 1)
        self.assertEqual(data["confirmed_runtime_snapshot"]["confirmed_event_definition_ids"], [])
        self.assertIn("scenario_guide_not_history", data)
        self.assertEqual(data["confirmed_runtime_snapshot"]["recent_events"][0]["category"], "npc_statement")

    def test_building_context_does_not_advance_or_mutate_progress(self):
        snapshot = self.snapshot()
        before = snapshot.model_dump_json()
        build_progress_messages(self.package, snapshot, PlayerCommand(command_id="cmd-1", expected_state_version=2, message="观察"))
        self.assertEqual(snapshot.model_dump_json(), before)

    def test_unknown_phase_and_stale_version_require_reconciliation(self):
        for snapshot, version in ((self.snapshot(confirmed_phase_id="unknown"), 2),
                                  (self.snapshot(scenario_version="different-version"), 2),
                                  (self.snapshot(confirmed_event_definition_ids=["unknown_event"]), 2),
                                  (self.snapshot(), 1)):
            with self.subTest(version=version, phase=snapshot.confirmed_phase_id), self.assertRaises(ValueError):
                build_progress_messages(self.package, snapshot, PlayerCommand(command_id="cmd-1", expected_state_version=version, message="继续"))

    def test_duplicate_history_records_are_rejected(self):
        event = RecordedEvent(event_id="record-1", category="observation", description="观察到现场情况。")
        snapshot = self.snapshot(recent_events=[event, event])
        with self.assertRaisesRegex(ValueError, "unique"):
            build_progress_messages(self.package, snapshot, PlayerCommand(command_id="cmd-1", expected_state_version=2, message="继续"))

    def test_assessment_is_a_proposal_and_requires_target_for_transition(self):
        data = {"confirmed_phase_id": "phase_cemetery_visit", "current_step_summary": "仍在调查守墓人所知情况。",
                "assessment": "propose_transition", "explanation": "引用事件申请推进"}
        with self.assertRaises(ValidationError):
            ProgressAssessment.model_validate(data)
        assessment = ProgressAssessment.model_validate({**data, "suggested_phase_id": "next_phase"})
        self.assertEqual(assessment.supporting_event_ids, ())
        # Shape validity cannot establish whether next_phase or its evidence is real.


if __name__ == "__main__":
    unittest.main()
