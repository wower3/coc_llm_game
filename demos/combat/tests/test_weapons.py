from demos.combat.tests.native_input import call_action
"""CoC weapon binding, DB, impales, stale plans, and native boundary regression."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from demos.combat.src.app import Combat, Command, DemoError, Store
from demos.combat.src.contracts import Propose
from demos.combat.src import weapons
from demos.combat.tests.test_combat_demo import Sequence
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app, DEFAULT_DATABASE
from demos.combat.src.contracts import VERSION, RELEASE
from demos.combat.src.contracts import Finish
from pydantic import ValidationError


class WeaponTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "weapons.sqlite3")
        self.serial = 0

    def tearDown(self):
        self.temp.cleanup()

    def game(self, *values, loadout="club", opening="attack"):
        rng = Sequence(*values)
        c = Combat(self.store, randbelow=rng)
        sid, _ = c.new("rules", opening, loadout=loadout)
        return c, sid, rng

    def edit(self, sid, fn):
        version, s = self.store.state(sid)
        fn(s)
        self.store.save(sid, version, s)

    def send(self, c, sid, action, **fields):
        self.serial += 1
        return c.submit(sid, Command(command_id=f"weapon_{self.serial}", expected_version=self.store.state(sid)[0], action=action, **fields))

    def confirm(self, c, sid, public):
        return self.send(c, sid, "confirm", confirmation_ref=public["confirmation"]["ref"])

    def high_hp(self, sid, *, db=False):
        def apply(s):
            s["actors"]["1"].update(hp=100, max_hp=100)
            if db:
                s["actors"]["0"].update(str=70, siz=60)
        self.edit(sid, apply)

    def test_axe_card_and_actual_roll_use_axe20_despite_brawl80(self):
        c, sid, rng = self.game(0, 4, 0, 9, loadout="axe")
        self.edit(sid, lambda s: s["actors"]["0"]["skills"].update(brawl=80, axe=20))
        r = self.send(c, sid, "attack", target_ref="1")
        self.assertEqual((r["confirmation"]["target"], r["confirmation"]["skill_key"], rng.calls), (20, "axe", 0))
        self.assertIn("斧", r["confirmation"]["label"])
        r = self.confirm(c, sid, r)
        self.assertEqual((r["rolls"][0]["target"], r["rolls"][0]["value"], r["rolls"][0]["level"]), (20, 40, "失败"))
        self.assertFalse(any(x["level"] == "伤害" for x in r["rolls"]))

    def test_player_axe_fight_back_uses_own_weapon_specialty(self):
        c, sid, rng = self.game(0, 9, 0, 4, loadout="axe", opening="defend")
        self.edit(sid, lambda s: s["actors"]["0"]["skills"].update(brawl=80, axe=20))
        r = self.send(c, sid, "fight_back")
        self.assertEqual(r["confirmation"]["target"], 20)
        r = self.confirm(c, sid, r)
        own = next(x for x in r["rolls"] if x["actor_ref"] == "0")
        self.assertEqual((own["skill_key"], own["target"], own["level"]), ("axe", 20, "失败"))

    def test_npc_axe_binding_and_hidden_skill_threshold(self):
        c, sid, rng = self.game(0, 4, 0, 4)
        version, s = self.store.state(sid)
        s["actors"]["1"]["skills"].update(brawl=80, axe=20)
        s["weapons"]["weapon_1"] = weapons.make_item("weapon_011", "1")
        attack = Propose.model_validate({"action": {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": "weapon_0"}})
        c.engine.propose(sid, s, attack.action, "npc_axe_attack")
        response = Propose.model_validate({"action": {"action_type": "fight_back", "respond_to": s["exchange"]["id"], "weapon_ref": "weapon_1"}})
        c.engine.propose(sid, s, response.action, "npc_axe_response")
        c.engine.confirm(sid, s, c.engine.confirmation(s)["ref"])
        self.assertEqual((s["rolls"][1]["target"], s["rolls"][1]["level"]), (20, "failure"))
        public = c.public(sid, version, s)
        self.assertIsNone(public["rolls"][1]["target"])
        self.assertNotIn("skills", public["actors"][1])

    def test_knife_extreme_additional_damage_waits_for_second_confirmation(self):
        c, sid, rng = self.game(0, 1, 0, 9, 0, loadout="knife")
        self.high_hp(sid)
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.assertEqual((r["confirmation"]["kind"], r["confirmation"]["expression"], rng.calls), ("damage", "1d4+4", 4))
        self.assertEqual(self.store.state(sid)[1]["actors"]["1"]["hp"], 100)
        self.assertFalse(r["confirmation"]["modifiable"])
        r = self.confirm(c, sid, r)
        result = next(x for x in r["rolls"] if x["label"] == "穿刺伤害")
        self.assertEqual((result["value"], result["fixed"], rng.calls), (5, False, 5))
        self.assertEqual(result["groups"][0]["values"], [1])

    def test_ordinary_knife_rolls_weapon_and_DB_once(self):
        c, sid, rng = self.game(0, 4, 0, 9, 1, 2, loadout="knife")
        self.high_hp(sid, db=True)
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.assertEqual(r["confirmation"]["expression"], "1d4+1d4")
        r = self.confirm(c, sid, r)
        damage = next(x for x in r["rolls"] if x["label"] == "伤害")
        self.assertEqual((damage["value"], damage["fixed"]), (5, False))
        self.assertEqual([g["values"] for g in damage["groups"]], [[2], [3]])

    def test_extreme_knife_DB_maximum_not_rolled_or_added_twice(self):
        c, sid, rng = self.game(0, 1, 0, 9, 2, loadout="knife")
        self.high_hp(sid, db=True)
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.assertEqual(r["confirmation"]["expression"], "1d4+8")
        r = self.confirm(c, sid, r)
        d = next(x for x in r["rolls"] if x["label"] == "穿刺伤害")
        self.assertEqual((d["value"], len(d["groups"]), rng.calls), (11, 1, 5))

    def test_axe_extreme_uses_weapon_constant_and_DB_once(self):
        c, sid, rng = self.game(4, 0, 0, 9, 1, loadout="axe")
        self.high_hp(sid, db=True)
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.assertEqual(r["confirmation"]["expression"], "1d6+1+11")
        r = self.confirm(c, sid, r)
        self.assertEqual(next(x for x in r["rolls"] if x["label"] == "穿刺伤害")["value"], 14)

    def test_extreme_unarmed_maximizes_applicable_DB_without_fake_dice(self):
        c, sid, rng = self.game(0, 1, 0, 9)
        self.high_hp(sid, db=True)
        self.edit(sid, lambda s: s["actors"]["0"].update(weapon_ref="unarmed_0"))
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        d = next(x for x in r["rolls"] if x["label"] == "固定伤害")
        self.assertEqual((d["value"], d["fixed"], d["groups"], rng.calls), (7, True, [], 4))

    def test_extreme_and_critical_knife_fight_back_stay_ordinary_damage(self):
        for units, tens in ((0, 1), (1, 0)):
            with self.subTest(value=tens * 10 + units):
                c, sid, rng = self.game(0, 9, units, tens, 1, 2, loadout="knife", opening="defend")
                self.high_hp(sid, db=True)
                r = self.confirm(c, sid, self.send(c, sid, "fight_back"))
                self.assertEqual(r["confirmation"]["expression"], "1d4+1d4")
                r = self.confirm(c, sid, r)
                d = next(x for x in r["rolls"] if x["level"] == "伤害")
                self.assertEqual((d["value"], d["fixed"], d["impale"]), (5, False, False))

    def test_negative_DB_zero_damage_cannot_heal(self):
        c, sid, rng = self.game(0, 4, 0, 9, 0)
        self.edit(sid, lambda s: (s["actors"]["0"].update(str=30, siz=30, weapon_ref="unarmed_0")))
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.assertEqual(r["confirmation"]["expression"], "1d3-2")
        before = self.store.state(sid)[1]["actors"]["1"]["hp"]
        r = self.confirm(c, sid, r)
        self.assertEqual(self.store.state(sid)[1]["actors"]["1"]["hp"], before)
        d = next(x for x in r["rolls"] if x["level"] == "伤害")
        self.assertEqual((d["value"], d["raw_value"]), (0, -1))

    def test_DB_table_boundaries_and_out_of_range_reject(self):
        for total, expression in ((2, "-2"), (64, "-2"), (65, "-1"), (84, "-1"), (85, "0"),
                (124, "0"), (125, "1d4"), (164, "1d4"), (165, "1d6"), (204, "1d6")):
            with self.subTest(total=total):
                self.assertEqual(weapons.damage_bonus({"str": 1, "siz": total - 1})["expression"], expression)
        with self.assertRaises(DemoError): weapons.damage_bonus({"str": 100, "siz": 105})
        for bad in (0, -1, True, "60"):
            with self.subTest(bad=bad), self.assertRaises(DemoError): weapons.damage_bonus({"str": bad, "siz": 60})

    def test_spear_without_DB_does_not_inherit_actor_bonus(self):
        c, sid, rng = self.game(0, 4, 0, 9, 1)
        self.high_hp(sid, db=True)
        def equip(s):
            s["weapons"]["weapon_0"] = weapons.make_item("weapon_020", "0")
            s["actors"]["0"]["skills"]["spear"] = 60
        self.edit(sid, equip)
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.assertEqual(r["confirmation"]["expression"], "1d8+1")
        r = self.confirm(c, sid, r)
        self.assertEqual(next(x for x in r["rolls"] if x["label"] == "伤害")["value"], 3)

    def test_saved_plan_not_silently_retargeted_after_skill_change(self):
        c, sid, rng = self.game(loadout="axe")
        r = self.send(c, sid, "attack", target_ref="1")
        self.edit(sid, lambda s: s["actors"]["0"]["skills"].update(axe=80))
        self.assertEqual(c.public(sid)["confirmation"]["target"], 20)
        with self.assertRaisesRegex(DemoError, "stale_plan"):
            self.confirm(c, sid, c.public(sid))
        self.assertEqual(rng.calls, 0)

    def test_damage_plan_change_preserves_hit_and_waits_for_original_basis(self):
        c, sid, rng = self.game(0, 1, 0, 9, 0, loadout="knife")
        self.high_hp(sid)
        r = self.confirm(c, sid, self.send(c, sid, "attack", target_ref="1"))
        self.edit(sid, lambda s: s["actors"]["0"].update(str=70))
        with self.assertRaisesRegex(DemoError, "stale_plan"):
            self.confirm(c, sid, c.public(sid))
        self.assertEqual((rng.calls, len(c.public(sid)["rolls"])), (4, 2))
        self.edit(sid, lambda s: s["actors"]["0"].update(str=60))
        r = self.confirm(c, sid, c.public(sid))
        self.assertEqual((rng.calls, len(r["rolls"])), (5, 3))

    def test_missing_specialty_rejects_before_declaration(self):
        c, sid, rng = self.game(loadout="axe")
        version, s = self.store.state(sid); del s["actors"]["0"]["skills"]["axe"]
        action = Propose.model_validate({"action": {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": "weapon_0"}}).action
        with self.assertRaisesRegex(DemoError, "unsupported_skill"):
            c.engine.propose(sid, s, action, "missing")
        self.assertIsNone(s["exchange"])
        self.assertEqual(rng.calls, 0)

    def test_unbound_firearm_or_half_DB_weapon_does_not_become_melee(self):
        c, sid, rng = self.game()
        for ref in ("weapon_030", "weapon_003", "weapon_004"):
            with self.subTest(profile=ref):
                version, s = self.store.state(sid)
                s["weapons"]["weapon_0"] = weapons.make_item(ref, "0")
                action = Propose.model_validate({"action": {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": "weapon_0"}}).action
                with self.assertRaisesRegex(DemoError, "unsupported_weapon"):
                    c.engine.propose(sid, s, action, "unsupported_" + ref)
                self.assertIsNone(s["exchange"])
        self.assertEqual(rng.calls, 0)

    def test_unarmed_cannot_be_dropped_as_an_object(self):
        c, sid, rng = self.game(); version, s = self.store.state(sid)
        action = Propose.model_validate({"action": {"action_type": "drop_item", "actor_ref": "0", "item_ref": "unarmed_0", "reason": "放下"}}).action
        with self.assertRaisesRegex(DemoError, "徒手"):
            c.engine.propose(sid, s, action, "drop_body")

    def test_take_new_weapon_has_one_authoritative_profile_not_stale_name(self):
        c, sid, rng = self.game(); version, s = self.store.state(sid)
        s["weapons"]["floor_axe"] = weapons.make_item("weapon_011", None)
        action = Propose.model_validate({"action": {"action_type": "take_item", "actor_ref": "0", "item_ref": "floor_axe", "reason": "手边斧头"}}).action
        c.engine.propose(sid, s, action, "take_axe")
        public = c.public(sid, version, s)
        self.assertIn("斧", public["actors"][0]["weapon"])
        self.assertEqual(public["actors"][0]["attack_skill"]["target"], 20)
        self.assertNotIn("weapon", s["actors"]["0"])

    def test_profile_views_are_copies_and_penetration_is_not_impaling(self):
        club, knife = weapons.profile("weapon_008"), weapons.profile("weapon_014")
        self.assertFalse(club["impaling"]); self.assertTrue(knife["impaling"])
        club["base_damage"] = "100d100"
        self.assertEqual(weapons.profile("weapon_008")["base_damage"], "1d6")

    def test_all_bound_weapon_skills_and_db_modes_have_explicit_profiles(self):
        for ref, key in (("weapon_008", "brawl"), ("weapon_011", "axe"), ("weapon_022", "sword"), ("weapon_017", "flail"), ("weapon_020", "spear")):
            with self.subTest(profile=ref):
                self.assertEqual(weapons.profile(ref)["skill_key"], key)

    def test_prose_common_private_wording_rejected_but_actual_roll_allowed(self):
        c, sid, rng = self.game(7, 4, 0, 9, opening="defend"); version, s = self.store.state(sid)
        s["work"] = c._work(s, Command(command_id="text", expected_version=version, action="message", message="只提问"))
        args = {"reply": "拦路者现在还剩8点生命值，斗殴技能是45。"}
        with self.assertRaisesRegex(DemoError, "private_information"):
            c._tool(sid, deepcopy(s), deepcopy(s["work"]), "finish_combat_reply", args, "bad_text")
        response = {"action": {"action_type": "dodge"}}
        call_action(c,sid,s,s["work"],(response)['action'],"actual_response")
        c.engine.confirm(sid, s, c.engine.confirmation(s)["ref"])
        s["work"] = c._work(s, Command(command_id="after_confirm",expected_version=version,action="confirm",confirmation_ref="card"))
        args["reply"]="拦路者的斗殴掷出47，失败。请继续选择。"
        result, done = c._tool(sid, s, s["work"], "finish_combat_reply", args, "public_roll")
        self.assertFalse(done)
        self.assertEqual(result["status"], "continue")

    def test_API_loadouts_use_current_protocol_and_actual_weapon_specialty(self):
        app = create_app(self.store.path,catalogue=weapons._catalogue())
        with TestClient(app) as client:
            for loadout, key, target in (("club", "brawl", 60), ("axe", "axe", 20), ("knife", "brawl", 60)):
                with self.subTest(loadout=loadout):
                    response = client.post("/api/new", json={"mode": "rules", "opening": "attack", "loadout": loadout})
                    self.assertEqual(response.status_code, 200)
                    data = response.json()
                    self.assertEqual((data["protocol"], data["loadout"]), (VERSION, loadout))
                    self.assertEqual((data["actors"][0]["attack_skill"]["skill_key"], data["actors"][0]["attack_skill"]["target"]), (key, target))
            self.assertEqual(client.post("/api/new", json={"mode": "rules", "loadout": "pistol"}).status_code, 422)
        self.assertEqual(DEFAULT_DATABASE.name, f"combat-{RELEASE}.sqlite3")

    def test_previous_protocol_cannot_reenter_current_execution(self):
        c, sid, rng = self.game()
        self.edit(sid, lambda s: s.update(protocol="combat-demo-0.2.0"))
        with self.assertRaises(DemoError):
            self.send(c, sid, "attack", target_ref="1")
        self.assertEqual(rng.calls, 0)

    def test_rule_explanation_uses_program_text_and_preserves_decision(self):
        c, sid, rng = self.game(opening="defend"); version, s = self.store.state(sid)
        decision = c.engine.decision(s)
        s["work"] = c._work(s, Command(command_id="rule", expected_version=version, action="message", message="只问规则"))
        result, done = c._tool(sid, s, s["work"], "finish_combat_reply",
            {"reply": "", "rule_refs": ["melee_fight_back"]}, "rules")
        self.assertTrue(done)
        self.assertEqual(s["history"][-1]["text"], "**反击**\n\n"+weapons.RULE_EXPLANATIONS["melee_fight_back"]["text"])
        self.assertEqual(c.engine.decision(s), decision)
        self.assertEqual(rng.calls, 0)

    def test_rules_and_free_narration_cannot_be_mixed_or_invent_references(self):
        for body in ({"reply": "错误规则", "rule_refs": ["melee_dodge"]}, {"rule_refs": ["invented"]}, {"reply": ""}):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                Finish.model_validate(body)


if __name__ == "__main__":
    unittest.main()
