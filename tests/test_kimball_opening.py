"""Integration checks using the confirmed rules and actual scenario ID and version."""

from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory
import json
import unittest

from src_test.domain.game.checks import CheckConflict, CheckRequest
from src_test.domain.game.opening import OpeningCharacter
from src_test.domain.game.room_state import CharacterSheet, Vitals
from src_test.infrastructure.content.kimball_opening import (
    KimballOpeningInputs, RULE_VERSION, build_kimball_opening, load_kimball_rules,
)
from src_test.service.check_service import CheckService
from src_test.service.harness.context_manager import ContextManager
from tests.check_fixtures import SequenceRandom
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom
from tests.settlement_fixtures import proposal, revision
from tests.test_encounter_rules import FIST, ROUND, calculate, encounter_proposal, start
from tests.test_ending_rewards import ORDERS, claim, commit, financial_state, recorded


ROOT = Path(__file__).resolve().parents[1]


def kimball_room(factory, *, start_minute=1430):
    bundle, _ = load_kimball_rules(ROOT)

    def opening(room):
        inputs = KimballOpeningInputs(
            character=OpeningCharacter(character_id=room.character, controller_user_id=room.player.user_id,
                source_id="integration-fixture-sheet", sheet=CharacterSheet(
                    name="联动测试调查员", attributes={"constitution": 60, "intelligence": 60},
                    skills={"brawl": 60, "dodge": 40, "mythos": 0},
                    vitals=Vitals(hit_points=10, magic_points=10, sanity=50, luck=60))),
            start_minute=start_minute, max_hp=10, wallet_cents=0)
        return build_kimball_opening(ROOT, inputs)

    return NewOpeningRoom(factory, bundle=bundle, spec_factory=opening)


def saved_state(room, namespace, key):
    with room.factory() as work:
        return work.states.get(room.room, namespace, key).payload


def facts(room, command, *steps):
    turn = start(room, command)
    return commit(room, turn, proposal(*steps, version=turn.command.expected_state_version))


def move_to_cemetery(room, event_id):
    evidence = [{"kind": "game_event", "id": event_id}]
    return (
        {"kind": "move_character", "character_id": room.character, "from_location_id": "location_house",
         "to_location_id": "location_cemetery", "evidence": evidence},
        {"kind": "update_npc", "npc_id": "npc_douglas", "location_id": "location_cemetery",
         "conditions": [], "evidence": evidence},
    )


def sanity(room, turn, key, *values):
    return calculate(room, turn, SequenceRandom(*values), key, {"kind": "cause_sanity", "cause_id": key})


def watch(room, turn, action, random):
    request = CheckRequest(action_id=action, opportunity_id="night_watch",
        plan={"kind": "percentile", "field": {"kind": "luck", "key": "luck"}})
    return CheckService(room.factory, random_below=random).resolve(room.room, turn.turn_id,
        execution_id=turn.execution_id, expected_revision=turn.revision, request=request)


def kimball_conversation(room):
    facts(room, "neighbors", recorded("neighbors", ORDERS[0], "ex_main_free"))
    facts(room, "library", recorded("library", ORDERS[1], "ex_library_push"))
    turn = start(room, "watch")
    roll = watch(room, turn, "watch-luck", SequenceRandom(0, 2))
    assert roll.outcome.passed
    observed = recorded("observed", "event_night_theft_observed", "ex_watch_luck")
    observed["value"]["evidence"].append({"kind": "check_result", "id": roll.check_id})
    commit(room, turn, encounter_proposal(turn, [roll],
        revision("focus", "phase_focused_inquiry", "library"),
        recorded("watch", "event_night_watch", "ex_watch_luck"), observed,
        {"kind": "advance_time", "expected_elapsed": 0, "minutes": 20,
         "evidence": [{"kind": "game_event", "id": "watch"}]}))
    turn = start(room, "meet")
    rng = SequenceRandom()
    try:
        watch(room, turn, "watch-new-key", rng)
    except CheckConflict:
        assert rng.calls == 0
    else:
        raise AssertionError("same night supplied another Luck roll")
    recognition = sanity(room, turn, "peaceful_recognition", 0, 2)
    commit(room, turn, encounter_proposal(turn, [recognition],
        *move_to_cemetery(room, "observed"),
        revision("contact", "phase_contact", "observed"),
        recorded("meeting", "event_actual_contact", "ex_watch_choices"),
        recorded("recognize", "event_identity_recognized", "ex_talk_recognition"),
        recorded("conversation", "event_dialogue", "ex_talk_truth"),
        recorded("truth", "event_truth_learned", "ex_talk_cost"),
        recorded("no-return", "event_no_return_learned", "ex_reward_talk")))
    turn = start(room, "truth-cost")
    cost = sanity(room, turn, "truth", 0)
    mythos = claim(room, turn, SequenceRandom(), "mythos", "truth_mythos")
    commit(room, turn, encounter_proposal(turn, [cost, mythos]))
    facts(room, "finish", revision("aftermath", "phase_aftermath", "truth"),
        recorded("case-closed", "event_case_closed", "ex_main_end"),
        recorded("commission", "event_task_completed", "ex_reward_fee"))


def reward_turn(room):
    turn = start(room, "collect")
    fee = claim(room, turn, SequenceRandom(), "fee", "commission_fee")
    recovered = claim(room, turn, SequenceRandom(5), "san", "reassurance_san")
    return turn, encounter_proposal(turn, [fee, recovered],
        recorded("ending", "event_ending_settlement", "ex_reward_fee"))


class KimballOpeningTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()

    def open(self, *, minute=1430):
        room = kimball_room(self.db.work, start_minute=minute)
        self.addCleanup(room.client.close)
        room.prepare()
        self.assertEqual(room.initialize().status_code, 200)
        return room

    def test_tampering_with_reviewed_rule_bytes_invalidates_the_binding(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("scenarios", "scenes"):
                copytree(ROOT / name, root / name)
            review = next((ROOT / "docs/施工样例").glob("*0.1.0-rules-draft.1*.md"))
            target = root / review.relative_to(ROOT)
            target.parent.mkdir(parents=True)
            copy2(review, target)
            load_kimball_rules(root)
            proposal_file = root / "scenarios/rule_proposals/kimball_missing_books/e005d.json"
            proposal_file.write_bytes(proposal_file.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "rule review"):
                load_kimball_rules(root)

    def test_actual_release_opening_and_confirmed_director_context(self):
        room = self.open()
        self.assertEqual(room.bundle.definition.version, RULE_VERSION)
        self.assertEqual(len(room.bundle.sources), 13)
        self.assertEqual(room.bundle.confirmation.evidence.text, "开始吧")
        self.assertIsNone(saved_state(room, "npc", "npc_douglas")["location_id"])
        self.assertEqual(room.spec.items, ())
        self.assertIsNone(room.spec.gameplay.encounter.duels[0].firearm)
        execution = start(room, "context", claim=True)
        frame = ContextManager(self.db.work).build(execution.claim)
        notes = json.dumps(frame.data["scenario_guide_not_history"]["keeper_notes"], ensure_ascii=False)
        self.assertIn(RULE_VERSION, notes)
        self.assertIn("18:00", notes)
        self.assertIn("INT失败后", notes)
        self.assertEqual(frame.binding.bundle_hash, room.bundle.bundle_hash)
        self.assertEqual(frame.data["runtime_confirmed"]["gameplay_capabilities"]["opportunity_ids"], ["night_watch"])

    def test_actual_release_reaches_paid_ending_and_keeps_another_room_pristine(self):
        room, untouched = self.open(), self.open()
        kimball_conversation(room)
        turn, plan = reward_turn(room)
        commit(room, turn, plan)
        self.assertEqual(financial_state(room), {"wallet": 1000, "commission_escrow": 0})
        character = saved_state(room, "character", room.character)["current"]["sheet"]
        self.assertEqual((character["skills"]["mythos"], character["vitals"]["sanity"]), (3, 55))
        self.assertEqual(financial_state(untouched), {"wallet": 0, "commission_escrow": 1000})
        self.assertEqual(saved_state(untouched, "progress", "current")["confirmed_phase_id"], "phase_open_inquiry")

    def test_actual_release_fight_crowd_int_failure_and_unresolved_ending(self):
        room = self.open(minute=900)
        facts(room, "library", recorded("library", ORDERS[1], "ex_library_push"))
        facts(room, "neighbors", recorded("neighbors", ORDERS[0], "ex_main_free"))
        facts(room, "tunnel-return", revision("focus", "phase_focused_inquiry", "library"),
              recorded("tunnels", "event_tunnels_explored", "ex_tunnels"), *move_to_cemetery(room, "tunnels"),
              revision("contact", "phase_contact", "tunnels"),
              recorded("meeting", "event_actual_contact", "ex_meet_adaptation"))
        turn = start(room, "exchange")
        rng = SequenceRandom(2, 1, 0, 9, 2, 2, 1, 0, 9, 2)
        fist = {**FIST, "duel_id": "douglas_duel"}
        one = calculate(room, turn, rng, "one", fist)
        second_round = calculate(room, turn, rng, "round", ROUND)
        two = calculate(room, turn, rng, "two", fist)
        self.assertEqual(two.outcome.encounter.duel.npc_status, "unconscious")
        commit(room, turn, encounter_proposal(turn, [one, second_round, two],
            recorded("attack", "event_combat_exchange", "ex_combat_melee"),
            recorded("incapacitated", "event_douglas_incapacitated", "ex_combat_hp"),
            recorded("body", "event_body_examined", "ex_body_san")))
        self.assertEqual(saved_state(room, "world", "current")["elapsed_minutes"], 0)
        facts(room, "stay-until-night",
              recorded("waiting", None, "ex_crowd"),
              {"kind": "advance_time", "expected_elapsed": 0, "minutes": 180,
               "evidence": [{"kind": "game_event", "id": "waiting"}]})
        turn = start(room, "crowd")
        fear = sanity(room, turn, "ghoul_crowd", 0, 8, 0, 7)
        self.assertFalse(fear.outcome.related_rolls["intelligence"].passed)
        self.assertIsNone(fear.outcome.encounter.investigator.insanity)
        commit(room, turn, encounter_proposal(turn, [fear],
            recorded("crowd", "event_ghoul_crowd", "ex_crowd"),
            recorded("respond", "event_crowd_consequence", "ex_crowd_failure")))
        facts(room, "close-unresolved", revision("aftermath", "phase_aftermath", "respond"),
              recorded("case-closed", "event_case_closed", "ex_main_end"))
        turn = start(room, "try-fee")
        with self.assertRaises(CheckConflict):
            claim(room, turn, SequenceRandom(), "fee", "commission_fee")
        sheet = saved_state(room, "character", room.character)["current"]["sheet"]
        self.assertEqual(sheet["vitals"]["sanity"], 44)
