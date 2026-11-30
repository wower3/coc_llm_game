"""Run source-based ending proposals in isolated rooms with explicit review doubles."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from src_test.domain.game.checks import CheckConflict
from src_test.domain.game.opening import OpeningConflict, OpeningSpec
from src_test.domain.game.settlement import ConstraintViolation, ReviewRejected
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario, HumanConfirmation
from src_test.infrastructure.content.confirmed_scenario import load_confirmed_scenario
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.reward_service import reward_key
from tests.check_fixtures import SequenceRandom
from tests.context_fixtures import finish_output
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.fakes_runtime import MemoryDatabase, MemoryWork
from tests.opening_fixtures import NewOpeningRoom
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, revision
from tests.test_director_actions import call, final
from tests.test_encounter_rules import FIST, ROUND, calculate, encounter_proposal, settle, start


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "scenarios/drafts/kimball_missing_books/0.1.0-draft.1"
RULES = json.loads((ROOT / "scenarios/rule_proposals/kimball_missing_books/e005d.json").read_text(encoding="utf-8"))


def test_only_bundle():
    base = load_confirmed_scenario(BASE / "review_manifest.json",
        ROOT / "scenarios/confirmations/kimball_missing_books/0.1.0-draft.1.json", source_root=ROOT)
    data = base.definition.model_dump(mode="json")
    data["scenario_id"] = "test_kimball_ending"
    data["version"] = "fixture-1"
    data["events"].extend(RULES["proposed_events"])
    data["constraints"].extend(RULES["proposed_order"])
    definition = ScenarioPackage.model_validate(data)
    stamp = HumanConfirmation(confirmation_id="test-fixture-only", scenario_id=definition.scenario_id,
        version=definition.version, package_content_sha256=digest(definition.model_dump(mode="json")),
        package_file_sha256=sha256(definition.model_dump_json().encode()).hexdigest(),
        source_files=base.confirmation.source_files, scope="slice", reviewer_reference="test-fixture-only",
        confirmed_on="2026-11-07", evidence={"kind": "authenticated_review", "text": "程序测试夹具",
            "context": "隔离命名空间内的测试替身，不是用户对规则的确认", "review_request_reference": "test-fixture-only"},
        human_confirmed=True)
    return ConfirmedScenario(definition=definition, confirmation=stamp, sources=base.sources)


def opening_spec(room):
    return OpeningSpec.model_validate({
        "title": "仅供 E-005d 程序测试", "scenario_id": room.bundle.definition.scenario_id,
        "scenario_version": room.bundle.definition.version, "bundle_hash": room.bundle.bundle_hash,
        "phase_id": "phase_open_inquiry", "rationale": "从受托调查开始", "source_refs": ["ex_main_start"],
        "world": {"location_ids": ["location_house", "location_cemetery"]},
        "characters": [{"character_id": room.character, "controller_user_id": room.player.user_id,
            "source_id": "fixture-character", "location_id": "location_house", "sheet": {
                "name": "调查员", "attributes": {"constitution": 60, "intelligence": 60},
                "skills": {"brawl": 60, "dodge": 40, "mythos": 0},
                "vitals": {"hit_points": 10, "magic_points": 10, "sanity": 98, "luck": 60}}}],
        "npcs": [
            {"instance_id": "thomas", "value": {"name": "托马斯", "definition_id": "npc_thomas",
             "location_id": "location_house"}, "source_refs": ["ex_main_start"]},
            {"instance_id": "douglas", "value": {"name": "道格拉斯", "definition_id": "npc_douglas",
             "location_id": "location_cemetery"}, "source_refs": ["ex_combat_melee"]},
        ],
        "gameplay": {
            "clock": {"start_minute": 1320, "night_start": 1080, "night_end": 360},
            "accounts": [{"id": "commission_escrow", "holder": {"kind": "npc", "id": "thomas"}, "cents": 1000},
                         {"id": "wallet", "holder": {"kind": "character", "id": room.character}, "cents": 0}],
            "opportunities": [{"id": "watch", "cadence": "night", "fields": [{"kind": "luck", "key": "luck"}],
                               "source_refs": ["ex_watch_luck"]}],
            "encounter": {"investigators": [{"character_id": room.character, "max_hp": 10, "brawl": "brawl",
                            "dodge": "dodge", "constitution": "constitution", "intelligence": "intelligence"}],
                          "duels": [{"id": "test_duel", "character_id": room.character, "npc_id": "douglas",
                            "npc_hp": 12, "npc_dodge": 30, "npc_claw": 50, "fist_damage": "1d3", "claw_damage": "1d6",
                            "fist_knockout_at": 6, "npc_zero_hp": "dead", "investigator_first": True,
                            "cover_forfeits_attack": True, "fight_back_deals_damage": False,
                            "source_refs": ["ex_combat_melee", "ex_combat_hp"]}],
                          "sanity_causes": [
                              {"id": "truth", "exposure_groups": ["truth"], "bout": "keeper_choice",
                               "source_refs": ["ex_talk_cost"], "loss": {"kind": "fixed", "expression": "1d4"}},
                              {"id": "body_form", "exposure_groups": ["form"], "bout": "scream",
                               "source_refs": ["ex_body_san"], "loss": {"kind": "checked", "success": "0", "failure": "1d6"}},
                          ]},
            "rewards": {"investigators": [{"character_id": room.character, "mythos_skill": "mythos", "wallet": "wallet"}],
                        "policies": RULES["policies"], "unavailable_conditions": RULES["unavailable_conditions"]},
        },
    })


def new_room(factory):
    return NewOpeningRoom(factory, bundle=test_only_bundle(), spec_factory=opening_spec)


def recorded(key, definition, source, *, category="world_change"):
    return occurrence(key, definition, category=category, evidence=[{"kind": "source_excerpt", "id": source}])


def commit(room, turn, plan):
    result = settle(room, turn, plan)
    finish_output(room.factory, room.room, turn.turn_id, room.player)
    return result


def journey(room, order, *, damage=False, completed=True, no_return=True, missing=False):
    # Scripted director decisions over actual scenario IDs. The server never chooses this sequence.
    source = {"event_neighbors_account": "ex_main_free", "event_library_report": "ex_main_free"}
    for index, definition in enumerate(order):
        turn = start(room, f"inquiry-{index}")
        steps = [recorded(f"inquiry-{index}", definition, source[definition])]
        if damage and index == 0:
            steps.extend(recorded(f"property-{n}", "event_property_damaged", "ex_house_push") for n in range(2))
        commit(room, turn, proposal(*steps, version=turn.command.expected_state_version))
    if completed:
        turn = start(room, "contact")
        steps = [
            revision("focus", "phase_focused_inquiry", "inquiry-0"),
            recorded("tracks", "event_tombstone_tracks", "ex_tombstone"),
            {"kind": "move_character", "character_id": room.character, "from_location_id": "location_house",
             "to_location_id": "location_cemetery", "evidence": [{"kind": "game_event", "id": "tracks"}]},
            revision("contact", "phase_contact", "tracks"),
            recorded("contact-event", "event_actual_contact", "ex_meet_adaptation"),
            recorded("dialogue", "event_dialogue", "ex_talk_truth"),
            recorded("truth", "event_truth_learned", "ex_talk_cost"),
        ]
        if no_return:
            steps.append(recorded("reassurance", "event_no_return_learned", "ex_reward_talk"))
        if missing:
            steps.append(recorded("follow", "event_follow_underground", "ex_talk_departure"))
        commit(room, turn, proposal(*steps, version=turn.command.expected_state_version))
        turn = start(room, "truth-cost")
        loss = calculate(room, turn, SequenceRandom(0), "truth-cost", {"kind": "cause_sanity", "cause_id": "truth"})
        mythos = claim(room, turn, SequenceRandom(), "truth-mythos", "truth_mythos") if not missing else None
        commit(room, turn, encounter_proposal(turn, [loss, mythos] if mythos else [loss]))
    turn = start(room, "close")
    steps = [revision("aftermath", "phase_aftermath", "truth" if completed else "inquiry-0"),
             recorded("case-closed", "event_case_closed", "ex_main_end")]
    if completed and not missing:
        steps.append(recorded("task", "event_task_completed", "ex_reward_fee"))
    commit(room, turn, proposal(*steps, version=turn.command.expected_state_version))


def claim(room, turn, rng, key, policy):
    return calculate(room, turn, rng, key, {"kind": "claim_reward", "policy_id": policy})


def financial_state(room):
    with room.factory() as work:
        state = work.states.get(room.room, "gameplay", "current").payload
        return {a["id"]: a["cents"] for a in state["accounts"]}


ORDERS = ("event_neighbors_account", "event_library_report")


class EndingRewardTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()

    def open(self):
        room = new_room(self.db.work)
        self.addCleanup(room.client.close)
        room.prepare()
        self.assertEqual(room.initialize().status_code, 200)
        return room

    def test_two_investigation_orders_and_fee_deducted_only_once(self):
        for order, damage, expected in ((ORDERS, False, 1000), (ORDERS[::-1], True, 500)):
            with self.subTest(damage=damage):
                room = self.open()
                journey(room, order, damage=damage)
                turn = start(room, "reward")
                rng = SequenceRandom(5)
                sanity = claim(room, turn, rng, "san", "reassurance_san")
                fee = claim(room, turn, rng, "fee", "commission_fee")
                self.assertEqual((sanity.outcome.value, sanity.outcome.reward.sanity.after), (6, 96))
                self.assertEqual(fee.outcome.reward.payment.cents, expected)
                self.assertEqual(claim(room, turn, rng, "san", "reassurance_san"), sanity)
                with self.assertRaises(CheckConflict):
                    claim(room, turn, rng, "new-key", "reassurance_san")
                ending = recorded("ending-settled", "event_ending_settlement", "ex_reward_fee")
                plan = encounter_proposal(turn, [sanity, fee], ending)
                receipt = commit(room, turn, plan)
                self.assertEqual(settle(room, turn, plan), receipt)
                self.assertEqual(financial_state(room), {"commission_escrow": 1000 - expected, "wallet": expected})
                with room.factory() as work:
                    character = work.states.get(room.room, "character", room.character).payload
                    self.assertEqual(character["current"]["sheet"]["skills"]["mythos"], 3)
                    self.assertEqual(character["baseline"]["sheet"]["skills"]["mythos"], 0)
                later = start(room, "late-repeat")
                with self.assertRaises(CheckConflict):
                    claim(room, later, rng, "fee-again", "commission_fee")
                self.assertEqual(rng.calls, 1)

    def test_unresolved_ending_and_unspecified_answer_do_not_create_eligibility(self):
        for completed in (False, True):
            room = self.open()
            journey(room, ORDERS[:1], completed=completed, no_return=False)
            turn = start(room, "ineligible")
            rng = SequenceRandom()
            policies = ["reassurance_san", "insanity_mythos"]
            if not completed:
                policies.append("commission_fee")
            for policy in policies:
                with self.assertRaises(CheckConflict):
                    claim(room, turn, rng, policy, policy)
            self.assertEqual(rng.calls, 0)

    def test_missing_fact_blocks_reward_even_after_confirmed_dialogue(self):
        room = self.open()
        journey(room, ORDERS[:1], missing=True)
        turn = start(room, "after-missing")
        with self.assertRaises(CheckConflict):
            claim(room, turn, SequenceRandom(), "claim-san", "reassurance_san")

    def test_committed_combat_san_and_insanity_qualify_for_distinct_reward(self):
        room = self.open()
        turn = start(room, "investigation")
        commit(room, turn, proposal(recorded("neighbors", ORDERS[0], "ex_main_free"),
                                    version=turn.command.expected_state_version))
        turn = start(room, "fight")
        setup = [revision("focus", "phase_focused_inquiry", "neighbors"),
                 recorded("tracks", "event_tombstone_tracks", "ex_tombstone"),
                 {"kind": "move_character", "character_id": room.character, "from_location_id": "location_house",
                  "to_location_id": "location_cemetery", "evidence": [{"kind": "game_event", "id": "tracks"}]},
                 revision("contact", "phase_contact", "tracks"),
                 recorded("contact-event", "event_actual_contact", "ex_meet_adaptation")]
        commit(room, turn, proposal(*setup, version=turn.command.expected_state_version))
        turn = start(room, "exchange")
        rng = SequenceRandom(2, 1, 2, 2, 1, 2)
        punch = {**FIST, "response": "none"}
        first = calculate(room, turn, rng, "first", punch)
        next_round = calculate(room, turn, rng, "round", ROUND)
        second = calculate(room, turn, rng, "second", punch)
        self.assertEqual(second.outcome.encounter.duel.npc_status, "unconscious")
        commit(room, turn, encounter_proposal(turn, [first, next_round, second],
            recorded("incapacitated", "event_douglas_incapacitated", "ex_combat_hp"),
            recorded("body", "event_body_examined", "ex_body_san")))
        turn = start(room, "body-san")
        fear = calculate(room, turn, SequenceRandom(0, 0, 0, 2, 2, 3), "fear",
                         {"kind": "cause_sanity", "cause_id": "body_form"})
        commit(room, turn, encounter_proposal(turn, [fear], revision("aftermath", "phase_aftermath", "body"),
            recorded("case-closed", "event_case_closed", "ex_main_end")))
        turn = start(room, "after-insanity")
        reward = claim(room, turn, SequenceRandom(), "insanity", "insanity_mythos")
        self.assertEqual((reward.outcome.reward.mythos.after, reward.outcome.reward.sanity.after), (5, 92))
        commit(room, turn, encounter_proposal(turn, [reward]))

    def test_reward_requires_rule_result_and_rejection_or_failure_does_not_pay(self):
        room = self.open()
        journey(room, ORDERS[:1])
        turn = start(room, "reject")
        fee = claim(room, turn, SequenceRandom(), "fee", "commission_fee")
        bare = proposal(checks=[fee.check_id], version=turn.command.expected_state_version)
        plan = encounter_proposal(turn, [fee])
        before = deepcopy(self.db.data)
        with self.assertRaises(ConstraintViolation):
            settle(room, turn, bare)
        with self.assertRaises(ReviewRejected):
            settle(room, turn, plan, TestReviewer(verdict="reject"))
        later_damage = recorded("new-damage", "event_property_damaged", "ex_house_push")
        with self.assertRaises(ConstraintViolation) as error:
            settle(room, turn, encounter_proposal(turn, [fee], later_damage))
        self.assertEqual(error.exception.code, "reward_inputs_changed_in_proposal")
        with patch.object(MemoryWork, "commit", side_effect=RuntimeError("fixture commit failure")):
            with self.assertRaises(RuntimeError):
                settle(room, turn, plan)
        self.assertEqual(self.db.data, before)
        with room.factory() as work:
            self.assertIsNone(work.states.get(room.room, "gameplay", reward_key(room.character, "commission_fee")))

    def test_reserved_payer_cannot_bypass_reward_check(self):
        room = self.open()
        journey(room, ORDERS[:1], completed=False)
        turn = start(room, "transfer")
        transfer = {"kind": "transfer_cash", "from_account": "commission_escrow", "to_account": "wallet",
                    "expected_from_cents": 1000, "expected_to_cents": 0, "cents": 1000,
                    "evidence": [{"kind": "game_event", "id": "case-closed"}]}
        with self.assertRaises(ConstraintViolation) as error:
            settle(room, turn, proposal(transfer, version=turn.command.expected_state_version))
        self.assertEqual(error.exception.code, "reward_account_requires_claim")

    def test_opening_rejects_reward_references_missing_in_bound_package(self):
        room = new_room(self.db.work)
        self.addCleanup(room.client.close)
        data = room.spec.model_dump(mode="json")
        data["gameplay"]["rewards"]["policies"][0]["required_events"] = ["missing_definition"]
        room.spec = OpeningSpec.model_validate(data)
        with self.assertRaises(OpeningConflict):
            room.prepare()

    def test_director_claims_through_normal_tool_and_review(self):
        room = self.open()
        journey(room, ORDERS[:1])
        execution = start(room, "reward-tool", claim=True)

        class Stage:
            def for_messages(self, messages):
                record = json.loads(messages[-1]["content"])["result"]["calculation"]
                step = occurrence("paid", None, category="rule_result",
                                  evidence=[{"kind": "check_result", "id": record["check_id"]}])
                return call("propose_settlement", {"steps": [step]}, "stage")

        model = ScriptedDirectorModel([
            call("calculate_check", {"action_key": "fee", "plan": {"kind": "claim_reward",
                                      "policy_id": "commission_fee"}}),
            Stage(),
            final(draft_data("phase_aftermath", source_ids=())),
        ], database=self.db)
        result = DirectorRunner(self.db.work, model, actions=DirectorActions(self.db.work)).run(execution)
        self.assertEqual(result.status, "draft_ready")
        self.assertEqual(financial_state(room)["wallet"], 0)
        DirectorSettlement(self.db.work, reviewer=TestReviewer(self.db)).submit(execution)
        self.assertEqual(financial_state(room)["wallet"], 1000)

    def test_director_v10_claims_reward_after_loading_rule_resources(self):
        room = self.open()
        journey(room, ORDERS[:1])
        execution = start(room, "reward-atomic-tool", claim=True)

        class Stage:
            def for_messages(self, messages):
                check_id = json.loads(messages[-1]["content"])["result"]["check_id"]
                return call("propose_turn", {"action": "领取本次委托奖励", "reply": "你领取了委托报酬。",
                    "events": [{"kind": "rule_result", "text": "委托报酬经规则核对。", "evidence": [check_id]}]}, "stage")

        model = ScriptedDirectorModel([
            call("load_skill", {"name": "rule-resources"}, "skill"),
            call("claim_reward", {"goal": "领取已完成委托的报酬", "policy": "commission_fee"}, "claim"),
            Stage(),
        ], database=self.db)
        result = DirectorRunner(self.db.work, model, actions=DirectorActions(self.db.work), semantic_view=True,
                                semantic_version=10, enable_progress_skill=True).run(execution)
        self.assertEqual(result.status, "draft_ready")
        self.assertEqual(financial_state(room)["wallet"], 0)
        DirectorSettlement(self.db.work, reviewer=TestReviewer(self.db)).submit(execution)
        self.assertEqual(financial_state(room)["wallet"], 1000)
