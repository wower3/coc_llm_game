"""Reviewed numeric changes use real room storage and scripted director/reviewer responses."""
import json
import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from src_test.domain.game.settlement import ConstraintViolation
from src_test.service import value_service as values
from src_test.service.gameplay_service import StatePreview
from src_test.service.harness.atomic_tools import ValueRequest
from src_test.service.runtime_history import read_states
from tests import test_atomic_director_tools as atomic, test_ending_flag as opening
from tests.test_director_actions import call


def change(target="当前调查员", field="生命值", amount=-2, operation="add"):
    return dict(target=target, field=field, operation=operation, value=amount, reason="跌倒擦伤")


class Submit:
    def __init__(self, test, count, include=True):
        self.test = test
        self.count = count
        self.include = include

    def for_messages(self, messages):
        self.test.assertEqual(self.test.initial, self.test.sheet())
        self.results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"][-self.count :]
        operations = [r["result"]["ref"] for r in self.results if r.get("result", {}).get("ref")]
        return call(
            "propose_turn",
            {
                "settlement": {"scene_after": "甲地", "facts": "跌倒擦伤。"},
                "evidence": ["quote"],
                "operations": operations if self.include else [],
                "reply": "你跌倒擦伤了手臂。",
            },
            "submit-" + operations[0] if operations else "submit",
        )


class ReviewedValue(unittest.TestCase):
    setUp = opening.DeclaredEnding.setUp
    version = opening.DeclaredEnding.version
    harness = opening.DeclaredEnding.harness

    def sheet(self, section="current"):
        return self.db.data["states"][self.f.room, "character", self.f.character].payload[section]["sheet"]

    def run_changes(self, *changes, include=True, legacy=False):
        self.initial = json.loads(json.dumps(self.sheet()))
        finish = Submit(self, len(changes), include)
        name = "prepare_state_value" if legacy else "modify_value"
        runtime, director, reviewer = self.harness(
            [
                call("skill", {"name": "scene-state"}, "s"),
                *[
                    call("run_action", {"action": name, "arguments": args}, f"v{i}")
                    for i, args in enumerate(changes)
                ],
                finish,
            ]
        )
        result = runtime.reviewed_director.run(opening.execution(self.f, "跑过去", self.version()))
        self.assertEqual(result.status, "completed", getattr(finish, "results", None))
        self.assertIn("modify_value", json.dumps(director.requests[0], ensure_ascii=False))
        self.assertIn("modify_value", json.dumps(director.requests[1], ensure_ascii=False))
        self.review = json.dumps(reviewer.requests[-1], ensure_ascii=False)
        self.assertIn("核对数值变更", self.review)
        with self.db.work() as work:
            receipts = [
                row
                for row in work.events.recent(self.f.room, limit=50)
                if row.payload.get("record_type") == "settlement_receipt"
            ]
        self.assertEqual(len(receipts), 1)
        self.steps = [s for s in receipts[0].payload["proposal"]["steps"] if s["kind"] == "modify_value"]
        return finish.results

    def test_changes_reviewed_in_order_and_original_card_untouched(self):
        results = self.run_changes(
            change(),
            change(field="HP", amount=7, operation="set"),
            change(field="力量", amount=1),
            change(field="skill_001", amount=4),
        )
        self.assertTrue(all(r["result"]["status"] == "prepared_not_applied" for r in results))
        self.assertEqual(
            [(s["before"], s["after"]) for s in self.steps], [(10, 8), (8, 7), (55, 56), (40, 44)]
        )
        self.assertEqual(self.sheet("baseline"), self.initial)
        self.assertEqual(self.sheet()["vitals"]["hit_points"], 7)
        self.assertEqual(self.sheet()["attributes"]["strength"], 56)
        self.assertEqual(self.sheet()["skills"]["skill_001"], 44)
        self.assertIn("10 → 8", self.review)
        self.assertIn("跌倒擦伤", self.review)

    def test_missing_character_and_unrecorded_stat_complete_without_ref_or_mutation(self):
        before = {k for k in self.db.data["states"] if k[1] != "director"}
        results = self.run_changes(change(target="未登记的路人"), change(field="未记录的技能", operation="set"))
        for r in results:
            self.assertEqual(r["status"], "ok")
            self.assertEqual(r["result"]["status"], "skipped")
            self.assertNotIn("ref", r["result"])
        self.assertFalse(self.steps)
        self.assertEqual(self.initial, self.sheet())
        self.assertEqual(before, {k for k in self.db.data["states"] if k[1] != "director"})

    def test_old_numeric_call_cannot_create_missing_world_field(self):
        (result,) = self.run_changes(dict(key="alarm", value=2, evidence=["e1"]), legacy=True)
        self.assertEqual(result["result"]["status"], "skipped")
        self.assertFalse(self.steps)
        self.assertNotIn(
            "alarm", self.db.data["states"][self.f.room, "world", "current"].payload["variables"]
        )

    def test_legacy_numeric_set_and_text_flag_use_their_respective_paths(self):
        with self.db.work() as work:
            work.states.put(self.f.room, "npc", "witness", {"name": "目击者", "variables": {"hp": 7}})
            work.commit()
        self.run_changes(
            dict(npc="witness", key="hp", value=5, evidence=["e1"]),
            dict(npc="witness", key="met", value=True, evidence=["e1"]),
            dict(npc="witness", key="mood", value="惊讶", evidence=["e1"]),
            legacy=True,
        )
        self.assertEqual(len(self.steps), 1)
        self.assertEqual(self.steps[0]["operation"], "set")
        npc = self.db.data["states"][self.f.room, "npc", "witness"].payload
        self.assertEqual(npc["variables"], {"hp": 5, "met": True, "mood": "惊讶"})

    def test_existing_npc_without_stats_stays_narrative_only(self):
        with self.db.work() as work:
            row = work.states.put(self.f.room, "npc", "witness", {"name": "目击者", "variables": {}})
            work.commit()
        (result,) = self.run_changes(change("目击者"))
        self.assertEqual(result["result"]["status"], "skipped")
        self.assertFalse(self.steps)
        self.assertEqual(self.db.data["states"][self.f.room, "npc", "witness"], row)

    def test_recorded_npc_uses_existing_nested_field(self):
        with self.db.work() as work:
            work.states.put(
                self.f.room, "npc", "witness", {"name": "目击者", "variables": {"vitals": {"hp": 7}}}
            )
            work.commit()
        self.run_changes(change("目击者"))
        self.assertEqual(
            self.db.data["states"][self.f.room, "npc", "witness"].payload["variables"], {"vitals": {"hp": 5}}
        )
        self.assertEqual(self.initial, self.sheet())
        self.assertIn("7 → 5", self.review)

    def test_rejected_draft_does_not_stack_with_revision(self):
        self.initial = json.loads(json.dumps(self.sheet()))
        first, second = Submit(self, 1), Submit(self, 1)
        runtime, director, reviewer = self.harness(
            [
                call("skill", {"name": "scene-state"}, "s"),
                call("run_action", {"action": "modify_value", "arguments": change()}, "v1"),
                first,
                call("skill", {"name": "scene-state"}, "s2"),
                call("run_action", {"action": "modify_value", "arguments": change(amount=-1)}, "v2"),
                second,
            ]
        )
        reviewer.replies.insert(
            0, {"content": json.dumps({"verdict": "revise", "feedback": "请将数值修订为实际损失的一点。"})}
        )
        result = runtime.reviewed_director.run(opening.execution(self.f, "跑过去", self.version()))
        self.assertEqual(result.status, "completed")
        self.assertEqual(reviewer.calls, 2)
        self.assertIn("ref", second.results[0].get("result", {}), str(second.results)[:360])
        self.assertIn("10 → 8", json.dumps(reviewer.requests[0], ensure_ascii=False))
        self.assertIn("10 → 9", json.dumps(reviewer.requests[1], ensure_ascii=False))
        self.assertEqual(self.sheet()["vitals"]["hit_points"], 9)

    def test_unsubmitted_change_has_no_effect(self):
        self.run_changes(change(), include=False)
        self.assertEqual(self.initial, self.sheet())
        self.assertFalse(self.steps)

    def test_skip_does_not_discard_valid_change(self):
        self.run_changes(change("路人"), change(field="幸运", amount=-100))
        self.assertEqual(self.sheet()["vitals"]["luck"], 0)
        self.assertEqual(len(self.steps), 1)


class ValueFields(unittest.TestCase):
    def setUp(self):
        room = atomic.AtomicDirectorToolsTests()
        room.start()
        with room.db.work() as work:
            self.rows = read_states(work, "room-a")
        self.editor = StatePreview(self.rows)

    def prepare(self, target, field, amount, operation="add", checks=()):
        dest = values.target(self.rows, "actor-a", target)
        args = ValueRequest(**change(target, field, amount, operation))
        return values.plan(self.editor, *dest, args, [{"kind": "game_event", "id": "e1"}], checks)

    def test_missing_npc_number_and_non_numbers_are_not_created(self):
        data = self.editor.rows["npc", "npc-1"][1]["variables"]
        data.update(visible=True, text="2")
        for key in ("HP", "斗殴", "visible", "text", "version"):
            self.assertIsNone(values.locate(self.editor, "npc", "npc-1", key))
        self.assertEqual(data, dict(visible=True, text="2"))

    def test_npc_flat_hp_respects_nested_maximum(self):
        data = self.editor.rows["npc", "npc-1"][1]["variables"]
        data.update(hp=7, vitals={"max_hp":10})
        self.assertEqual(self.prepare("测试人物", "生命值", 9).after, 10)

    def test_npc_item_and_world_lookup_including_caps_and_signed_counters(self):
        self.editor.rows["npc", "npc-1"][1]["variables"].update(hp=3, max_hp=9, skills={"brawl": 50})
        self.editor.rows["world", "current"][1]["variables"].update(temperature=1.5)
        self.editor.rows["inventory", "item-1"][1]["variables"] = {"durability": 5}
        for subject, key, amount in [
            ("测试人物", "生命值", 10),
            ("npc-1", "斗殴", -5),
            ("测试物品", "数量", -2),
            ("item-1", "耐久度", -2),
            ("世界", "temperature", -2.5),
        ]:
            values.apply(self.editor, self.prepare(subject, key, amount))
        self.assertEqual(self.editor.npc("npc-1").value.variables, dict(hp=9, max_hp=9, skills={"brawl": 45}))
        self.assertEqual(self.editor.world().value.variables["temperature"], -1)
        self.assertEqual(self.editor.item("item-1").value.quantity, 0)
        self.assertEqual(self.editor.item("item-1").value.variables["durability"], 3)

    def test_refuse_ambiguous_or_unauthorized_target(self):
        for target in ("测试调查员", "actor-b"):
            with self.assertRaises(ConstraintViolation):
                values.target(self.rows, "actor-a", target)
        with self.assertRaises(ConstraintViolation):
            values.authorize(self.editor, "actor-a", "character", "actor-b")

    def test_replay_and_forged_result_denied(self):
        step = self.prepare("当前调查员", "HP", -2)
        with self.assertRaises(ConstraintViolation):
            values.apply(self.editor, step.model_copy(update={"after": 1}))
        values.apply(self.editor, step)
        with self.assertRaises(ConstraintViolation):
            values.apply(self.editor, step)
        self.assertEqual(self.editor.character("actor-a").value.current.sheet.vitals.hit_points, 8)

    def test_rule_resource_not_deducted_twice(self):
        check = SimpleNamespace(
            outcome=SimpleNamespace(effect=SimpleNamespace(resource="sanity"), encounter=None, reward=None)
        )
        with self.assertRaises(ConstraintViolation):
            self.prepare("当前调查员", "理智", -2, checks=(check,))

    def test_encounter_hp_uses_existing_duel_and_investigator_max(self):
        from tests import test_encounter_rules as encounter

        case = encounter.EncounterTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.open()
        with case.db.work() as work:
            self.rows = read_states(work, case.room.room)
        self.editor = StatePreview(self.rows)
        npc = self.prepare("guardian", "生命值", -13)
        values.apply(self.editor, npc)
        duel = self.editor.encounter().value.duels["test_duel"]
        self.assertEqual((duel.npc_hp, duel.npc_status), (0, "dead"))
        self.assertNotIn("hp", self.editor.npc("guardian").value.variables)
        with self.assertRaises(ConstraintViolation):
            values.apply(self.editor, self.prepare("guardian", "hp", 2))
        slot = values.locate(self.editor, "character", case.room.character, "生命值")
        self.assertEqual(values.calculate(slot, "add", 10), 10)

    def test_invalid_amounts(self):
        for v in (True, "3", float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                ValueRequest(**change(amount=v))
        with self.assertRaises(ConstraintViolation):
            self.prepare("当前调查员", "HP", 1.5)
