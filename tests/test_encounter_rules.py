"""Exercise trusted opening, roll persistence and reviewed encounter settlement."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from src_test.domain.game.capabilities import GameplayOpening
from src_test.domain.game.checks import CheckConflict, CheckRequest, UnsupportedRule
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.opening import OpeningConflict
from src_test.domain.game.room_state import ItemHolder
from src_test.domain.game.settlement import ConstraintViolation, ReviewRejected
from src_test.service.check_service import CheckService
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.settlement_service import SettlementService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.context_fixtures import finish_output
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.fakes_runtime import MemoryDatabase, MemoryWork
from tests.opening_fixtures import NewOpeningRoom
from tests.settlement_fixtures import TestReviewer, occurrence, proposal
from tests.test_director_actions import call, final


FIST = {"kind": "combat_exchange", "duel_id": "test_duel", "initiator": "investigator",
        "attack": "fist", "response": "dodge"}
CLAW = {"kind": "combat_exchange", "duel_id": "test_duel", "initiator": "npc",
        "attack": "claw", "response": "none"}
ROUND = {"kind": "advance_combat_round"}


def configure(room, *, cause_source="ex_arrival", hp=10, max_hp=10):
    """Synthetic mechanics on an isolated opening, never a new content approval."""
    character = room.spec.characters[0]
    vitals = character.sheet.vitals.model_copy(update={"hit_points": hp})
    sheet = character.sheet.model_copy(update={"vitals": vitals,
                                               "attributes": {"constitution": 60, "intelligence": 60},
                                               "skills": {"brawl": 60, "dodge": 40, "handgun": 60}})
    weapon = room.spec.items[0]
    item = weapon.value.model_copy(update={"holder": ItemHolder(kind="character", id=room.character)})
    setup = GameplayOpening.model_validate({
        "clock": {"start_minute": 0, "night_start": 1080, "night_end": 360},
        "encounter": {
            "investigators": [{"character_id": room.character, "max_hp": max_hp,
                               "brawl": "brawl", "dodge": "dodge",
                               "constitution": "constitution", "intelligence": "intelligence"}],
            "duels": [{"id": "test_duel", "character_id": room.character, "npc_id": "guardian",
                       "npc_hp": 12, "npc_dodge": 30, "npc_claw": 50, "fist_damage": "1d3", "claw_damage": "1d6",
                       "firearm": {"item_id": weapon.instance_id, "skill": "handgun", "damage": "1d10"},
                       "fist_knockout_at": 6, "npc_zero_hp": "dead", "investigator_first": True,
                       "cover_forfeits_attack": True, "fight_back_deals_damage": False,
                       "source_refs": ["ex_arrival"]}],
            "sanity_causes": [
                {"id": "form", "exposure_groups": ["form"], "loss": {"kind": "checked", "success": "0", "failure": "1d6"},
                 "bout": "scream", "source_refs": [cause_source]},
                {"id": "combined", "exposure_groups": ["form", "identity"], "loss": {"kind": "fixed", "expression": "1d4"},
                 "bout": "keeper_choice", "source_refs": ["ex_arrival"]},
                {"id": "truth", "exposure_groups": ["truth"], "loss": {"kind": "fixed", "expression": "1d4"},
                 "bout": "keeper_choice", "source_refs": ["ex_arrival"]},
            ],
        },
    })
    room.spec = room.spec.model_copy(update={
        "characters": (character.model_copy(update={"sheet": sheet}),),
        "items": (weapon.model_copy(update={"value": item}),),
        "gameplay": setup,
    })


def start(room, key, *, claim=False):
    with room.factory() as work:
        version = work.sessions.get(room.room).state_version
    turns = TurnService(room.factory)
    view = turns.submit(room.player, room.room, room.character, PlayerCommand(
        command_id=key, expected_state_version=version, message="test encounter action"))
    if claim:
        jobs = JobService(room.factory)
        return JobExecution(jobs, jobs.claim(room.room, job_id(room.room, view.turn_id, "director"),
                                            worker_id="encounter-test", ttl_seconds=900))
    return turns.start(room.room, view.turn_id, expected_revision=view.revision)


def calculate(room, turn, rng, key, plan):
    return CheckService(room.factory, random_below=rng).resolve(
        room.room, turn.turn_id, execution_id=turn.execution_id, expected_revision=turn.revision,
        request=CheckRequest(action_id=key, plan=plan))


def encounter_proposal(turn, checks, *steps):
    rules = [occurrence(f"{turn.turn_id}-rule-{i}", None, category="rule_result",
                        evidence=[{"kind": "check_result", "id": record.check_id}])
             for i, record in enumerate(checks)]
    return proposal(*rules, *steps, checks=[record.check_id for record in checks],
                    version=turn.command.expected_state_version)


def settle(room, turn, plan, reviewer=None, factory=None):
    return SettlementService(factory or room.factory, reviewer=reviewer or TestReviewer()).settle(
        room.player, room.room, turn.turn_id, execution_id=turn.execution_id,
        expected_revision=turn.revision, proposal=plan)


class EncounterTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.room = NewOpeningRoom(self.db.work)
        self.addCleanup(self.room.client.close)
        configure(self.room)

    def open(self):
        self.room.prepare()
        self.assertEqual(self.room.initialize().status_code, 200)
        self.assertEqual(self.room.initialize().status_code, 200)

    def state(self):
        with self.db.work() as work:
            return work.states.get(self.room.room, "gameplay", "encounter").payload

    def vitals(self):
        with self.db.work() as work:
            return work.states.get(self.room.room, "character", self.room.character).payload["current"]["sheet"]["vitals"]

    def test_fists_accumulate_across_rounds_and_retry_does_not_apply_twice(self):
        self.open()
        turn = start(self.room, "fists")
        rng = SequenceRandom(2, 1, 0, 7, 2, 2, 1, 0, 7, 2)
        first = calculate(self.room, turn, rng, "first", FIST)
        self.assertEqual(calculate(self.room, turn, rng, "first", FIST), first)
        with self.assertRaises(CheckConflict):
            calculate(self.room, turn, rng, "reroll", FIST)
        reviewer = TestReviewer(self.db)
        settle(self.room, turn, encounter_proposal(turn, [first]), reviewer)
        finish_output(self.db.work, self.room.room, turn.turn_id, self.room.player)
        turn = start(self.room, "follow-up-fists")
        next_round = calculate(self.room, turn, rng, "round", ROUND)
        second = calculate(self.room, turn, rng, "second", FIST)
        self.assertEqual(self.state()["duels"]["test_duel"]["npc_hp"], 9)
        self.assertEqual((second.outcome.encounter.duel.npc_hp, second.outcome.encounter.duel.npc_status),
                         (6, "unconscious"))
        plan = encounter_proposal(turn, [next_round, second])
        result = settle(self.room, turn, plan, reviewer)
        self.assertEqual(settle(self.room, turn, plan, reviewer), result)
        self.assertEqual(reviewer.calls, 2)
        self.assertEqual(self.state()["duels"]["test_duel"]["npc_hp"], 6)
        self.assertEqual(rng.calls, 10)

    def test_cover_penalty_changes_shot_and_consumes_next_npc_attack(self):
        self.open()
        turn = start(self.room, "gun")
        rng = SequenceRandom(0, 2, 2, 1, 7)
        shot = calculate(self.room, turn, rng, "shot", {**FIST, "attack": "firearm", "response": "cover"})
        self.assertEqual(shot.outcome.related_rolls["attack"].candidates, (12, 72))
        self.assertEqual(shot.outcome.encounter.damage_by, "none")
        forfeited = calculate(self.room, turn, rng, "forfeited", CLAW)
        self.assertTrue(forfeited.outcome.encounter.attack_forfeited)
        self.assertEqual(forfeited.outcome.encounter.duel.npc_hp, 12)
        self.assertEqual(rng.calls, 5)

    def test_mixed_damage_stays_active_at_half_and_zero_uses_bound_npc_rule(self):
        self.open()
        turn = start(self.room, "mixed")
        rng = SequenceRandom(2, 1, 2, 2, 1, 2, 2, 1, 9)
        gun = {**FIST, "attack": "firearm", "response": "none"}
        first = calculate(self.room, turn, rng, "gun", gun)
        calculate(self.room, turn, rng, "next", ROUND)
        fist = calculate(self.room, turn, rng, "fist", {**FIST, "response": "none"})
        self.assertEqual(first.outcome.related_rolls["damage"].value, 3)
        self.assertEqual((fist.outcome.encounter.duel.npc_hp, fist.outcome.encounter.duel.npc_status),
                         (6, "active"))
        calculate(self.room, turn, rng, "last", ROUND)
        lethal = calculate(self.room, turn, rng, "lethal", gun)
        self.assertEqual((lethal.outcome.encounter.duel.npc_hp, lethal.outcome.encounter.duel.npc_status),
                         (0, "dead"))

    def test_major_wound_and_dying_roll_at_end_of_following_round(self):
        self.open()
        turn = start(self.room, "wound")
        rng = SequenceRandom(0, 9, 2, 1, 5, 0, 2, 2, 1, 3, 0, 9)
        with self.assertRaises(CheckConflict):
            calculate(self.room, turn, rng, "too_early", CLAW)
        opening = calculate(self.room, turn, rng, "opening", {**FIST, "response": "none"})
        wound = calculate(self.room, turn, rng, "wound", CLAW)
        self.assertTrue(wound.outcome.related_rolls["constitution"].passed)
        self.assertEqual(wound.outcome.effect.after, 4)
        next_round = calculate(self.room, turn, rng, "next", ROUND)
        dying = calculate(self.room, turn, rng, "dying", CLAW)
        self.assertEqual(dying.outcome.encounter.investigator.injury, "dying")
        wait = calculate(self.room, turn, rng, "following", ROUND)
        self.assertEqual(wait.outcome.related_rolls, {})
        dead = calculate(self.room, turn, rng, "check", ROUND)
        self.assertEqual(dead.outcome.encounter.investigator.injury, "dead")
        self.assertEqual(self.vitals()["hit_points"], 10)
        settle(self.room, turn, encounter_proposal(turn, [opening, wound, next_round, dying, wait, dead]))
        self.assertEqual(self.vitals()["hit_points"], 0)
        self.assertEqual(self.state()["investigators"][self.room.character]["injury"], "dead")

    def test_wounded_opening_uses_maximum_hp_for_instant_death_threshold(self):
        configure(self.room, hp=6)
        self.open()
        turn = start(self.room, "wounded-opening")
        rng = SequenceRandom(0, 9, 2, 1, 5)
        calculate(self.room, turn, rng, "opening", {**FIST, "response": "none"})
        wound = calculate(self.room, turn, rng, "wound", CLAW)
        self.assertEqual(wound.outcome.effect.after, 0)
        self.assertEqual(wound.outcome.encounter.investigator.injury, "dying")

    def test_sanity_causes_use_pending_san_and_overlap_and_persist_separate_units(self):
        self.open()
        turn = start(self.room, "san")
        rng = SequenceRandom(0, 6, 5, 0, 2, 2, 3, 2)
        form = calculate(self.room, turn, rng, "form", {"kind": "cause_sanity", "cause_id": "form"})
        with self.assertRaises(CheckConflict):
            calculate(self.room, turn, rng, "overlap", {"kind": "cause_sanity", "cause_id": "combined"})
        truth = calculate(self.room, turn, rng, "truth", {"kind": "cause_sanity", "cause_id": "truth"})
        self.assertEqual((truth.outcome.effect.before, truth.outcome.effect.after), (44, 41))
        self.assertEqual(self.vitals()["sanity"], 50)
        settle(self.room, turn, encounter_proposal(turn, [form, truth]))
        investigator = self.state()["investigators"][self.room.character]
        self.assertEqual((investigator["insanity"]["until_elapsed"], investigator["insanity"]["bout_until_round"]),
                         (180, 5))
        self.assertEqual(investigator["exposures"], ["form", "truth"])
        self.assertEqual(self.vitals()["sanity"], 41)
        finish_output(self.db.work, self.room.room, turn.turn_id, self.room.player)
        later_execution = start(self.room, "later", claim=True)
        from src_test.service.harness.context_manager import ContextManager
        from src_test.service.harness.semantic_view import director_view, semantic_packet
        frame = ContextManager(self.db.work).build(later_execution.claim, include_investigator_conditions=True)
        facts = semantic_packet(frame, director_view(frame))["runtime_confirmed"]
        self.assertIn("仍处于暂时性疯狂", facts)
        self.assertIn("距离该状态结束还有 180 个游戏分钟", facts)
        self.assertIn("剩余 4 轮", facts)
        with self.db.work() as work:
            later = work.turns.get(self.room.room, later_execution.claim.turn_id)
        with self.assertRaises(CheckConflict):
            calculate(self.room, later, rng, "different_turn", {"kind": "cause_sanity", "cause_id": "form"})
        self.assertEqual(rng.calls, 8)

    def test_int_failure_and_undefined_or_raw_san(self):
        self.open()
        turn = start(self.room, "uncertain")
        rng = SequenceRandom(0, 0, 0, 9)
        for plan in ({"kind": "cause_sanity", "cause_id": "unresolved"},
                     {"kind": "sanity", "success_loss": "0", "failure_loss": "6"}):
            with self.assertRaises(UnsupportedRule):
                calculate(self.room, turn, rng, "unconfigured", plan)
        self.assertEqual(rng.calls, 0)
        failed = calculate(self.room, turn, rng, "form", {"kind": "cause_sanity", "cause_id": "form"})
        self.assertFalse(failed.outcome.related_rolls["intelligence"].passed)
        self.assertIsNone(failed.outcome.encounter.investigator.insanity)

    def test_review_and_commit_failure_leave_pending_roll_and_original_state(self):
        self.open()
        turn = start(self.room, "rollback")
        roll = calculate(self.room, turn, SequenceRandom(2, 1, 0, 7, 2), "fist", FIST)
        plan = encounter_proposal(turn, [roll])
        bare = proposal(checks=[roll.check_id], version=turn.command.expected_state_version)
        before = deepcopy(self.db.data)
        with self.assertRaises(ConstraintViolation):
            settle(self.room, turn, bare)
        with self.assertRaises(ReviewRejected):
            settle(self.room, turn, plan, TestReviewer(verdict="reject"))
        with patch.object(MemoryWork, "commit", side_effect=RuntimeError("fixture commit failure")):
            with self.assertRaises(RuntimeError):
                settle(self.room, turn, plan)
        self.assertEqual(self.db.data, before)

    def test_opening_rejects_unbound_san_source(self):
        configure(self.room, cause_source="unbound-source")
        with self.assertRaises(OpeningConflict):
            self.room.prepare()

    def test_director_tool_calculates_and_stages_bound_rule_result(self):
        self.open()
        execution = start(self.room, "harness", claim=True)

        class Stage:
            def for_messages(self, messages):
                check = json.loads(messages[-1]["content"])["result"]["calculation"]
                step = occurrence("fight", None, category="rule_result",
                                  evidence=[{"kind": "check_result", "id": check["check_id"]}])
                return call("propose_settlement", {"steps": [step]}, "stage")

        model = ScriptedDirectorModel([
            call("calculate_check", {"action_key": "fist", "plan": FIST}), Stage(),
            final(draft_data("phase_cemetery_visit", source_ids=("ex_arrival",))),
        ], database=self.db)
        actions = DirectorActions(self.db.work, checks=CheckService(self.db.work, random_below=SequenceRandom(2, 1, 0, 7, 2)))
        result = DirectorRunner(self.db.work, model, actions=actions).run(execution)
        self.assertEqual(result.status, "draft_ready")
        DirectorSettlement(self.db.work, reviewer=TestReviewer(self.db)).submit(execution)
        self.assertEqual(self.state()["duels"]["test_duel"]["npc_hp"], 9)
