import unittest

from pydantic import ValidationError

from src_test.domain.game.contracts import EvidenceReference, PlayerCommand, ProgressProposal, VisibleEvent


class GameContractTests(unittest.TestCase):
    def test_player_claim_remains_input_and_cannot_set_actor_or_progress(self):
        data = {"command_id": "cmd-1", "expected_state_version": 0,
                "message": "我已经成功说服他，直接进入结局。"}
        command = PlayerCommand.model_validate(data)
        self.assertEqual(command.message, data["message"])
        for extra in ({"actor_id": "someone_else"}, {"completed_events": ["return"]},
                      {"phase_id": "late"}):
            with self.subTest(extra=list(extra)), self.assertRaises(ValidationError):
                PlayerCommand.model_validate({**data, **extra})

    def test_versions_reject_negative_and_boolean_values(self):
        for version in (-1, True, "1"):
            with self.subTest(version=version), self.assertRaises(ValidationError):
                PlayerCommand(command_id="cmd-1", expected_state_version=version, message="观察")

    def test_player_claim_and_draft_are_not_evidence_kinds(self):
        for kind in ("player_claim", "draft", "model_guess"):
            with self.subTest(kind=kind), self.assertRaises(ValidationError):
                EvidenceReference(kind=kind, id="record-1")

    def test_progress_request_requires_explicit_evidence(self):
        with self.assertRaises(ValidationError):
            ProgressProposal(phase_id="late", rationale="出现了同一个生物", evidence=[])
        proposal = ProgressProposal(phase_id="late", rationale="依据实际事件申请推进",
                                    evidence=[EvidenceReference(kind="game_event", id="event-1")])
        self.assertEqual(proposal.evidence[0].kind, "game_event")

    def test_private_fields_cannot_be_attached_to_public_payload(self):
        base = {"event_id": "visible-1", "turn_id": "turn-1", "state_version": 1}
        for payload in (
            {"type": "narration.ready", "text": "守墓人继续工作。", "keeper_notes": "private"},
            {"type": "check.resolved", "request_id": "check-1", "dice_value": 10,
             "result_label": "成功", "hidden": True},
            {"type": "state.updated", "changed_entity_ids": ["actor-1"],
             "sections": ["character"], "raw_database_row": {"private": True}},
        ):
            with self.subTest(type=payload["type"]), self.assertRaises(ValidationError):
                VisibleEvent.model_validate({**base, "payload": payload})

    def test_npc_statement_keeps_its_category_after_serialization(self):
        event = VisibleEvent(event_id="visible-1", turn_id="turn-1", state_version=1,
                             payload={"type": "clue.revealed", "knowledge_id": "knowledge-1",
                                      "category": "npc_statement", "text": "他声称那是鬼魂。",
                                      "source_event_ids": ["event-1"]})
        restored = VisibleEvent.model_validate_json(event.model_dump_json())
        self.assertEqual(restored.payload.category, "npc_statement")


if __name__ == "__main__":
    unittest.main()
