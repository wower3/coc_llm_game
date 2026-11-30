"""Mechanical invariants, not story fixtures or an agent-routing specification."""
import unittest

from pydantic import ValidationError

from src_test.domain.dice.adjudication import (
    CoverInput, MeleeInput, PercentileRoll, SanityFollowupInput,
    resolve_cover, resolve_melee, resolve_sanity_followup,
)


def melee(attack, defend, response="dodge", attack_target=60, defense_target=60):
    return resolve_melee(MeleeInput(attacker=PercentileRoll(value=attack,target=attack_target),
        defender=PercentileRoll(value=defend,target=defense_target), response=response))


class RuleAdjudicationTests(unittest.TestCase):
    def test_tied_success_dodge_and_fight_back_have_opposite_winners(self):
        for value in (1, 10, 25, 50):
            with self.subTest(value=value):
                self.assertEqual(melee(value,value,"dodge").damage_by,"none")
                self.assertEqual(melee(value,value,"fight_back").damage_by,"attacker")

    def test_different_success_grades_not_raw_die_values_choose_melee_winner(self):
        # 40/80 is Hard; 20/30 is Regular. Lower raw roll is not better here.
        self.assertEqual(melee(40,20,attack_target=80,defense_target=30).damage_by,"attacker")
        self.assertEqual(melee(20,40,"fight_back",attack_target=30,defense_target=80).damage_by,"defender")

    def test_both_failed_or_fumbled_rolls_never_inflict_damage(self):
        for response in ("dodge","fight_back"):
            for attack,defend in ((80,90),(80,100),(100,80),(100,100),(96,97)):
                with self.subTest(response=response,attack=attack,defend=defend):
                    self.assertEqual(melee(attack,defend,response,30,30).damage_by,"none")

    def test_fighting_back_can_damage_but_dodging_never_damages(self):
        self.assertEqual(melee(90,20,"fight_back").damage_by,"defender")
        self.assertEqual(melee(90,20,"dodge").damage_by,"none")

    def test_critical_beats_extreme_and_reports_fumble_without_inventing_consequence(self):
        self.assertEqual(melee(1,5).damage_by,"attacker")
        result=melee(100,10,"fight_back")
        self.assertEqual(result.damage_by,"defender")
        self.assertEqual(result.fumble_sides,("attacker",))
        self.assertNotIn("plot_event",result.model_dump())

    def test_zero_target_cannot_create_a_critical_success(self):
        result=melee(1,80,attack_target=0,defense_target=30)
        self.assertEqual(result.attacker_level,"failure")
        self.assertEqual(result.damage_by,"none")

    def test_cover_success_adds_penalty_failure_still_forfeits_attack(self):
        successful=resolve_cover(CoverInput(dodge=PercentileRoll(value=20,target=30)))
        failed=resolve_cover(CoverInput(dodge=PercentileRoll(value=80,target=30)))
        self.assertEqual(successful.shot_penalty_dice,1)
        self.assertEqual(failed.shot_penalty_dice,0)
        self.assertTrue(successful.forfeits_next_attack)
        self.assertTrue(failed.forfeits_next_attack)

    def test_no_cover_attempt_has_neither_effect(self):
        result=resolve_cover(CoverInput())
        self.assertEqual(result.shot_penalty_dice,0)
        self.assertFalse(result.forfeits_next_attack)

    def test_sanity_threshold_and_intelligence_direction(self):
        low=resolve_sanity_followup(SanityFollowupInput(before=50,loss=4))
        pending=resolve_sanity_followup(SanityFollowupInput(before=50,loss=5))
        triggered=resolve_sanity_followup(SanityFollowupInput(before=50,loss=5,
            intelligence=PercentileRoll(value=40,target=60)))
        avoided=resolve_sanity_followup(SanityFollowupInput(before=50,loss=5,
            intelligence=PercentileRoll(value=80,target=60)))
        self.assertFalse(low.intelligence_required)
        self.assertEqual(pending.temporary_insanity,"intelligence_pending")
        self.assertEqual(triggered.temporary_insanity,"triggered")
        self.assertEqual(avoided.temporary_insanity,"avoided")

    def test_clipped_sanity_loss_and_zero_need_further_review(self):
        result=resolve_sanity_followup(SanityFollowupInput(before=3,loss=6))
        self.assertEqual((result.after,result.actual_loss),(0,3))
        self.assertTrue(result.sanity_zero_review)
        self.assertFalse(result.intelligence_required)
        with self.assertRaises(ValueError):
            resolve_sanity_followup(SanityFollowupInput(before=3,loss=6,
                intelligence=PercentileRoll(value=20,target=60)))

    def test_distinct_small_losses_are_not_implicitly_merged_into_intelligence_check(self):
        first=resolve_sanity_followup(SanityFollowupInput(before=50,loss=3))
        second=resolve_sanity_followup(SanityFollowupInput(before=first.after,loss=3))
        self.assertFalse(first.intelligence_required)
        self.assertFalse(second.intelligence_required)
        self.assertEqual(second.after,44)

    def test_invalid_values_bool_and_claimed_levels_are_rejected(self):
        for data in ({"value":0,"target":50},{"value":101,"target":50},
                     {"value":True,"target":50},{"value":1,"target":101},
                     {"value":20,"target":60,"level":"critical"}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                PercentileRoll.model_validate(data)
        for data in ({"before":-1,"loss":1},{"before":100,"loss":1},
                     {"before":50,"loss":-1},{"before":50,"loss":True}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                SanityFollowupInput.model_validate(data)

    def test_forged_internal_model_copies_are_revalidated(self):
        valid=MeleeInput(attacker=PercentileRoll(value=20,target=60),
            defender=PercentileRoll(value=20,target=60),response="dodge")
        bad=valid.model_copy(update={"attacker":PercentileRoll.model_construct(value=0,target=60)})
        with self.assertRaises(ValidationError):resolve_melee(bad)
        bad_san=SanityFollowupInput(before=50,loss=1).model_copy(update={"before":-1})
        with self.assertRaises(ValidationError):resolve_sanity_followup(bad_san)


if __name__=="__main__":unittest.main()
