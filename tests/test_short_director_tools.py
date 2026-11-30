"""Compact tool protocol uses the same durable checks and reviewed settlement."""

import json
import unittest

from evals.investigation_orders.runner import registry, run_journey
from src_test.domain.game.director import DirectorLimits, DirectorProtocolError
from src_test.domain.game.turns import ConfirmationReply
from src_test.service.check_service import CheckService
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.input_sections import director_input
from src_test.service.harness.event_references import event_reference_aliases, project_event_references, resolve_event_references
from src_test.service.job_service import JobExecution, JobService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.director_fixtures import ScriptedDirectorModel, seed_director
from tests.fakes_runtime import MemoryDatabase
from tests.review_fixtures import review_reply
from tests.test_director_actions import call
from tests.test_investigation_orders import settings


def event(*refs):
    return {"kind":"npc_statement","text":"守墓人简短答复。","evidence":list(refs)}


class ShortDirectorTests(unittest.TestCase):
    def test_event_aliases_extend_collisions_and_preserve_existing_refs(self):
        first = "occurrence-" + "a" * 12 + "1" * 52
        second = "occurrence-" + "a" * 12 + "2" * 52
        short = first[:23]
        original = event_reference_aliases([first])
        aliases = event_reference_aliases([first, second, first])
        self.assertEqual(original, {short: first})
        self.assertEqual(aliases[short], first)
        self.assertEqual(aliases[second[:27]], second)
        self.assertEqual(resolve_event_references({"ref": short, "evidence": [second[:27]]}, aliases),
                         {"ref": first, "evidence": [second]})
        self.assertEqual(resolve_event_references("occurrence/" + short, aliases), "occurrence/" + first)
        source = {"untrusted_player_input": first, "original_material_not_history": [first],
                  "references": [first, second]}
        projected = project_event_references(source, aliases)
        self.assertEqual(projected["untrusted_player_input"], first)
        self.assertEqual(projected["original_material_not_history"], [first])
        self.assertEqual(projected["references"], [short, second[:27]])

    def setUp(self):
        self.db = MemoryDatabase()
        self.owner,self.player,self.other,self.execution = seed_director(self.db)
        self.rng = SequenceRandom(3,3)
        self.actions = DirectorActions(self.db.work, checks=CheckService(self.db.work, random_below=self.rng))

    def run_model(self, replies, version=5, *, limits=None, **mounts):
        model = ScriptedDirectorModel(replies, database=self.db)
        offered = []
        original = model.respond
        def respond(messages, tools):
            offered.append(tuple(tool["name"] for tool in tools))
            return original(messages, tools)
        model.respond = respond
        runner = DirectorRunner(self.db.work, model, actions=self.actions, limits=limits, enable_progress_skill=True,
                                semantic_view=True, semantic_version=version,
                                **mounts)
        return runner.run(self.execution), model, offered

    def resume(self, decision):
        with self.db.work() as work:
            turn = work.turns.get("room-a", self.execution.claim.turn_id)
        TurnService(self.db.work).respond(self.player,"room-a",turn.turn_id,
            ConfirmationReply(request_id=turn.pending_request_id,expected_state_version=2,decision=decision))
        jobs = JobService(self.db.work)
        self.execution = JobExecution(jobs,jobs.claim("room-a",self.execution.claim.job_id,worker_id="resume",ttl_seconds=900))

    def test_room_prompt_lists_scoped_materials_before_player_input(self):
        packet = {"scenario_guide_not_history": "当前阶段：自由调查。",
                  "original_material_not_history": ["可引用摘录 [cemetery]\n公墓原文"],
                  "runtime_confirmed": "调查员在公墓入口。",
                  "references": {"directory": ["守墓人 · 实体引用 npc_jefferson"]},
                  "room_material_directory": {"linked": ["[tombstone] 特定墓碑旁｜查碑旁与附近。"],
                                              "destinations": ["[library] 图书馆"]},
                  "untrusted_player_input": "我问守墓人关于这块墓碑的事。"}
        text = director_input(packet, None, semantic=True)
        material = text.split("## 本轮可查剧本材料\n", 1)[1].split("\n\n## 玩家本轮原话", 1)[0]
        self.assertIn("read_scenario", material)
        self.assertIn("[tombstone] 特定墓碑旁", material)
        self.assertIn("公开目的地（准备换场时查阅）\n[library] 图书馆", material)
        self.assertNotIn("[cemetery]", material)
        self.assertIn("## 本轮可查的状态和事件\n守墓人", text)

    def test_confirmed_check_resumes_using_only_program_reference(self):
        plan = {"goal":"确定是否成功搬动物件","attribute":"strength","confirm":True}
        paused,_,_ = self.run_model([call("check",plan)])
        self.assertEqual(paused.status,"waiting_input")
        ref = next(iter(paused.action_bindings))
        self.resume("confirm")
        record,model,offered = self.run_model([
            call("check",{"ref":ref},"resolve"),
            call("propose_turn",{"action":"尝试搬动物件","reply":"你试着搬动它。","events":[event("quote")]},"submit")],
            limits=DirectorLimits(max_revisions=4))
        self.assertEqual((record.status,record.reserved_calls,self.rng.calls),("draft_ready",3,2))
        self.assertEqual(record.profile,paused.profile)
        self.assertEqual(len(record.staged_proposal.check_ids),1)
        self.assertEqual(json.loads(model.requests[0][1]["content"])["references"]["confirmed_checks"],[ref])
        self.assertEqual(len(offered[0]),8)

    def test_unmounted_knowledge_tool_is_absent_and_rejected(self):
        result, model, offered = self.run_model([
            call("runtime_knowledge", {}, "unmounted"),
            call("propose_turn", {"settlement": {"action": "结束交谈"}, "reply": "你暂且停下。"}, "reply"),
        ], version=21, mount_runtime_knowledge=False)
        self.assertEqual(result.status, "draft_ready")
        self.assertEqual(offered[0], offered[1])
        self.assertNotIn("runtime_knowledge", offered[0])
        self.assertIn("tool_not_available_in_this_request", model.requests[1][-1]["content"])

    def test_pending_check_recovers_its_original_tool_profile(self):
        for mounted in (True, False):
            with self.subTest(mounted=mounted):
                self.setUp()
                paused, _, offered = self.run_model([
                    call("check", {"goal": "尝试搬动物件", "attribute": "strength"}),
                ], version=21, mount_runtime_knowledge=mounted)
                self.assertEqual(paused.status, "waiting_input")
                self.assertEqual("runtime_knowledge" in offered[0], mounted)
                self.resume("cancel")
                result, _, resumed = self.run_model([
                    call("propose_turn", {"settlement": {"action": "暂缓行动"}, "reply": "你暂且停下。"}),
                ], version=21, mount_runtime_knowledge=not mounted)
                self.assertEqual(result.status, "draft_ready")
                self.assertEqual(result.profile, paused.profile)
                self.assertEqual("runtime_knowledge" in resumed[0], mounted)

    def test_playtest_value_is_direct_and_disabled_skills_cannot_load(self):
        result, model, offered = self.run_model([
            call("read_investigator_value", {"kind": "attribute", "key": "strength"}, "value"),
            call("read_investigator_value", {"kind": "attribute", "key": "strength", "minimum": 50}, "threshold"),
            call("skill", {"name": "investigator-value"}, "old-value-skill"),
            call("skill", {"name": "memory"}, "memory"),
            call("skill", {"name": "knowledge-sharing"}, "sharing"),
            call("propose_turn", {"settlement": {"action": "查单项数值"}, "reply": "已查阅力量。"}, "reply"),
        ], version=21, mount_runtime_knowledge=False, mount_memory=False, mount_knowledge_sharing=False,
           direct_investigator_value=True)
        self.assertEqual(result.status, "draft_ready")
        self.assertTrue(all(tools == offered[0] for tools in offered))
        self.assertIn("read_investigator_value", offered[0])
        self.assertTrue({"runtime_knowledge", "run_script"}.isdisjoint(offered[0]))
        catalog = model.requests[0][1]["content"].split("<available_skills>", 1)[1].split("</available_skills>", 1)[0]
        for name in ("investigator-value", "memory", "knowledge-sharing"):
            self.assertNotIn(f"- {name}：", catalog)
        self.assertRegex(json.loads(model.requests[1][-1]["content"])["result"]["text"], r"strength 为 \d+。")
        self.assertEqual(json.loads(model.requests[2][-1]["content"])["result"]["text"], "当前调查员的 strength 达到 50。")
        for request in model.requests[3:6]:
            self.assertEqual(json.loads(request[-1]["content"])["code"], "skill_unavailable_in_this_room")

    def test_playtest_pending_check_keeps_its_value_entry_point(self):
        paused, _, _ = self.run_model([
            call("check", {"goal": "尝试搬动物件", "attribute": "strength"}),
        ], version=21, mount_runtime_knowledge=False, mount_memory=False, mount_knowledge_sharing=False,
           direct_investigator_value=True)
        self.assertEqual(paused.status, "waiting_input")
        self.assertEqual(self.rng.calls, 0)
        self.resume("confirm")
        result, model, offered = self.run_model([
            call("propose_turn", {"settlement": {"action": "尝试搬动物件", "operations": [
                {"kind": "rule_result", "text": "力量检定成功，你搬动了物件。"},
            ]}, "reply": "力量检定掷出 33，你成功搬动了物件。"}),
        ], version=21)
        self.assertEqual(result.status, "draft_ready")
        self.assertEqual(result.profile, paused.profile)
        self.assertEqual((self.rng.calls, len(result.staged_proposal.check_ids)), (2, 1))
        self.assertIn("read_investigator_value", offered[0])
        self.assertNotIn("run_script", offered[0])
        self.assertNotIn("- investigator-value：", model.requests[0][1]["content"])

    def test_brief_director_reopens_a_v21_confirmation_with_the_pinned_schema(self):
        paused, _, _ = self.run_model([
            call("check", {"goal": "尝试搬动物件", "attribute": "strength"}),
        ], version=21, direct_investigator_value=True)
        self.assertEqual(paused.status, "waiting_input")
        self.resume("cancel")
        result, _, _ = self.run_model([
            call("propose_turn", {"settlement": {"action": "暂且停下"}, "reply": "你暂且停下。"}),
        ], version=22, direct_investigator_value=True)
        self.assertEqual(result.status, "draft_ready")
        self.assertEqual(result.profile, paused.profile)
        self.assertIsNone(result.staged_proposal.fact_summary)

    def test_short_reference_runner_recovers_a_v22_pending_turn(self):
        paused, _, _ = self.run_model([
            call("check", {"goal": "尝试搬动物件", "attribute": "strength"}),
        ], version=22)
        self.assertEqual(paused.status, "waiting_input")
        self.resume("cancel")
        result, _, _ = self.run_model([
            call("propose_turn", {"settlement": {"facts": "调查员取消搬动，停在原处。"}, "reply": "你暂且停下。"}),
        ], version=23)
        self.assertEqual(result.status, "draft_ready")
        self.assertEqual(result.profile, paused.profile)

    def test_cancelled_check_cannot_be_reused_with_another_plan(self):
        goal = "判断守墓人是否愿意多聊"
        paused,_,_ = self.run_model([call("check",{"goal":goal,"attribute":"strength","confirm":True})])
        self.resume("cancel")
        record,model,_ = self.run_model([
            call("check",{"goal":goal,"skill":"skill_001"},"changed"),
            call("check",{"ref":next(iter(paused.action_bindings))},"resume-cancelled"),
            call("check",{"goal":"换一种说法描述相同检定","attribute":"strength","confirm":True},"same-plan"),
            call("propose_turn",{"action":"结束交谈","reply":"你暂且停下。"},"reply")])
        self.assertEqual((record.status,self.rng.calls),("draft_ready",0))
        self.assertIn("action_key_already_bound_to_other_input",model.requests[1][-1]["content"])
        self.assertIn("rejected",model.requests[2][-1]["content"])
        self.assertIn("check_plan_cancelled_this_turn",model.requests[3][-1]["content"])
        self.assertEqual(record.staged_proposal.disclosures[0].context_basis,"current_turn")

    def test_skill_tools_only_appear_after_load_and_are_bound_to_attempt(self):
        record,model,offered = self.run_model([
            call("read_investigator_value",{"kind":"attribute","key":"strength"},"blocked"),
            call("load_skill",{"name":"investigator_value"},"load"),
            call("read_investigator_value",{"kind":"attribute","key":"strength","minimum":50},"threshold"),
            call("propose_turn",{"action":"查门槛","reply":"达到要求。"},"reply")])
        self.assertEqual(record.status,"draft_ready")
        self.assertNotIn("read_investigator_value",offered[0])
        self.assertIn("tool_not_available_in_this_request",model.requests[1][-1]["content"])
        self.assertIn("read_investigator_value",offered[2])
        self.assertIn("达到 50",model.requests[3][-1]["content"])

    def test_workflow_skill_discloses_trigger_then_instructions_and_separate_tools(self):
        from src_test.service.harness.director_skills import WORKFLOW_SKILLS

        record, model, offered = self.run_model([
            call("load_skill", {"name": "combat_sanity"}, "unavailable"),
            call("load_skill", {"name": "critical_progress_check"}, "load"),
            call("propose_turn", {"action": "继续观察", "reply": "你继续观察。"}, "reply"),
        ], version=8)
        description, instructions = WORKFLOW_SKILLS["critical_progress_check"]
        packet = json.loads(model.requests[0][1]["content"])
        self.assertEqual(record.status, "draft_ready")
        self.assertIn(f"critical_progress_check｜{description}", packet["references"]["skills"])
        self.assertNotIn(instructions.splitlines()[0], model.requests[0][1]["content"])
        self.assertIn("skill_unavailable_in_this_room", model.requests[1][-1]["content"])
        self.assertNotIn("combat_check", offered[1])
        self.assertNotIn("prepare_progress", offered[1])
        self.assertIn("prepare_progress", offered[2])
        self.assertEqual(json.loads(model.requests[2][-1]["content"])["result"], {"instructions": instructions})

    def test_packaged_skill_reference_requires_activation_and_explicit_link(self):
        from src_test.service.harness.skill_packages import load_skill_packages

        skill = "critical-progress-check"
        ref = "references/repeated-encounters.md"
        request = {"name": skill, "ref": ref}
        record, model, offered = self.run_model([
            call("read_skill_reference", request, "before"),
            call("load_skill", {"name": skill}, "load"),
            call("read_skill_reference", {"name": "resources", "ref": "references/transaction-and-disclosure.md"}, "other"),
            call("read_skill_reference", {"name": skill, "ref": "../SKILL.md"}, "outside"),
            call("read_skill_reference", request, "read"),
            call("propose_turn", {"action": "继续观察", "reply": "你继续观察。"}, "reply"),
        ], version=9)
        package = load_skill_packages()["critical_progress_check"]
        initial = json.loads(model.requests[0][1]["content"])
        self.assertEqual(record.status, "draft_ready")
        self.assertIn(f"{skill}｜{package['description']}", initial["references"]["skills"])
        self.assertNotIn(ref, model.requests[0][1]["content"])
        self.assertNotIn("read_skill_reference", offered[0])
        self.assertIn("tool_not_available_in_this_request", model.requests[1][-1]["content"])
        self.assertIn("read_skill_reference", offered[2])
        self.assertEqual(json.loads(model.requests[2][-1]["content"])["result"], {"instructions": package["instructions"]})
        self.assertIn("skill_reference_not_available", model.requests[3][-1]["content"])
        self.assertIn("skill_reference_not_available", model.requests[4][-1]["content"])
        self.assertEqual(json.loads(model.requests[5][-1]["content"])["result"], {"text": package["references"][ref]})

    def test_packaged_workflow_can_be_discovered_without_associated_tools(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch

        from src_test.service.harness.context_manager import ContextManager
        from src_test.service.harness.short_tools import LoadPackagedSkill, TurnTools
        from src_test.service.harness.skill_packages import load_skill_packages

        with TemporaryDirectory() as root:
            directory = Path(root) / "recap-guidance"
            directory.mkdir()
            (directory / "SKILL.md").write_text(
                "---\nname: recap-guidance\ndescription: Summarize an established fact.\n---\nUse the current facts.",
                encoding="utf-8",
            )
            with patch("src_test.service.harness.skill_packages.SKILL_ROOT", Path(root)):
                packages = load_skill_packages()
        frame = SimpleNamespace(data={"runtime_confirmed": {}})
        scope = TurnTools(frame, ContextManager, None, material=True, confirm=True, workflow=True, packages=packages)
        self.assertEqual(scope.skill_index(), ["recap-guidance｜Summarize an established fact."])
        previous = scope.active.copy()
        self.assertEqual(scope.load(LoadPackagedSkill(name="recap-guidance")), {"instructions": "Use the current facts."})
        self.assertEqual(scope.active, previous)

    def test_search_does_not_grant_evidence_and_terminal_proposal_uses_exposure(self):
        self.db = MemoryDatabase()
        self.owner,self.player,self.other,self.execution = seed_director(self.db, actual=True)
        self.actions = DirectorActions(self.db.work)
        record,model,_ = self.run_model([
            call("find_scenario",{"collection":"excerpts","document":"src_guardian"},"index"),
            call("propose_turn",{"action":"回应","reply":"你听见一声答复。","events":[event("ex_talk")]},"unread"),
            call("read_scenario",{"ref":"ex_talk"},"quote"),
            call("propose_turn",{"action":"回应","reply":"你听见一声答复。","events":[event("ex_talk")]},"valid")])
        self.assertEqual(record.status,"draft_ready")
        self.assertIn("ex_talk",model.requests[1][-1]["content"])
        self.assertIn("evidence_reference_not_read_or_ambiguous",model.requests[2][-1]["content"])
        self.assertEqual(record.staged_proposal.steps[0].value.evidence[0].id,"ex_talk")
        self.assertEqual(record.staged_proposal.disclosures[0].source_event_ids,
                         (record.staged_proposal.steps[0].value.event_id,))

    def test_original_range_only_exposes_complete_bound_excerpts(self):
        self.db = MemoryDatabase()
        self.owner,self.player,self.other,self.execution = seed_director(self.db, actual=True)
        self.actions = DirectorActions(self.db.work)
        record,model,_ = self.run_model([
            call("read_scenario",{"ref":"src_guardian","limit":25},"short"),
            call("read_scenario",{"ref":"src_guardian","limit":6000},"full"),
            call("propose_turn",{"action":"交谈","reply":"你听见答复。","events":[event("ex_talk")]},"submit")])
        self.assertEqual(record.status,"draft_ready")
        self.assertEqual(json.loads(model.requests[1][-1]["content"])["result"]["evidence"],[])
        self.assertIn("ex_talk",json.loads(model.requests[2][-1]["content"])["result"]["evidence"])
        self.assertNotIn("src_guardian",record.exposure.source_excerpt_ids)

    def test_prepared_progress_uses_prior_event_and_stays_uncommitted(self):
        class Submit:
            def for_messages(self, messages):
                ref = json.loads(messages[-1]["content"])["result"]["ref"]
                return call("propose_turn",{"action":"调查记录","reply":"你看到这条痕迹。",
                    "events":[event("quote"),ref]},"submit")
        record,_,_ = self.run_model([
            call("load_skill",{"name":"critical_progress_check"},"skill"),
            call("read_scenario",{"ref":"phase_b"},"read"),
            call("prepare_progress",{"phase":"phase_b","reason":"已取得新事实","evidence":["e1"]},"progress"),
            Submit()])
        self.assertEqual(record.status,"draft_ready")
        self.assertEqual(record.draft.assessment.suggested_phase_id,"phase_b")
        occurrence,revision = record.staged_proposal.steps
        self.assertEqual(revision.value.evidence[0].id,occurrence.value.event_id)
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a","progress","current").payload["confirmed_phase_id"],"phase_a")

    def test_old_waiting_turn_keeps_its_profile(self):
        paused,_,_ = self.run_model([call("request_check_confirmation",{"action_key":"old",
            "plan":{"kind":"dice","expression":"1d6"}})], version=4)
        self.resume("cancel")
        result,_,offered = self.run_model([call("propose_reply",{"text":"你停了下来。"},"legacy"),
            {"content":json.dumps({"assessment":{"confirmed_phase_id":"phase_a","current_step_summary":"停下",
                "assessment":"continue_current","explanation":"不推进。"},
                "proposal":{"action":{"kind":"custom","approach":"停下"},"proposed_disclosure":"停下"}})}],
            limits=DirectorLimits(max_revisions=4))
        self.assertEqual(result.profile,paused.profile)
        self.assertEqual(result.status,"draft_ready")
        self.assertIn("propose_reply",offered[0])

    def test_new_director_restores_v5_waiting_turn_with_original_wire_format(self):
        paused, _, _ = self.run_model([call("check", {"goal":"测试检定确认", "dice":"1d6", "confirm":True})])
        self.resume("cancel")
        result, model, _ = self.run_model([
            call("propose_turn", {"action":"停下", "reply":"你停下来。"})
        ], version=6, limits=DirectorLimits(max_revisions=4))
        self.assertEqual((result.status, result.profile), ("draft_ready", paused.profile))
        opening = json.loads(model.requests[0][1]["content"])
        self.assertIn("character_id", opening["references"])
        self.assertIsInstance(opening["original_material_not_history"][0], dict)

    def test_material_view_separates_directory_from_read_evidence(self):
        self.db = MemoryDatabase()
        self.owner,self.player,self.other,self.execution = seed_director(self.db, actual=True)
        self.actions = DirectorActions(self.db.work)
        with self.db.work() as work:
            work.states.put("room-a", "npc", "guardian", {
                "name":"梅洛迪亚斯·杰弗逊", "definition_id":"npc_jefferson", "location_id":"location_cemetery",
                "keeper_notes":["保留主持备注。"],
            })
            work.commit()
        record, model, _ = self.run_model([
            call("find_scenario", {"collection":"excerpts", "text":"杰弗逊"}, "directory"),
            call("find_scenario", {"document":"src_guardian", "text":"杰弗逊"}, "search"),
            call("read_scenario", {"ref":"src_guardian", "limit":25}, "small"),
            call("read_scenario", {"ref":"src_guardian", "limit":6000}, "whole"),
            call("read_record", {"ref":"npc/guardian"}, "npc"),
            call("propose_turn", {"action":"交谈", "reply":"你听见答复。", "events":[event("ex_talk")]}, "finish"),
        ], version=6)
        self.assertEqual(record.status, "draft_ready")
        opening = json.loads(model.requests[0][1]["content"])
        self.assertNotIn("character_id", opening["references"])
        self.assertIn("可引用摘录", opening["original_material_not_history"][0])
        self.assertNotIn("src_guardian", "\n".join(opening["original_material_not_history"]))
        directory, search, small, whole, npc = [json.loads(request[-1]["content"])["result"]
                                                for request in model.requests[1:]]
        self.assertIn("目录没有匹配", directory["note"])
        self.assertIn("src_guardian", directory["documents_to_search"])
        self.assertTrue(search["matches"])
        self.assertNotIn("evidence", search)
        self.assertEqual(small["evidence"], [])
        self.assertEqual(small["next_start"], 25)
        self.assertIn("ex_talk", whole["evidence"])
        self.assertNotIn("document_id", whole)
        self.assertNotIn("next_start", whole)
        self.assertNotIn("src_guardian", record.exposure.source_excerpt_ids)
        self.assertIn("杰弗逊", npc["text"])
        self.assertIn("保留主持备注", npc["text"])
        self.assertNotIn("value", npc)

    def test_material_view_returns_compact_check_results(self):
        record, model, _ = self.run_model([
            call("check", {"goal":"确认是否能搬动物件", "attribute":"strength", "difficulty":"hard"}, "roll"),
            call("propose_turn", {"action":"搬动", "reply":"你试着搬动。", "events":[event("quote")]}, "submit"),
        ], version=6)
        self.assertEqual(record.status, "draft_ready")
        result = json.loads(model.requests[1][-1]["content"])["result"]
        self.assertEqual(result["roll"], 33)
        self.assertEqual((result["passed"], result["level"]), (False, "regular"))
        self.assertNotIn("character_id", result)
        self.assertEqual(result["check_id"], record.staged_proposal.check_ids[0])

    def test_formal_harness_submits_to_independent_review_in_one_director_call(self):
        db = MemoryDatabase()
        case = {**registry()["trajectories"][1], "actions":["question"]}
        def models(fixture, trajectory):
            return (ScriptedDirectorModel([call("propose_turn",{"action":"向园艺工打招呼","reply":"他挥手致意。",
                        "events":[event("ex_arrival")]})],database=db),
                    ScriptedDirectorModel([review_reply(source="ex_arrival")],database=db),
                    ScriptedDirectorModel([]),ScriptedDirectorModel([]))
        result = run_journey(db.work,settings(),case,models)
        self.assertEqual(result["steps"][0]["test_client_consumed"],1)

    def test_formal_round_can_use_four_combined_format_and_semantic_revisions(self):
        db, evidence = MemoryDatabase(), {}
        case = {**registry()["trajectories"][1], "actions":["question"]}

        def candidate(version):
            return call("propose_turn", {"action":"向园艺工打招呼","reply":f"测试候选正文 {version}。",
                "events":[event("ex_arrival")]}, f"candidate-{version}")

        def models(fixture, trajectory):
            return (
                ScriptedDirectorModel([candidate(1), DirectorProtocolError("bad tool JSON"), candidate(2),
                    DirectorProtocolError("bad tool JSON"), candidate(3)], database=db),
                ScriptedDirectorModel([review_reply("revise",source="ex_arrival"),
                    review_reply("revise",source="ex_arrival"), review_reply(source="ex_arrival")],database=db),
                ScriptedDirectorModel([]), ScriptedDirectorModel([]),
            )

        result = run_journey(db.work, settings(), case, models,
                             save=lambda name, value: evidence.update({name:value}))
        self.assertEqual(result["steps"][0]["test_client_consumed"], 1)
        state = next(row["payload"] for row in evidence["0_question"]["snapshot_after_ack"]["states"]
                     if row["payload"].get("schema_version") == "director-work-1")
        self.assertEqual(state["profile"]["limits"]["max_revisions"], 4)
        self.assertEqual(state["revisions"], 4)

    def test_new_review_labels_map_to_candidate_and_return_readable_revision(self):
        db = MemoryDatabase()
        case = {**registry()["trajectories"][1], "actions":["question"]}
        revised = json.loads(review_reply("revise", source="ex_arrival")["content"])
        revised["issues"][0].pop("target_path")
        revised["issues"][0]["target"] = "P1.受众"
        revised["evidence"] = revised["issues"][0]["evidence"] = ["ex_arrival"]
        approved = {"verdict":"approve", "summary":"测试批准", "evidence":["ex_arrival"]}
        missing_hint = {**revised, "issues":[{key:value for key,value in revised["issues"][0].items()
                                              if key != "revision_hint"}]}
        reviewer = ScriptedDirectorModel(
            [{"content":json.dumps(value)} for value in (missing_hint, revised, approved)], database=db)
        director = ScriptedDirectorModel([
            call("propose_turn", {"action":"打招呼", "reply":"初版正文。", "events":[event("ex_arrival")]}),
            call("propose_turn", {"action":"打招呼", "reply":"修订正文。", "events":[event("ex_arrival")]}),
        ], database=db)
        result = run_journey(db.work, settings(), case,
            lambda *_: (director, reviewer, ScriptedDirectorModel([]), ScriptedDirectorModel([])),
            director_semantic_version=6)
        self.assertEqual(result["steps"][0]["test_client_consumed"], 1)
        review = json.loads(reviewer.requests[0][1]["content"])["unapproved_settlement"]
        self.assertIn("F1 人物说法", review["ordered_steps"][0])
        self.assertIn("P1 受众 当前调查员｜依据 F1", review["player_text"][0])
        self.assertIn("初版正文。", review["player_text"][0])
        self.assertIn("review.issue.missing_revision_hint", reviewer.requests[1][-1]["content"])
        revision = json.loads(director.requests[1][-1]["content"])["review_feedback"]
        self.assertTrue(revision["issues"][0].startswith("P1.受众"))
        self.assertNotIn("target_path", str(revision))
        saved = next(row.payload for row in db.data["states"].values()
                     if row.payload.get("schema_version") == "semantic-review-1")
        self.assertEqual(saved["results"][0]["result"]["issues"][0]["target_path"],
                         ["disclosures", "0", "character_ids"])
        self.assertEqual(saved["results"][0]["result"]["evidence"], [{"kind":"source_excerpt", "id":"ex_arrival"}])
