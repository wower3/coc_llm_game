"""Task scopes run through the real proposal, review and settlement services."""

import json
import unittest
from types import SimpleNamespace

from src_test.adapter.runtime_services import assemble_harness
from src_test.service.feed_service import FeedService
from src_test.service.harness.director_actions import ActionRejected
from src_test.service.harness.short_actions import _expand_shared_settlement
from src_test.service.harness.short_tools import SubmitSharedSettlement
from src_test.service.job_service import JobExecution, JobService, job_id
from tests.context_fixtures import begin_director, finish_output
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.gameplay_capability_fixtures import enable_capabilities
from tests.review_fixtures import review_reply
from tests.settlement_fixtures import seed_settlement_rooms
from tests.test_director_actions import call
from tests.test_investigation_orders import settings


class RecordingModel(ScriptedDirectorModel):
    def __init__(self, replies, **kwargs):
        super().__init__(replies, **kwargs)
        self.tools = []

    def respond(self, messages, tools):
        self.tools.append({tool["name"]: tool for tool in tools})
        return super().respond(messages, tools)


def batch(*requests):
    return {"tool_calls": [call(name, args, f"prepare-{index}")["tool_calls"][0]
                           for index, (name, args) in enumerate(requests)]}


class Submit:
    def __init__(self, text="你完成了这次交互。", *, event_kind="observation"):
        self.text, self.event_kind = text, event_kind

    def for_messages(self, messages):
        replies = [json.loads(message["content"]) for message in messages if message["role"] == "tool"]
        results = [reply["result"] for reply in replies if reply["status"] == "ok"]
        prepared = [value["ref"] for value in results if value.get("status") == "prepared_not_applied"]
        evidence = [value["check_id"] for value in results if "check_id" in value] or ["quote"]
        return call("propose_turn", {"action": "根据玩家本轮的实际行为处理", "reply": self.text,
            "events": [{"kind": self.event_kind, "text": self.text, "evidence": evidence}, *prepared]}, "submit")


class AtomicDirectorToolsTests(unittest.TestCase):
    def test_v27_chinese_scene_name_settles_to_internal_id(self):
        from tests.test_scene_names import bind_fixture_scene_names
        self.start(); bind_fixture_scene_names(self.db)
        harness = self.harness([call("propose_turn", {
            "settlement":{"facts":"调查员从宅邸步行抵达附近街区。","move_to":"附近街区"},
            "reply":"你走到附近街区，先停下来看看。","evidence":["quote"]})], version=27)
        self.assertEqual(harness.reviewed_director.run(self.execution).status,"completed")
        self.assertEqual(self.db.data["states"][("room-a","character","actor-a")].payload["current"]["location_id"],"loc_y")
        schema=self.model.tools[0]["propose_turn"]["parameters"]
        self.assertNotIn('"pattern"',json.dumps(schema["$defs"]["NamedBriefSettlement"]["properties"]["move_to"]))
        self.assertIn("换场使用的中文场景名",self.model.requests[0][1]["content"])

    def test_v27_bad_name_returns_chinese_feedback_and_can_be_corrected(self):
        from tests.test_scene_names import bind_fixture_scene_names
        self.start();bind_fixture_scene_names(self.db)
        args={"settlement":{"facts":"调查员抵达附近街区。","move_to":"neighborhood"},
              "reply":"你抵达附近街区。","evidence":["quote"]}
        harness=self.harness([call("propose_turn",args,"bad"),
            call("propose_turn",{**args,"settlement":{**args["settlement"],"move_to":"附近街区"}},"correct")],version=27)
        self.assertEqual(harness.reviewed_director.run(self.execution).status,"completed")
        result=json.loads(self.model.requests[1][-1]["content"])
        self.assertEqual(result["code"],"scene_name_not_found")
        self.assertIn("附近街区",result["instruction"])
        self.assertIn("不要仅删掉换场",result["instruction"])
        self.assertEqual(self.db.data["states"][("room-a","character","actor-a")].payload["current"]["location_id"],"loc_y")

    def start(self, *, expanded=False):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            owner, self.player, self.other = seed_settlement_rooms(work)
            if expanded:
                enable_capabilities(work, owner)
            work.commit()
        self.jobs = JobService(self.db.work)
        self.execution = JobExecution(self.jobs, begin_director(self.db.work, self.player, "room-a", ttl=900))

    def harness(self, replies, *, review="approve", hook=None, version=10, **options):
        self.model = RecordingModel(replies, database=self.db)
        decisions = []
        for verdict in (review,) if isinstance(review, str) else review:
            decision = json.loads(review_reply(verdict)["content"])
            if version >= 21:
                if verdict == "approve":
                    decision.pop("issues")
                    decision.pop("evidence")
                else:
                    decision = {"verdict": verdict, "feedback": decision["issues"][0]["revision_hint"]}
            else:
                for row in (decision, *decision["issues"]):
                    row["evidence"] = ["quote"]
                    if "target_path" in row:
                        del row["target_path"]
                        row["target"] = "P1.正文"
            decisions.append({"content": json.dumps(decision)})
        self.reviewer = ScriptedDirectorModel(decisions, database=self.db, hook=hook)
        return assemble_harness(self.db.work, settings(), director_model=self.model, review_model=self.reviewer,
            narration_model=ScriptedDirectorModel([]), output_model=ScriptedDirectorModel([]),
            director_semantic_version=version, **options)

    def test_value_reads_are_review_evidence_and_append_once_on_revision(self):
        self.start()
        field = {"kind": "attribute", "key": "strength"}
        threshold = {**field, "minimum": 60}
        harness = self.harness([
            call("read_investigator_value", threshold, "threshold"),
            call("read_investigator_value", threshold, "duplicate"),
            call("read_investigator_value", {**field, "key": "absent"}, "missing"),
            call("propose_turn", {"settlement": {"action": "核对门槛"}, "reply": "力量未达到 60。"}, "proposal"),
            call("read_investigator_value", field, "value"),
            call("propose_turn", {"settlement": {"action": "回答读数"}, "reply": "你的力量是 55。"}, "revision"),
        ], version=21, review=("revise", "approve"), direct_investigator_value=True)
        result = harness.reviewed_director.run(self.execution)
        self.assertEqual(result.status, "completed")
        first, second = self.reviewer.requests
        self.assertEqual(second[:2], first)
        material = first[1]["content"].split("## 本轮可直接引用的材料")[1].split("## 导演拟结算步骤")[0]
        self.assertEqual(material.count("strength 未达到 60"), 1)
        self.assertNotIn("strength 为 55", material)
        self.assertNotIn("absent", material)
        latest = second[-1]["content"]
        self.assertIn("[Q2] 程序读取的当前调查员角色卡单项结果｜当前调查员的 strength 为 55。", latest)
        self.assertNotIn("strength 未达到 60", latest)
        self.assertIn("本轮已读取的单项角色数值", self.model.requests[4][1]["content"])
        with self.db.work() as work:
            self.assertEqual(work.checks.for_turn("room-a", self.execution.claim.turn_id), ())

    def test_brief_f_is_reviewed_and_reused_as_one_turn_without_player_prose(self):
        self.start()
        facts = "调查员走到另一处地点。对方告知失书一事。"
        prose = "门帘拂过袖口。这句叙述只发给玩家。"
        harness = self.harness([call("propose_turn", {
            "settlement": {"facts": facts, "move_to": "loc_y"}, "reply": prose, "evidence": ["quote"],
        })], version=22)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        candidate = self.reviewer.requests[0][1]["content"].split("## 导演拟结算步骤\n")[1].split("\n\n## ")[0]
        self.assertEqual(candidate.splitlines()[0], f"F1｜{facts}")
        self.assertEqual(len(candidate.splitlines()), 2)
        self.assertTrue(candidate.splitlines()[1].startswith("场景转换："))
        finish_output(self.db.work, "room-a", self.execution.claim.turn_id, self.player)
        self.execution = JobExecution(self.jobs, begin_director(self.db.work, self.player, "room-a", ttl=900))
        next_turn = self.harness([call("propose_turn", {
            "settlement": {"facts": "调查员停在原处。"}, "reply": "你停在原地。",
        })], version=22)
        self.assertEqual(next_turn.reviewed_director.run(self.execution).status, "completed")
        packet = self.model.requests[0][1]["content"]
        self.assertNotIn("## 当前调查员已获知", packet)
        self.assertNotIn(prose, packet)
        self.assertIn(f"回合 1｜{facts}", packet)
        self.assertEqual(packet.count(facts), 1)

    def test_short_event_ref_queries_and_evidence_resolve_to_committed_id(self):
        self.start()
        harness = self.harness([call("propose_turn", {
            "settlement": {"facts": "对方告诉调查员失书一事。"}, "reply": "你听说了失书的事。", "evidence": ["quote"],
        })], version=23)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        with self.db.work() as work:
            event = next(row for row in work.events.list("room-a") if row.payload.get("record_type") == "occurrence")
        full = event.event_id
        short = full[:23]
        self.assertEqual(len(full), 75)
        finish_output(self.db.work, "room-a", self.execution.claim.turn_id, self.player)
        self.execution = JobExecution(self.jobs, begin_director(self.db.work, self.player, "room-a", ttl=900))
        next_turn = self.harness([
            call("read_record", {"ref": short}, "read-event"),
            call("runtime_history", {}, "history"),
            call("propose_turn", {"settlement": {"facts": "调查员据此决定继续查失书。"},
                                   "reply": "你决定继续查失书。", "evidence": [short]}, "submit"),
        ], version=23)
        self.assertEqual(next_turn.reviewed_director.run(self.execution).status, "completed")
        packet = self.model.requests[0][1]["content"]
        self.assertIn(short, packet)
        self.assertNotIn(full, packet)
        result = self.model.requests[1][-1]["content"]
        self.assertIn(short, result)
        self.assertNotIn(full, result)
        history = self.model.requests[2][-1]["content"]
        self.assertIn(short, history)
        self.assertNotIn(full, history)
        with self.db.work() as work:
            latest = next(row for row in work.events.list("room-a")
                          if row.turn_id == self.execution.claim.turn_id and row.payload.get("record_type") == "occurrence")
        self.assertEqual(latest.payload["value"]["evidence"][0]["id"], full)

    def stock(self):
        with self.db.work() as work:
            gameplay = work.states.get("room-a", "gameplay", "current").payload
            balances = {account["id"]: account["cents"] for account in gameplay["accounts"]}
            items = {row.entity_id: row.payload for row in work.states.list("room-a", "inventory")}
        return balances, items

    def trade(self):
        return [call("load_skill", {"name": "transactions"}, "skill"), batch(
            ("prepare_payment", {"from_account": "player_cash", "to_account": "vendor_cash", "cents": 200,
                                 "evidence": ["e1"]}),
            ("prepare_item_transfer", {"item": "stock", "destination": {"kind": "character", "id": "actor-a"},
                                       "quantity": 1, "evidence": ["e1"]})), Submit()]

    def test_trade_tools_are_scoped_and_commit_together_once(self):
        self.start(expanded=True)
        before = self.stock()
        harness = self.harness(self.trade(), hook=lambda *_: self.assertEqual(self.stock(), before))
        outcome = harness.reviewed_director.run(self.execution)
        self.assertEqual(outcome.status, "completed")
        initial, activated, *_ = self.model.tools
        self.assertEqual(set(activated) - set(initial), {"prepare_item_transfer", "prepare_payment", "read_skill_reference"})
        self.assertNotIn("prepare_state", activated)
        balances, items = self.stock()
        self.assertEqual(balances, {"player_cash": 1800, "vendor_cash": 200})
        self.assertEqual(items["stock"]["quantity"], 2)
        purchased, = set(items) - set(before[1])
        self.assertEqual(items[purchased]["holder"], {"kind": "character", "id": "actor-a"})
        self.assertEqual(items[purchased]["quantity"], 1)
        self.assertEqual(harness.reviewed_director.run(self.execution), outcome)
        self.assertEqual(self.stock(), (balances, items))
        self.assertEqual(self.reviewer.calls, 1)

    def test_rejected_trade_changes_neither_account_nor_inventory(self):
        self.start(expanded=True)
        before = self.stock()
        outcome = self.harness(self.trade(), review="reject").reviewed_director.run(self.execution)
        self.assertEqual(outcome.status, "rejected")
        self.assertEqual(self.stock(), before)

    def test_disclosure_is_delivered_only_to_its_audience(self):
        self.start()
        secret = "只有指定角色听到这条线索。"
        harness = self.harness([call("load_skill", {"name": "knowledge-sharing"}, "skill"), batch(
            ("prepare_disclosure", {"text": secret, "audience": ["actor-b"], "sources": ["e1"]}),
            ("prepare_knowledge_grant", {"text": "角色单独掌握的资料。", "audience": ["actor-b"], "source_event": "e1"})),
            Submit("你等候回应。")])
        result = harness.reviewed_director.run(self.execution)
        self.assertEqual(result.status, "completed")
        with self.db.work() as work:
            grant, = work.states.list("room-a", "knowledge")
            self.assertEqual(grant.payload["value"]["character_ids"], ["actor-b"])
        claim = self.jobs.claim("room-a", job_id("room-a", result.turn_id, "narration"), worker_id="narration-test", ttl_seconds=900)
        self.assertEqual(harness.narrator.run(JobExecution(self.jobs, claim)).status, "completed")
        feed = FeedService(self.db.work)
        self.assertEqual([item.payload.text for item in feed.page(self.player, "room-a").items], ["你等候回应。"])
        self.assertEqual([item.payload.text for item in feed.page(self.other, "room-a").items], [secret])

    def test_scene_state_adapts_to_basic_and_expanded_rooms(self):
        for expanded in (False, True):
            with self.subTest(expanded=expanded):
                self.start(expanded=expanded)
                condition = ({"subject": {"kind": "npc", "id": "npc-1"}, "condition": "test_alert"} if expanded
                             else {"npc": "npc-1", "condition": "开始警觉"})
                harness = self.harness([call("load_skill", {"name": "scene-state"}, "skill"), batch(
                    ("prepare_time_advance", {"minutes": 5, "evidence": ["e1"]}),
                    ("prepare_condition_change", {**condition, "present": True, "evidence": ["e1"]}),
                    ("prepare_npc_move", {"npc": "npc-1", "location": "loc_y", "evidence": ["e1"]}),
                    ("prepare_world_location", {"location": "loc_z", "evidence": ["e1"]}),
                    ("prepare_state_value", {"key": "test_open", "value": True, "evidence": ["e1"]})), Submit()])
                result = harness.reviewed_director.run(self.execution)
                self.assertEqual(result.status, "completed")
                with self.db.work() as work:
                    world = work.states.get("room-a", "world", "current").payload
                    npc = work.states.get("room-a", "npc", "npc-1").payload
                    self.assertEqual((world["elapsed_minutes"], world["variables"]["test_open"], npc["location_id"]),
                                     (5, True, "loc_y"))
                    self.assertIn("loc_z", world["location_ids"])
                    self.assertIn("test_alert" if expanded else "开始警觉", npc["conditions"])

    def test_magic_calculation_settles_and_unconfigured_reward_is_not_exposed(self):
        self.start()
        harness = self.harness([call("load_skill", {"name": "rule-resources"}, "skill"),
            call("spend_magic", {"goal": "为本次规则效果付出魔法值", "points": 2}, "spend"),
            Submit(event_kind="rule_result")])
        result = harness.reviewed_director.run(self.execution)
        self.assertEqual(result.status, "completed")
        self.assertEqual(set(self.model.tools[1]) - set(self.model.tools[0]), {"spend_magic"})
        with self.db.work() as work:
            state = work.states.get("room-a", "character", "actor-a").payload
            self.assertEqual(state["current"]["sheet"]["vitals"]["magic_points"], 6)

    def test_ordinary_movement_uses_the_base_proposal_without_a_skill(self):
        self.start()
        move = {"action": "前往旁边的地点", "reply": "你来到另一处地点。"}
        event = {"kind": "observation", "text": "调查员走到旁边。", "evidence": ["quote"]}
        harness = self.harness([call("propose_turn", {**move, "events": [{**event, "move_to": "missing"}]}, "invalid"),
                                call("propose_turn", {**move, "events": [{**event, "move_to": "loc_y"}]}, "valid")])
        result = harness.reviewed_director.run(self.execution)
        self.assertEqual(result.status, "completed")
        self.assertNotIn("prepare_npc_move", self.model.tools[0])
        self.assertIn("move_location_not_established", self.model.requests[1][-1]["content"])
        with self.db.work() as work:
            state = work.states.get("room-a", "character", "actor-a").payload
            self.assertEqual(state["current"]["location_id"], "loc_y")

    def test_single_settlement_merges_arrival_observation_and_location_for_review(self):
        self.start()
        observation = {"text": "调查员抵达并看见两处周边细节。", "evidence": ["quote"]}
        details = {"action": "前往并查看周边", "observation": observation,
                   "move_to": "loc_y", "move_evidence": ["quote"]}
        payload = {"settlement": details, "reply": "你到了，看到了周边的两处细节。"}
        harness = self.harness([
            call("propose_turn", {**payload, "settlement": {**details, "observation": [observation, observation]}},
                 "invalid-observations"),
            call("propose_turn", payload, "single-settlement"),
        ], version=20)
        result = harness.reviewed_director.run(self.execution)
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.reviewer.calls, 1)
        schema = self.model.tools[0]["propose_turn"]["parameters"]
        self.assertEqual(schema["required"], ["settlement", "reply"])
        text = self.reviewer.requests[0][1]["content"]
        group = text.split("## 导演拟结算步骤\n", 1)[1].split("\n\n## 导演拟发正文", 1)[0]
        self.assertEqual(group.count("观察："), 1)
        self.assertIn("F1｜前往并查看周边｜依据 quote", group)
        self.assertIn("位置变更：", group)
        self.assertNotIn("F1.2", group)
        with self.db.work() as work:
            state = work.states.get("room-a", "character", "actor-a").payload
            self.assertEqual(state["current"]["location_id"], "loc_y")
            events = [e for e in work.events.list("room-a") if e.payload.get("record_type") == "occurrence"]
            self.assertEqual(len(events), 1)

    def test_single_settlement_can_record_an_npc_statement_without_an_observation(self):
        self.start()
        payload = {"settlement": {"action": "听取委托", "operations": [
            {"kind": "npc_statement", "text": "委托人说明来意。", "evidence": ["quote"]}]},
            "reply": "委托人开口解释了来意。"}
        harness = self.harness([call("propose_turn", payload)], version=20)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        text = self.reviewer.requests[0][1]["content"]
        self.assertIn("人物说法：委托人说明来意。", text)
        self.assertNotIn("观察：", text)

    def test_shared_settlement_offers_one_evidence_list_for_observation_move_and_npc_statement(self):
        self.start()
        details = {"action": "前往并查看周边", "observation": "调查员抵达并看见窗外有光。",
                   "move_to": "loc_y", "operations": [{"kind": "npc_statement", "text": "对方请调查员在此等候。"}]}
        payload = {"settlement": details, "reply": "你看见窗外有光，对方请你在这里等候。", "evidence": ["quote"]}
        harness = self.harness([
            call("propose_turn", {**payload, "evidence": ["other-release-quote"]}, "unread"),
            call("propose_turn", {**payload, "reply_from": ["e1"]}, "old-shape"),
            call("propose_turn", payload, "shared"),
        ], version=21)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(self.reviewer.calls, 1)
        self.assertIn("evidence_reference_not_read_or_ambiguous", self.model.requests[1][-1]["content"])
        self.assertIn("invalid_tool_arguments", self.model.requests[2][-1]["content"])
        schema = self.model.tools[0]["propose_turn"]["parameters"]
        self.assertEqual(set(schema["properties"]), {"settlement", "reply", "evidence"})
        self.assertEqual(schema["required"], ["settlement", "reply"])
        self.assertFalse({"evidence", "move_evidence"} & set(schema["$defs"]["SharedTurnSettlement"]["properties"]))
        self.assertNotIn("evidence", schema["$defs"]["SharedSettlementFact"]["properties"])
        text = self.reviewer.requests[0][1]["content"]
        materials, candidate = text.split("## 导演拟结算步骤\n", 1)
        self.assertEqual(materials.count("[quote] 同版原文摘录"), 1)
        self.assertIn("F1｜前往并查看周边\n观察：", candidate)
        self.assertIn("位置变更：", candidate)
        self.assertIn("人物说法：对方请调查员在此等候。", candidate)
        self.assertIn("P1 受众", candidate)
        self.assertNotIn("依据", candidate)
        with self.db.work() as work:
            state = work.states.get("room-a", "character", "actor-a").payload
            self.assertEqual(state["current"]["location_id"], "loc_y")
            events = [e for e in work.events.list("room-a") if e.payload.get("record_type") == "occurrence"]
            self.assertEqual(len(events), 2)

    def test_shared_evidence_reaches_review_with_text_only_reply(self):
        self.start()
        payload = {"settlement": {"action": "回答询问"}, "reply": "先在这里留意四周。", "evidence": ["quote"]}
        harness = self.harness([call("propose_turn", payload)], version=21)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        text = self.reviewer.requests[0][1]["content"]
        self.assertIn("[quote] 同版原文摘录", text)
        self.assertIn("本轮无拟结算操作。", text)
        self.assertIn(payload["reply"], text)

    def test_current_director_renders_one_feedback_note_for_the_full_proposal(self):
        self.start()
        payload = {"settlement": {"action": "查看周边", "observation": "窗外有光。"},
                   "reply": "你看到窗外有光。", "evidence": ["quote"]}
        corrected = {**payload, "reply": "窗外泛起微光。"}
        harness = self.harness([call("propose_turn", payload), call("propose_turn", corrected, "corrected")],
                               review=("revise", "approve"), version=21)
        completed = harness.reviewed_director.run(self.execution)

        self.assertEqual(completed.status, "completed")
        self.assertEqual(self.reviewer.calls, 2)
        note = "根据已有来源修订完整提案。"
        director_notice = self.model.requests[1][-1]["content"]
        self.assertIn("独立审阅退回本轮候选", director_notice)
        self.assertEqual(director_notice.count(note), 1)
        self.assertNotIn("修订方向：", director_notice)
        self.assertEqual(self.reviewer.requests[1][-2]["content"].count(note), 1)

    def test_shared_rule_result_uses_only_its_own_executed_check(self):
        operation = {"kind": "rule_result", "text": "调查员已完成检定。"}
        evidence = ({"kind": "source_excerpt", "id": "quote"}, {"kind": "check_result", "id": "roll-first"})
        first, second = SimpleNamespace(check_id="roll-first"), SimpleNamespace(check_id="roll-second")

        def expand(checks, **fields):
            request = SubmitSharedSettlement.model_validate({"settlement": {"action": "处理检定",
                "operations": [{**operation, **fields}]}, "reply": "检定已完成。"})
            return _expand_shared_settlement(request, evidence, checks).events[0].evidence

        self.assertEqual(expand((first,)), ("quote", "roll-first"))
        self.assertEqual(expand((first, second), check_id="roll-second"), ("quote", "roll-second"))
        with self.assertRaisesRegex(ActionRejected, "choose_executed_check_for_rule_result"):
            expand((first, second))
        with self.assertRaisesRegex(ActionRejected, "choose_executed_check_for_rule_result"):
            expand((first, second), check_id="other-turn-roll")

    def test_skill_action_keeps_wire_tools_fixed_and_applies_time_after_review(self):
        self.start()
        time = {"minutes": 5, "source_event": "e1"}
        request = {"action": "prepare_time_advance", "arguments": time}
        harness = self.harness([
            batch(("load_skill", {"name": "scene-state"}), ("run_skill_action", request)),
            call("prepare_time_advance", time, "direct"),
            call("run_skill_action", {"action": request["action"], "arguments": {"minutes": 5, "evidence": ["quote"]}}, "invalid"),
            call("run_skill_action", request, "stage"), Submit("你在入口等了五分钟。"),
        ], version=11)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(len(self.model.tools[0]), 9)
        self.assertEqual(len({json.dumps(tools) for tools in self.model.tools}), 1)
        self.assertNotIn("prepare_time_advance", self.model.tools[0])
        self.assertIn("skill_action_unavailable_load_skill_first", self.model.requests[1][-1]["content"])
        self.assertIn("tool_not_available_in_this_request", self.model.requests[2][-1]["content"])
        self.assertIn("invalid_tool_arguments", self.model.requests[3][-1]["content"])
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a", "world", "current").payload["elapsed_minutes"], 5)

    def test_v12_waiting_only_writes_game_time_when_the_proposal_requests_it(self):
        for tracked in (False, True):
            with self.subTest(tracked=tracked):
                self.start()
                advance = {"action": "prepare_time_advance",
                           "arguments": {"minutes": 5, "source_event": "e1"}}
                replies = [call("load_skill", {"name": "scene-state"}, "skill"),
                           call("run_skill_action", advance, "advance")] if tracked else []
                harness = self.harness([*replies, Submit("你在入口等了五分钟。")], version=12)
                self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
                self.assertEqual(len(self.model.tools[0]), 10)
                with self.db.work() as work:
                    world = work.states.get("room-a", "world", "current")
                    self.assertEqual(world.payload["elapsed_minutes"], 5 if tracked else 0)

    def test_v15_separates_prompt_catalog_and_action_details(self):
        self.start()
        harness = self.harness([
            call("skill", {"name": "scene-state"}, "skill"),
            call("run_action", {"action": "prepare_time_advance",
                                "arguments": {"minutes": 5, "source_event": "e1"}}, "advance"),
            Submit("你在入口等了五分钟。"),
        ], version=15)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        system, scene, reminder = self.model.requests[0]
        self.assertEqual([system["role"], scene["role"], reminder["role"]], ["system", "user", "user"])
        self.assertIn("已确认阶段", system["content"])
        self.assertIn("JSON", system["content"])
        for detail in ("<available_skills>", "document", "reply_from", "run_action", "e1"):
            self.assertNotIn(detail, system["content"])
        self.assertIn("runtime_confirmed", json.loads(scene["content"]))
        self.assertTrue(reminder["content"].startswith("<system-reminder>\n"))
        self.assertIn("<available_skills>", reminder["content"])
        self.assertIn("用 skill 传准确名称", reminder["content"])
        self.assertNotIn("<skill_instructions>", reminder["content"])
        loaded = json.loads(self.model.requests[1][-1]["content"])["result"]["content"]
        self.assertIn('<skill_content name="scene-state">', loaded)
        self.assertIn("document 和 text", self.model.tools[0]["find_scenario"]["description"])
        self.assertIn("e1、e2", self.model.tools[0]["propose_turn"]["description"])
        self.assertTrue(all(tools == self.model.tools[0] for tools in self.model.tools))
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a", "world", "current").payload["elapsed_minutes"], 5)

    def test_ordered_input_keeps_stable_skill_catalog_before_scene_and_player(self):
        for version in (16, 17):
            with self.subTest(version=version):
                self.start()
                harness = self.harness([Submit()], version=version)
                self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
                first = self.model.requests[0]
                self.assertEqual([message["role"] for message in first], ["system", "user"])
                scene = first[1]["content"]
                catalog = scene.index("<available_skills>")
                snapshot = scene.index("## 当前场景资料" if version == 16 else "## 当前状态快照")
                player = scene.index("## 玩家本轮原话")
                self.assertLess(catalog, snapshot)
                self.assertLess(snapshot, player)
                self.assertNotIn("<skill_instructions>", scene)
                self.assertTrue(scene.split("## 玩家本轮原话\n")[1].strip())

    def test_v17_revision_notice_keeps_rejected_text_out_of_the_current_snapshot(self):
        self.start()
        harness = self.harness([Submit("旧稿中的观察。"), Submit("改稿中的观察。")],
                               version=17, review=("revise", "approve"))
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        _, scene, notice = self.model.requests[1]
        self.assertIn("## 当前状态快照", scene["content"])
        self.assertNotIn("旧稿中的观察", scene["content"])
        self.assertIn("## 独立审阅退回本轮候选", notice["content"])
        self.assertIn("旧稿中的观察", notice["content"])
        self.assertEqual(self.reviewer.calls, 2)

    def test_fixed_skill_loader_reads_links_and_checks_room_action_availability(self):
        self.start()
        reference = {"name": "critical-progress-check", "ref": "references/repeated-encounters.md"}
        harness = self.harness([
            call("load_skill", reference, "before"),
            batch(("load_skill", {"name": reference["name"]}), ("load_skill", {"name": "transactions"})),
            call("load_skill", reference, "reference"),
            call("run_skill_action", {"action": "prepare_payment", "arguments": {}}, "disabled"),
            call("propose_turn", {"action": "继续观察", "reply": "你留意四周。"}, "finish"),
        ], version=11)
        self.assertEqual(harness.reviewed_director.run(self.execution).status, "completed")
        self.assertIn("skill_reference_not_available", self.model.requests[1][-1]["content"])
        result = json.loads(self.model.requests[2][-1]["content"])["result"]
        self.assertEqual(result["available_actions"], ["prepare_item_transfer"])
        self.assertIn("text", json.loads(self.model.requests[3][-1]["content"])["result"])
        self.assertIn("skill_action_unavailable_load_skill_first", self.model.requests[4][-1]["content"])
