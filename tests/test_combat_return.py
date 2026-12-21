"""Approved combat endings and automatic story continuity in a real room workflow."""
import json
import unittest
from unittest.mock import patch

from demos.combat.src.contracts import Command
from src_test.domain.game.turns import RoomBusy
from src_test.service.game_service import GameService
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.memory_service import occurrence_from_record
from src_test.service.runtime_history import read_history
from tests import test_room_combat as entrance
from tests.director_fixtures import ScriptedDirectorModel
from tests.test_director_actions import call


def finish(key="end", text="守卫举起双手投降。"):
    return call("finish_combat_reply",dict(end_combat=True, facts="守卫投降，冲突结束。",reply=text),key)


def verdict(value="approve", **extra):
    return dict(content=json.dumps(dict(verdict=value,**extra),ensure_ascii=False))


def resume():
    return call("propose_turn",{"settlement":{"facts":"后门已经敞开。","scene_after":"甲地"},
        "reply":"门外的雨声渐渐清晰起来。"},"post")


class CombatReturn(unittest.TestCase):
    def setUp(self):
        c = self.c = entrance.CombatRoom()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.settle()
        self.key = c.row()["id"]
        self.start = c.service.prepare(*c.args,self.key)
        self.review = ScriptedDirectorModel([verdict()],database=c.db)
        c.service.reviewer = self.review
        self.command = Command(command_id="accept", action="message",
            message="我接受他的投降，不再攻击。", expected_version=self.start["version"])
        self.game = GameService(c.db.work)

    def submit(self, command=None):
        return self.c.service.submit(*self.c.args,self.key,command or self.command)

    def post(self):
        c=self.c
        jobs=JobService(c.db.work)
        post=c.row()["post_turn"]
        claim=jobs.claim(c.f.room,job_id(c.f.room,post,"director"),worker_id="story",ttl_seconds=900)
        runtime,director,review=c.harness([resume()])
        execution=JobExecution(jobs,claim)
        result=runtime.reviewed_director.run(execution)
        self.assertEqual(result.status,"completed",result)
        self.assertEqual(review.calls,1)
        self.assertTrue(self.game.current(*c.args).busy)
        text=entrance.publish(runtime,c.f,execution)
        self.assertEqual(text,"门外的雨声渐渐清晰起来。")
        self.assertFalse(self.game.current(*c.args).busy)
        return director.requests[0][1]["content"]

    def test_end_review_writeback_and_auto_resume(self):
        c=self.c
        with c.db.work() as work:
            row=entrance.current_combat(work,c.f.room,lock=True)
            player=row.payload["state"]["actors"]["0"]
            player.update(hp=6,major_wound=True)
            work.states.put(c.f.room,"director","room-combat",row.payload,expected_version=row.version)
            work.commit()
        c.director.replies=[finish()]
        view=self.submit()
        self.assertEqual(view["status"],"none",view.get("combat",{}).get("pause_reason"))
        self.assertEqual(c.version(),3)
        self.assertEqual(len(view["records"]),1)
        self.assertEqual(view["records"][0]["history"][-1]["text"],"守卫举起双手投降。")
        self.assertNotIn("守卫投降，冲突结束。",str(view))
        self.assertEqual(c.director.requests[0],self.review.requests[0][:len(c.director.requests[0])])
        self.assertEqual(self.review.requests[0][-2]["role"],"tool")
        self.assertEqual(self.submit(),view)
        self.assertEqual(self.review.calls,1)
        self.assertEqual(len(self.game.action_history(c.f.player,c.f.room).items),1)
        with c.db.work() as work:
            char=work.states.get(c.f.room,"character",c.f.character).payload["current"]
            self.assertEqual(char["sheet"]["vitals"]["hit_points"],6)
            self.assertIn("重伤",char["conditions"])
            events=read_history(work,c.f.room)
            battle,=[e for e in events if e.event_id.startswith("occurrence-combat-")]
            self.assertEqual(battle.turn_id,view["records"][0]["turn_id"])
            self.assertIn("第 1 回合 · 战斗记录",occurrence_from_record(battle).value.description)
        with self.assertRaises(RoomBusy):
            entrance.base.execution(c.f,"继续",3)
        first=self.post()
        for text in ("第 1 回合 · 战斗记录","守卫举起双手投降。","当前生命 6","系统自动续接任务"):
            self.assertIn(text,first)
        self.assertNotIn("## 玩家本轮原话",first)
        self.assertEqual(self.submit(),view)
        self.assertEqual(c.version(),4)
        execution=entrance.base.execution(c.f,"我看看门外。",4)
        runtime,director,_=c.harness([
            call("runtime_history",{"after":battle.sequence-1,"limit":1},"history"),
            call("read_record",{"ref":battle.event_id},"read-battle"),
            entrance.proposal(False)])
        self.assertEqual(runtime.reviewed_director.run(execution).status,"completed")
        packet=director.requests[0][1]["content"]
        self.assertEqual(len(director.requests),3)
        for request in director.requests[1:]:
            self.assertIn("守卫投降，冲突结束。",request[-1]["content"])
        self.assertIn("战后续接｜后门已经敞开。",packet)
        self.assertIn("门外的雨声渐渐清晰起来。",packet)
        self.assertIn("玩家本轮原话",packet)
        self.assertNotIn("回合 2",packet)
        self.assertEqual(len(self.game.action_history(c.f.player,c.f.room).items),2)

    def test_story_interruption_keeps_published_battle_and_resumes_once(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        c = self.c
        c.director.replies = [finish()]
        view = self.submit()
        post = c.row()["post_turn"]
        jobs = JobService(c.db.work)
        claim = jobs.claim(c.f.room, job_id(c.f.room, post, "director"), worker_id="story", ttl_seconds=900)
        runtime, director, review = c.harness([DirectorModelUnavailable("offline"), resume()])
        execution = JobExecution(jobs, claim)
        self.assertNotEqual(runtime.reviewed_director.run(execution).status, "completed")
        self.assertEqual(c.service.view(*c.args), view)
        self.assertTrue(self.game.current(*c.args).busy)
        self.assertEqual(c.version(), 3)
        self.assertEqual(runtime.reviewed_director.run(execution, retry_failed=True).status, "completed")
        self.assertEqual(entrance.publish(runtime, c.f, execution), "门外的雨声渐渐清晰起来。")
        self.assertFalse(self.game.current(*c.args).busy)
        self.assertEqual((director.calls, review.calls, self.review.calls, c.director.calls), (2, 1, 1, 1))
        self.assertEqual(c.service.view(*c.args), view)
        self.assertEqual(c.version(), 4)
        with c.db.work() as work:
            self.assertEqual(sum(e.event_id.startswith("occurrence-combat-")
                                 for e in read_history(work,c.f.room)), 1)

    def test_revision_cannot_publish_the_first_draft(self):
        self.c.director.replies=[finish(text="玩家擅自离开。"),finish("new")]
        self.review.replies.insert(0,verdict("revise",feedback="不要替玩家离开。"))
        result=self.submit()
        self.assertEqual(self.review.calls,2)
        self.assertNotIn("玩家擅自离开。",str(result))
        self.assertIn("不要替玩家离开",str(self.c.director.requests[1]))
        self.assertNotIn("你是战斗结束审阅人",str(self.c.director.requests[1]))
        self.assertEqual(self.c.version(),3)

    def test_withdraw_after_revise_keeps_room_in_battle(self):
        self.c.director.replies=[finish(),call("finish_combat_reply",{"reply":"对方仍在戒备。"},"more")]
        self.review.replies=[verdict("revise",feedback="冲突仍在继续。")]
        result=self.submit()
        self.assertEqual(self.review.calls,1)
        self.assertEqual(result["status"],"active")
        self.assertFalse(result["combat"]["ended"])
        self.assertEqual(self.c.version(),2)
        self.assertNotIn("post_turn",self.c.row())

    def test_review_timeout_reuses_candidate(self):
        self.c.director.replies=[finish()]
        self.review.replies.insert(0,RuntimeError("private"))
        result=self.submit()
        self.assertTrue(result["combat"]["paused"])
        self.assertNotIn("投降，冲突结束",str(result))
        self.assertEqual(self.c.version(),2)
        self.assertEqual(self.submit(Command(command_id="again",action="continue",expected_version=result["version"],
                                work_ref=result["combat"]["work_ref"]))["status"],"none")
        self.assertEqual(self.c.director.calls,1)
        self.assertEqual(self.review.calls,2)
        self.assertEqual(self.c.version(),3)

    def test_fail_before_commit_replays_only_saved_approval(self):
        c=self.c
        c.director.replies=[finish()]
        with patch("src_test.service.combat_return.JobService.enqueue_in",side_effect=RuntimeError("rollback")):
            with self.assertRaisesRegex(RuntimeError,"rollback"):
                self.submit()
        self.assertEqual(c.version(),2)
        self.assertNotIn("post_turn",c.row())
        view=c.service.view(*c.args)
        self.assertTrue(view["combat"]["paused"])
        self.assertNotIn("守卫举起双手投降。",str(view))
        result=self.submit(Command(command_id="resume",action="continue",expected_version=view["version"],
                            work_ref=view["combat"]["work_ref"]))
        self.assertEqual(result["status"],"none")
        self.assertEqual(c.director.calls,1)
        self.assertEqual(self.review.calls,1)
        self.assertEqual(c.version(),3)

    def test_missing_facts_and_tool_calling_review_fail_closed(self):
        c=self.c
        c.director.replies=[call("finish_combat_reply",dict(end_combat=True,reply="错误稿"),"no-facts"),finish()]
        self.review.replies=[call("finish_combat_reply",dict(end_combat=True,reply="非法调用"))]
        result=self.submit()
        self.assertEqual(self.review.calls,1)
        self.assertEqual(c.director.calls,2)
        self.assertTrue(result["combat"]["paused"])
        self.assertNotIn("错误稿",str(result))
        self.assertEqual(c.version(),2)

    def test_six_people_and_npc_mapping(self):
        c=entrance.CombatRoom()
        c.setUp()
        self.addCleanup(c.doCleanups)
        with c.db.work() as work:
            for i in (1,2):
                from src_test.domain.game.room_state import NPCState
                value=NPCState(name="守卫"+str(i), location_id="loc_x",variables={"hp":10} if i==1 else {})
                work.states.put(c.f.room,"npc","guard"+str(i),value.model_dump(mode="json"))
            work.commit()
        c.settle()
        c.service.reviewer = self.review
        participants=[dict(name="林岚",side="pc")]
        for i,name in enumerate(["周衡","沈宁","守卫1","守卫2","船工"]):
            participants.append(dict(name=name,side="pc" if i<2 else "enemy",template="普通人",
                goal="阻拦",new_npc=None if name.startswith("守卫") else "现场人员"))
        c.loader.replies=[entrance.load_reply(participants=participants)]
        key=c.row()["id"]
        view=c.service.prepare(*c.args,key)
        self.assertEqual(len(view["combat"]["actors"]),6)
        with c.db.work() as work:
            row=entrance.current_combat(work,c.f.room,lock=True)
            for actor in row.payload["state"]["actors"].values():
                if actor["name"].startswith("守卫"):
                    actor.update(hp=5,can_participate=False)
            work.states.put(c.f.room,"director","room-combat",row.payload,expected_version=row.version)
            work.commit()
        c.director.replies=[finish()]
        result=c.service.submit(*c.args,key,self.command)
        self.assertEqual(result["status"],"none")
        with c.db.work() as work:
            npcs=work.states.list(c.f.room,"npc",after_entity_id="",limit=10)
            self.assertEqual(len(npcs),2)
            first = work.states.get(c.f.room,"npc","guard1").payload["variables"]
            second = work.states.get(c.f.room,"npc","guard2").payload["variables"]
            self.assertEqual((first["hp"], first["max_hp"]), (5, 10))
            self.assertEqual(second["hp"], 5)
            for card in (first, second):
                self.assertIn("strength", card["attributes"])
                self.assertIn("brawl", card["skills"])
                self.assertGreaterEqual(card["max_hp"], card["hp"])
            self.assertNotIn("死亡",str(npcs))
        self.c = c
        self.game = GameService(c.db.work)
        self.post()
