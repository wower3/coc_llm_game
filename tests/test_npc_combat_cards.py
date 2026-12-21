"""One NPC through preparation, a reviewed ending, treatment and another fight."""
import json
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from demos.combat.src import setup
from demos.combat.src.contracts import Command, DemoError
from src_test.domain.game.room_state import NPCState
from src_test.domain.scenario.models import EntityDefinition
from src_test.service import combat_cards, combat_loader
from src_test.service.game_service import GameService
from src_test.service.opening_service import OpeningService
from tests import test_combat_return as ending, test_room_combat as room
from tests.director_fixtures import ScriptedDirectorModel
from tests.test_director_actions import call


def guard(**variables):
    return dict(kind="npc", actor="guard", items=[],
                value=NPCState(name="守卫", location_id="loc_x", variables=variables).model_dump(mode="json"))


class NPCFields(unittest.TestCase):
    def test_existing_story_entity_keeps_original_serialization(self):
        data = dict(id="guard", name="守卫", description="值守", kind="character", source_refs=["quote"])
        self.assertEqual(EntityDefinition(**data).model_dump(mode="json"), data)
        for stats in ({"hp":12, "max_hp":10}, {}, {"hp":True}, {"template":"普通人"}):
            with self.subTest(stats=stats), self.assertRaises(ValidationError):
                EntityDefinition(**data, npc_stats=stats)
        with self.assertRaises(ValidationError):
            EntityDefinition(**{**data, "kind":"location"}, npc_stats={"hp":8})

    def test_explicit_source_numbers_only_and_room_overrides(self):
        from types import SimpleNamespace
        from src_test.domain.game.opening import OpeningNPC
        entity = EntityDefinition(id="guard", name="守卫", description="值守", kind="character",
            source_refs=["quote"], npc_stats={"hp":10,"skills":{"brawl":30,"listen":50}})
        f = SimpleNamespace(bundle=room.base.ending_bundle(), character="actor",
                            player=SimpleNamespace(user_id="user"))
        spec = room.opening(f)
        npc = OpeningNPC(instance_id="n", source_refs=["quote"],
            value=NPCState(name="守卫", definition_id="guard"))
        other = npc.model_copy(update={"instance_id":"m","value":npc.value.model_copy(update={
            "variables":{"vitals":{"hit_points":7},"skills":{"brawl":45}}})})
        result = OpeningService._include_npc_stats(spec.model_copy(update={"npcs":(npc,other)}),
                                                  SimpleNamespace(entities=[entity]))
        a,b = result.npcs
        self.assertEqual(a.value.variables, {"hp":10,"skills":{"brawl":30,"listen":50}})
        self.assertEqual(b.value.variables, {"vitals":{"hit_points":7},"skills":{"brawl":45,"listen":50}})
        self.assertEqual(npc.value.variables, {})

    def test_confirmed_synthetic_source_reaches_new_room_without_randomization(self):
        from hashlib import sha256
        from src_test.domain.scenario.preparation import digest
        from src_test.domain.scenario.releases import ConfirmedScenario
        from tests.release_fixtures import confirmed_bundle
        source = confirmed_bundle(version="scene-test-1", text="守卫生命10，闪避42。")
        entity = EntityDefinition(id="guard", kind="character", name="守卫", description="值守",
            source_refs=["quote"], npc_stats={"hp":10, "skills":{"dodge":42}})
        scene = room.base.ending_bundle().definition
        definition = scene.model_copy(update={"excerpts":source.definition.excerpts,
                                                "entities":(*scene.entities,entity)})
        data = definition.model_dump(mode="json")
        confirmation = source.confirmation.model_copy(update={"package_content_sha256":digest(data),
            "package_file_sha256":sha256(json.dumps(data,ensure_ascii=False).encode()).hexdigest()})
        bundle = ConfirmedScenario(definition=definition,confirmation=confirmation,sources=source.sources)
        def spec(f):
            data = room.opening(f).model_dump(mode="json")
            data["npcs"]=[dict(instance_id="guard1",source_refs=["quote"],
                               value=dict(definition_id="guard",name="守卫",location_id="loc_x"))]
            return room.OpeningSpec.model_validate(data)
        db = room.MemoryDatabase()
        f = room.NewOpeningRoom(db.work,bundle=bundle,spec_factory=spec)
        self.addCleanup(f.client.close)
        plan = f.prepare()
        self.assertEqual(plan.spec.npcs[0].value.variables, {"hp":10,"skills":{"dodge":42}})
        self.assertEqual(f.initialize().status_code, 200)
        with db.work() as work:
            self.assertEqual(work.states.get(f.room,"npc","guard1").payload["variables"],
                             {"hp":10,"skills":{"dodge":42}})

    def test_unchanged_cap_across_template_variations(self):
        from demos.combat.src import weapons
        catalogue = weapons._catalogue()
        for fields,expected in [
            ({"hp":10},(10,10)), ({"hp":10, "max_hp":12},(10,12)),
            ({"vitals":{"hit_points":6,"max_hp":10}},(6,10)),
            ({"hp":0, "max_hp":12, "status":"unconscious"}, (0,12)),
            ({"max_hp":9},(None,9)), ({},(None,None))]:
            with self.subTest(fields=fields):
                p = combat_loader.person(guard(**fields), catalogue)
                self.assertEqual((p.hp,p.max_hp), expected)
        p = combat_loader.person(guard(hp=10), catalogue)
        for i in range(100):
            values = setup.generate(p, "普通人", str(i))
            maximum = p.max_hp or (values["体质"]+values["体型"])//10
            self.assertEqual(p.hp, maximum)

    def test_aliases_missing_values_and_round_counters(self):
        sheet = {"vitals":{"hit_points":7,"max_hp":11,"mp":3},"attributes":{"str":57},
                 "skills":{"格斗（斗殴）":42,"摄影":38},"dodge":51,"other":7}
        values,hp,maximum = combat_cards.combat_values(sheet)
        self.assertEqual((values["力量"],values["格斗（斗殴）"],values["闪避"]), (57,42,51))
        combat_cards.store_card(sheet,dict(hp=5,max_hp=maximum,str=57,dex=71,defenses=3,can_participate=False,
            skills={"brawl":42,"dodge":51,"skill_1":38},
            skill_labels={"brawl":"格斗（斗殴）","dodge":"闪避","skill_1":"摄影"}))
        self.assertEqual(sheet,{"vitals":{"hit_points":5,"max_hp":11,"mp":3},"attributes":{"str":57,"dexterity":71},
                         "skills":{"格斗（斗殴）":42,"摄影":38},"dodge":51,"other":7})
        self.assertEqual(hp,7)
        for bad in ({"hp":10,"max_hp":9},{"hp":10,"vitals":{"hp":5}},{"skills":{"dodge":0}}):
            with self.assertRaises(DemoError):
                combat_cards.combat_values(bad)


class NPCRematch(unittest.TestCase):
    post = ending.CombatReturn.post

    def test_reviewed_return_treatment_and_reentry(self):
        c = self.c = room.CombatRoom()
        c.setUp()
        self.addCleanup(c.doCleanups)
        self.game = GameService(c.db.work)
        with c.db.work() as work:
            work.states.put(c.f.room,"npc","guard",guard(hp=10,attributes={"constitution":66},
                skills={"brawl":47,"listen":28},flag=True)["value"])
            work.commit()
        def read():
            with c.db.work() as work:
                return work.states.get(c.f.room,"npc","guard").payload["variables"]
        def start(template):
            c.loader.replies=[room.load_reply(participants=[dict(name="林岚",side="pc"),
                dict(name="守卫",side="enemy",goal="拦截",template=template)])]
            v=c.service.prepare(*c.args,c.row()["id"])
            self.assertEqual(v["status"],"active")
            return v
        c.settle()
        c.service.reviewer=ScriptedDirectorModel([ending.verdict()],database=c.db)
        view=start("普通人")
        self.assertIn("守卫｜NPC｜现场人物｜需选模板",c.loader.requests[-1][1]["content"])
        before=c.row()["state"]["actors"]["1"]
        self.assertEqual((before["hp"],before["max_hp"],before["con"],before["skills"]["brawl"]), (10,10,66,47))
        self.assertNotIn("max_hp",read())
        with c.db.work() as work:
            row=room.current_combat(work,c.f.room,lock=True)
            row.payload["state"]["actors"]["1"].update(hp=6,defenses=2)
            work.states.put(c.f.room,"director","room-combat",row.payload,expected_version=row.version)
            work.commit()
        c.director.replies=[ending.finish()]
        command=Command(command_id="peace",action="message",message="停手。",expected_version=view["version"])
        key=c.row()["id"]
        closed=c.service.submit(*c.args,key,command)
        self.assertEqual(closed["status"], "none")
        saved=read()
        self.assertEqual((saved["hp"],saved["max_hp"],saved["skills"]["listen"]), (6,10,28))
        self.assertTrue(saved["flag"])
        self.assertEqual(c.service.submit(*c.args,key,command),closed)
        self.assertEqual(read(),saved)
        self.post()

        class Heal:
            def for_messages(self,messages):
                op=json.loads(messages[-1]["content"])["result"]["ref"]
                return call("propose_turn",dict(settlement=dict(facts="守卫接受治疗。",scene_after="甲地"),
                    operations=[op],reply="守卫包扎好伤口。"),"healed")
        actions=[call("skill",{"name":"scene-state"},"s"),
            call("run_action",dict(action="modify_value",arguments=dict(target="守卫",field="生命值",
                operation="add",value=2,reason="包扎")), "heal"), Heal()]
        runtime,_,_=c.harness(actions)
        execution=room.base.execution(c.f,"我帮他包扎。",4)
        self.assertEqual(runtime.reviewed_director.run(execution).status,"completed")
        room.publish(runtime,c.f,execution)
        self.assertEqual(read(),{**saved,"hp":8})
        runtime,_,_=c.harness([room.proposal()])
        execution=room.base.execution(c.f,"我又强闯。",5)
        self.assertEqual(runtime.reviewed_director.run(execution).status,"completed")
        room.publish(runtime,c.f,execution)
        with patch.object(setup, "random", wraps=setup.random) as rng:
            start(None)
            rng.Random.assert_called_once_with(setup.fingerprint([c.row()["id"], "initiative"]))
        self.assertIn("守卫｜NPC｜现场人物｜已有卡", c.loader.requests[-1][1]["content"])
        again=c.row()["state"]["actors"]["1"]
        self.assertEqual((again["hp"],again["max_hp"],again["defenses"]), (8,10,0))
        for k in ("str","con","dex","siz","skills"):
            self.assertEqual(before[k],again[k])
