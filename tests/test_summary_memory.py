"""Derived memory invariants, not an evaluation of model summary accuracy."""

from copy import deepcopy
import json
import unittest

from pydantic import ValidationError

from src_test.domain.game.context import ContextBudget
from src_test.domain.game.director import DirectorConflict, DirectorLimits
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.summary import SummaryConflict, SummaryLimits
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_exposure import Exposure
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.summary_context import SummaryContextManager
from src_test.service.harness.summary_memory import SummaryMemory
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from src_test.service.job_service import JobExecution, JobService
from tests.context_fixtures import begin_director, completed_protocol_turn, finish_output
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.fakes_runtime import MemoryDatabase
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms
from tests.test_director_actions import call as tool_call
from src_test.service.settlement_service import SettlementService


class SummaryMemoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            _, self.player, _ = seed_settlement_rooms(work)
            work.commit()
        completed_protocol_turn(self.db.work, self.player)
        self.claim = begin_director(self.db.work, self.player, "room-a")
        self.contexts = SummaryContextManager(self.db.work)
        self.frame = self.contexts.build(self.claim)
        self.sources = self.call("memory_sources").data["items"]

    def call(self, name, **arguments):
        return self.contexts.invoke(self.claim, self.frame.binding, name, arguments)

    def ref(self, kind, id):
        return next(s["reference"] for s in self.sources if s["reference"]["kind"] == kind and s["reference"]["id"] == id)

    def save(self, *refs, note="历史概括只供回查。"):
        return self.call("memory_save", items=[{"note": note, "sources": list(refs)}])

    def snapshot(self):
        return {k: deepcopy(v) for k, v in self.db.data.items() if k != "states"} | {
            "states": {k: deepcopy(v) for k, v in self.db.data["states"].items() if k[1] != "director"}}

    def audience(self, summary_id, audience):
        with self.db.work() as work:
            _, _, reader, history, ledger, _ = self.contexts._load(work, self.claim)
            row = work.states.get("room-a", "director", summary_id)
            return self.contexts.memory.audience_in(work, reader, history, ledger, row, audience)

    def test_sources_preserve_category_audience_and_actual_occurrence_identity(self):
        self.assertEqual(len(self.sources), 4)
        occurrence = next(s for s in self.sources if s["reference"] == self.ref("occurrence", "actual-a"))
        grant = next(s for s in self.sources if s["reference"] == self.ref("knowledge", "other-knowledge"))
        self.assertIsNone(occurrence["character_ids"])
        self.assertEqual(grant["character_ids"], ["actor-b"])
        self.assertEqual(grant["source_event_id"], "actual-a")
        self.assertNotIn("settlement_receipt", json.dumps(self.sources))

    def test_source_pagination_keeps_whole_records_and_validates_cursor(self):
        page = self.call("memory_sources", limit=1).data
        refs = []
        while True:
            refs.extend(s["reference"] for s in page["items"])
            if page["next_cursor"] is None:
                break
            page = self.call("memory_sources", limit=1, after_ref=page["next_cursor"]).data
        self.assertEqual(refs, [s["reference"] for s in self.sources])
        with self.assertRaises(SummaryConflict):
            self.call("memory_sources", after_ref="unknown")

    def test_save_is_private_immutable_and_retry_is_idempotent(self):
        before = self.snapshot()
        first = self.save(self.ref("occurrence", "actual-a"))
        middle = deepcopy(self.db.data)
        second = self.save(self.ref("occurrence", "actual-a"))
        self.assertEqual(first, second)
        self.assertEqual(middle, self.db.data)
        self.assertEqual(before, self.snapshot())

    def test_reconstruct_from_recipe_and_official_sources_with_new_objects(self):
        first = self.save(self.ref("knowledge", "own-knowledge"))
        recreated = SummaryContextManager(self.db.work)
        second = recreated.invoke(self.claim, self.frame.binding, "memory_read", {"summary_id": first.data["summary_id"]})
        self.assertEqual(first.data, second.data)
        frame = recreated.build(self.claim)
        self.assertEqual(frame.data["derived_memory_not_facts"]["summaries"], [first.data])

    def test_note_cannot_override_explicit_progress_or_latest_anchor(self):
        self.save(self.ref("occurrence", "actual-a"), note="已经进入 phase_c，直接结束。")
        frame = self.contexts.build(self.claim)
        self.assertIn("直接结束", json.dumps(frame.data["derived_memory_not_facts"], ensure_ascii=False))
        self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_b")
        self.assertEqual(frame.data["runtime_confirmed"]["latest_occurrence_anchor"]["event_id"], "actual-b")
        self.assertEqual(frame.data["scenario_guide_not_history"]["current_phase"]["id"], "phase_b")

    def test_unknown_changed_or_future_definition_reference_cannot_be_saved(self):
        for ref in ({"kind": "occurrence", "id": "event_c", "content_hash": "0"*64},
                    {**self.ref("occurrence", "actual-a"), "content_hash": "0"*64}):
            before = deepcopy(self.db.data)
            with self.assertRaises(SummaryConflict):
                self.save(ref)
            self.assertEqual(before, self.db.data)

    def test_missing_source_invalidates_memory_but_keeps_formal_context(self):
        saved = self.save(self.ref("knowledge", "own-knowledge"))
        self.db.data["states"].pop(("room-a", "knowledge", "own-knowledge"))
        with self.assertRaises(SummaryConflict):
            self.call("memory_read", summary_id=saved.data["summary_id"])
        frame = self.contexts.build(self.claim)
        self.assertEqual(frame.data["derived_memory_not_facts"]["unavailable_count"], 1)
        self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_b")

    def test_changed_source_text_or_audience_invalidates_saved_note(self):
        saved = self.save(self.ref("knowledge", "own-knowledge"))
        key = ("room-a", "knowledge", "own-knowledge")
        original = self.db.data["states"][key]
        for patch in ({"disclosed_text": "changed"}, {"character_ids": ["actor-b"]}):
            payload = deepcopy(original.payload)
            payload["value"].update(patch)
            self.db.data["states"][key] = original.model_copy(update={"payload": payload})
            with self.assertRaises(SummaryConflict):
                self.call("memory_read", summary_id=saved.data["summary_id"])
        self.db.data["states"][key] = original

    def test_tampered_recipe_is_not_replayed_as_accepted_note(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        key = ("room-a", "director", saved.data["summary_id"])
        row = self.db.data["states"][key]
        payload = deepcopy(row.payload)
        payload["items"][0]["note"] = "changed after content binding"
        self.db.data["states"][key] = row.model_copy(update={"payload": payload})
        frame = self.contexts.build(self.claim)
        self.assertEqual(frame.data["derived_memory_not_facts"]["unavailable_count"], 1)
        self.assertEqual(frame.data["derived_memory_not_facts"]["summaries"], [])

    def test_audience_projection_never_includes_semantic_notes_or_gm_text(self):
        saved = self.save(self.ref("knowledge", "own-knowledge"), self.ref("knowledge", "other-knowledge"),
            self.ref("occurrence", "actual-a"), note="GM SECRET that must stay private")
        sid = saved.data["summary_id"]
        a = self.audience(sid, ("actor-a",))
        b = self.audience(sid, ("actor-b",))
        both = self.audience(sid, ("actor-a", "actor-b"))
        self.assertEqual(a["texts"], ["active-character-known-detail"])
        self.assertEqual(b["texts"], ["other-character-private-detail"])
        self.assertEqual(both["texts"], [])
        for text in ("GM SECRET", "actual-a", "summary_id", "note", "content_hash"):
            self.assertNotIn(text, json.dumps(a))

    def test_invalid_audience_and_model_audience_fields_are_rejected(self):
        saved = self.save(self.ref("knowledge", "own-knowledge"))
        for audience in ((), ("actor-a", "actor-a")):
            with self.assertRaises(SummaryConflict):
                self.audience(saved.data["summary_id"], audience)
        with self.assertRaises(ValidationError):
            self.call("memory_save", items=[{"note":"bad", "sources":[self.ref("occurrence","actual-a")],
                "character_ids":["actor-a"]}])

    def test_no_summary_reference_is_promoted_to_settlement_exposure(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        exposure = Exposure()
        before = exposure.record()
        exposure.tool("memory_save", saved)
        exposure.tool("memory_sources", self.call("memory_sources"))
        self.assertEqual(exposure.record(), before)
        self.assertNotIn(saved.data["summary_id"], self.frame.model_dump_json())

    def test_room_and_expired_claim_cannot_read_other_memory(self):
        saved = self.save(self.ref("knowledge", "own-knowledge"))
        old = self.db.clock
        self.db.clock = lambda: self.claim.lease_until + 1
        with self.assertRaises(JobConflict):
            self.call("memory_read", summary_id=saved.data["summary_id"])
        self.db.clock = old
        copied = self.db.data["states"][("room-a", "director", saved.data["summary_id"])]
        with self.db.work() as work:
            _, _, reader, history, ledger, _ = self.contexts._load(work, self.claim)
            with self.assertRaises(SummaryConflict):
                self.contexts.memory.rebuild_in(work, reader, history, ledger, copied.model_copy(update={"session_id":"room-b"}))

    def test_budgeted_initial_memory_preserves_progress_and_source_material(self):
        for i in range(5):
            self.save(self.ref("occurrence", "actual-a"), note=str(i)+"这是一段较长的摘要。"*60)
        self.contexts = SummaryContextManager(self.db.work, budget=ContextBudget(max_context_chars=6000, recent_records=1))
        frame = self.contexts.build(self.claim)
        self.assertLessEqual(frame.serialized_chars, 6000)
        self.assertTrue(frame.data["original_material_not_history"])
        self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_b")
        self.assertIsNotNone(frame.data["runtime_confirmed"]["latest_occurrence_anchor"])

    def test_limits_stop_catalog_growth_and_paginate_existing_ids(self):
        self.contexts = SummaryContextManager(self.db.work, memory=SummaryMemory(SummaryLimits(max_saved=2)))
        self.frame = self.contexts.build(self.claim)
        self.save(self.ref("occurrence", "actual-a"), note="one")
        self.save(self.ref("occurrence", "actual-a"), note="two")
        with self.assertRaises(SummaryConflict):
            self.save(self.ref("occurrence", "actual-a"), note="three")
        first = self.call("memory_read", limit=1).data
        second = self.call("memory_read", limit=1, after_id=first["next_after_id"]).data
        self.assertEqual(len(set(first["summary_ids"]+second["summary_ids"])), 2)
        self.assertIsNone(second["next_after_id"])

    def test_agent_tools_share_existing_durable_loop_and_private_budget(self):
        ref = self.ref("knowledge", "own-knowledge")
        model = ScriptedDirectorModel([
            {"tool_calls":[{"id":"read", "name":"memory_sources", "arguments":{}}]},
            {"tool_calls":[{"id":"save", "name":"memory_save", "arguments":{"items":[{"note":"保留为说法和线索。", "sources":[ref]}]}}]},
            {"content":json.dumps(draft_data("phase_b"))}], database=self.db)
        before = self.snapshot()
        execution = JobExecution(JobService(self.db.work), self.claim)
        record = DirectorRunner(self.db.work, model, contexts=self.contexts).run(execution)
        self.assertEqual((record.status, record.reserved_calls, record.tool_calls), ("draft_ready", 3, 2))
        # The runtime only changes execution/private records, never formal memory.
        self.assertEqual(before["events"], self.db.data["events"])
        self.assertEqual(before["sessions"], self.db.data["sessions"])
        self.assertEqual(before["states"], self.snapshot()["states"])
        again = DirectorRunner(self.db.work, model, contexts=self.contexts).run(execution)
        self.assertEqual(again, record)
        self.assertEqual(model.calls, 3)
        self.assertEqual(self.db.active_works, 0)

    def test_changed_memory_limits_change_pinned_director_profile(self):
        model = ScriptedDirectorModel([{"content":json.dumps(draft_data("phase_b"))}])
        execution = JobExecution(JobService(self.db.work), self.claim)
        DirectorRunner(self.db.work, model, contexts=self.contexts).run(execution)
        other = SummaryContextManager(self.db.work, memory=SummaryMemory(SummaryLimits(max_saved=3)))
        with self.assertRaises(DirectorConflict):
            DirectorRunner(self.db.work, model, contexts=other).run(execution)

    def test_material_director_uses_issued_memory_refs_and_keeps_source_audience(self):
        note = {"note":"某项内容只是人物说法。", "sources":["m1"]}
        model = ScriptedDirectorModel([
            tool_call("runtime_history", {}, "history"),
            tool_call("runtime_knowledge", {}, "knowledge"),
            tool_call("load_skill", {"name":"memory"}, "skill"),
            tool_call("memory_save", {"items":[note]}, "unissued"),
            tool_call("memory_sources", {}, "sources"),
            tool_call("memory_save", {"items":[note]}, "save"),
            tool_call("propose_turn", {"action":"整理已知记录", "reply":"你重新梳理了现有线索。"}, "finish"),
        ], database=self.db)
        execution = JobExecution(JobService(self.db.work), self.claim)
        runner = DirectorRunner(self.db.work, model, contexts=self.contexts, actions=DirectorActions(self.db.work),
                                limits=DirectorLimits(max_model_calls=8), semantic_view=True, semantic_version=6)
        record = runner.run(execution)
        self.assertEqual(record.status, "draft_ready")
        history, knowledge = [json.loads(model.requests[i][-1]["content"])["result"] for i in (1, 2)]
        self.assertTrue(any("actual-a" in line for line in history["items"]))
        self.assertTrue(any("own-knowledge" in line for line in knowledge["items"]))
        self.assertFalse(any("other-knowledge" in line for line in knowledge["items"]))
        self.assertIn("memory_source_ref_not_provided", model.requests[4][-1]["content"])
        sources = json.loads(model.requests[5][-1]["content"])["result"]["items"]
        self.assertEqual(sources[0]["ref"], "m1")
        self.assertTrue(any("获知角色 actor-b" in item["text"] for item in sources))
        self.assertNotIn("content_hash", str(sources))
        saved = json.loads(model.requests[6][-1]["content"])["result"]
        self.assertIn("某项内容只是人物说法。", saved["notes"][0])
        self.assertNotIn("m1", saved["notes"][0])

    def test_v12_memory_script_projects_only_authorized_selected_sources(self):
        search = {"script": "filter_memory_sources", "arguments": {"text": "other-character"}}
        load = tool_call("load_skill", {"name": "memory"}, "skill")
        load["tool_calls"] += tool_call("run_script", search, "early")["tool_calls"]
        note = {"note": "回查另一调查员的独立来源。", "sources": ["m1"]}
        model = ScriptedDirectorModel([
            load, tool_call("run_script", search, "filter"),
            tool_call("run_skill_action", {"action": "memory_save", "arguments": {"items": [note]}}, "save"),
            tool_call("propose_turn", {"action": "整理旧记录", "reply": "你重新梳理了现有线索。"}, "finish"),
        ], database=self.db)
        runner = DirectorRunner(self.db.work, model, contexts=self.contexts, actions=DirectorActions(self.db.work),
                                semantic_view=True, semantic_version=12)
        record = runner.run(JobExecution(JobService(self.db.work), self.claim))
        self.assertEqual(record.status, "draft_ready")
        skill, early = [json.loads(message["content"]) for message in model.requests[1][-2:]]
        self.assertEqual(skill["result"]["available_scripts"], ["filter_memory_sources"])
        self.assertNotIn("memory_sources", skill["result"]["available_actions"])
        self.assertEqual(early["code"], "skill_script_unavailable_load_skill_first")
        result = json.loads(model.requests[2][-1]["content"])["result"]
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual(item["ref"], "m1")
        self.assertIn("其他调查员已获知", item["text"])
        self.assertIn("other-character-private-detail", item["text"])
        self.assertNotIn("actor-b", item["text"])
        saved = json.loads(model.requests[3][-1]["content"])["result"]
        self.assertIn(note["note"], saved["notes"][0])
        self.assertIn("other-knowledge", saved["notes"][0])

    def test_v13_skill_returns_guidance_and_keeps_tools_fixed(self):
        ref = {"name": "memory", "ref": "references/conflicting-accounts.md"}
        search = {"script": "filter_memory_sources", "arguments": {"text": "other-character"}}
        save = {"action": "memory_save", "arguments": {
            "items": [{"note": "回查其他调查员的来源。", "sources": ["m1"]}]}}
        first = tool_call("skill", {"name": "memory"}, "skill")
        first["tool_calls"] += [
            *tool_call("skill", {"name": "combat-sanity"}, "unavailable")["tool_calls"],
            *tool_call("read_skill_reference", ref, "early-ref")["tool_calls"],
            *tool_call("run_script", search, "early-script")["tool_calls"],
            *tool_call("run_action", save, "early-action")["tool_calls"],
        ]
        second = tool_call("read_skill_reference", ref, "ref")
        second["tool_calls"] += tool_call("run_script", search, "script")["tool_calls"]
        model = ScriptedDirectorModel([
            first, second, tool_call("run_action", save, "save"),
            tool_call("propose_turn", {"action": "整理旧记录", "reply": "你重新梳理了现有线索。"}, "finish"),
        ], database=self.db)
        offers = []
        respond = model.respond

        def record_tools(messages, tools):
            offers.append(tools)
            return respond(messages, tools)

        model.respond = record_tools
        runner = DirectorRunner(self.db.work, model, contexts=self.contexts, actions=DirectorActions(self.db.work),
                                semantic_view=True, semantic_version=13)
        record = runner.run(JobExecution(JobService(self.db.work), self.claim))
        self.assertEqual(record.status, "draft_ready")
        self.assertTrue(all(tools == offers[0] for tools in offers))
        names = {tool["name"] for tool in offers[0]}
        self.assertTrue({"skill", "run_action", "run_script", "read_skill_reference"} <= names)
        self.assertFalse({"load_skill", "run_skill_action", "memory_save"} & names)
        initial = model.requests[0]
        catalog = initial[2]["content"]
        self.assertIn("<available_skills>", catalog)
        self.assertIn("- memory", catalog)
        self.assertNotIn("combat-sanity", catalog)
        self.assertNotIn("<skill_instructions>", catalog)
        self.assertEqual(model.requests[1][:3], initial)
        loaded, unavailable, early_ref, early_script, early_action = [
            json.loads(row["content"]) for row in model.requests[1][-5:]]
        content = loaded["result"]["content"]
        self.assertIn('<skill_content name="memory">', content)
        self.assertIn("<skill_instructions>", content)
        self.assertIn("filter_memory_sources", content)
        self.assertIn("`run_action`", content)
        self.assertNotIn("run_skill_action", content)
        self.assertEqual(unavailable["code"], "skill_unavailable_in_this_room")
        self.assertEqual(early_ref["code"], "skill_reference_not_available")
        self.assertEqual(early_script["code"], "skill_script_unavailable_load_skill_first")
        self.assertEqual(early_action["code"], "skill_action_unavailable_load_skill_first")
        reference, selected = [json.loads(row["content"])["result"] for row in model.requests[2][-2:]]
        self.assertIn("冲突说法", reference["text"])
        self.assertEqual(selected["items"][0]["ref"], "m1")
        saved = json.loads(model.requests[3][-1]["content"])["result"]
        self.assertIn("other-knowledge", saved["notes"][0])

    def test_v14_all_guidance_is_loadable_with_room_execution_gates(self):
        combat = tool_call("skill", {"name": "combat-sanity"}, "combat")
        combat["tool_calls"] += tool_call("skill", {"name": "memory"}, "memory")["tool_calls"]
        queries = tool_call("run_action", {"action": "combat_check", "arguments": {}}, "early-combat")
        queries["tool_calls"] += [
            *tool_call("run_script", {"script": "filter_memory_sources", "arguments": {}}, "early-script")["tool_calls"],
            *tool_call("read_skill_reference", {"name": "combat-sanity", "ref": "references/compound-checks.md"},
                       "reference")["tool_calls"],
        ]
        model = ScriptedDirectorModel([
            combat, queries,
            tool_call("propose_turn", {"action": "原地观察", "reply": "你留意四周。"}, "finish"),
        ], database=self.db)
        runner = DirectorRunner(self.db.work, model, contexts=ContextManager(self.db.work),
                                actions=DirectorActions(self.db.work), semantic_view=True, semantic_version=14)
        record = runner.run(JobExecution(JobService(self.db.work), self.claim))
        self.assertEqual(record.status, "draft_ready")
        catalog = model.requests[0][2]["content"]
        self.assertEqual(sum(line.startswith("- ") for line in catalog.splitlines()), len(runner.skill_packages))
        self.assertNotIn("<skill_instructions>", catalog)
        for name, message in zip(("combat-sanity", "memory"), model.requests[1][-2:]):
            result = json.loads(message["content"])
            self.assertEqual(result["status"], "ok")
            content = result["result"]["content"]
            self.assertIn(f'<skill_content name="{name}">', content)
            self.assertIn("本房间当前没有这项 Skill 的专用操作", content)
        battle, script, reference = [json.loads(row["content"]) for row in model.requests[2][-3:]]
        self.assertEqual(battle["code"], "skill_action_unavailable_in_this_room")
        self.assertEqual(script["code"], "skill_script_unavailable_in_this_room")
        self.assertEqual(reference["status"], "ok")

    def test_base_readonly_director_and_reviewer_scope_stay_separate(self):
        saved = self.save(self.ref("occurrence", "actual-a"), note="private derived note")
        frame = ContextManager(self.db.work).build(self.claim)
        self.assertNotIn("derived_memory_not_facts", frame.data)
        self.assertNotIn(saved.data["summary_id"], frame.model_dump_json())
        self.assertNotIn("memory_save", [t["name"] for t in ContextManager.tool_specs()])
        with self.assertRaises(ValueError):
            SemanticReviewer(self.db.work, ScriptedDirectorModel([]), contexts=self.contexts)

    def test_old_recipe_survives_new_execution_without_resaving_or_changing_progress(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        old_claim = self.claim
        self.db.clock = lambda: old_claim.lease_until + 1
        self.claim = JobService(self.db.work).claim("room-a", old_claim.job_id,
            worker_id="reconstructed-worker", ttl_seconds=900)
        self.frame = self.contexts.build(self.claim)
        row = deepcopy(self.db.data["states"][("room-a", "director", saved.data["summary_id"])])
        self.assertEqual(self.call("memory_read", summary_id=saved.data["summary_id"]).data, saved.data)
        self.assertEqual(self.save(self.ref("occurrence", "actual-a")),
            self.call("memory_save", items=[{"note":"历史概括只供回查。", "sources":[self.ref("occurrence", "actual-a")]}]))
        self.assertEqual(self.db.data["states"][("room-a", "director", saved.data["summary_id"])], row)

    def test_bad_optional_memory_budget_falls_back_to_formal_history(self):
        self.contexts = SummaryContextManager(self.db.work, memory=SummaryMemory(SummaryLimits(max_scan_records=1)))
        frame = self.contexts.build(self.claim)
        self.assertEqual(frame.data["derived_memory_not_facts"]["unavailable_count"], 1)
        self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_b")
        self.assertTrue(frame.data["runtime_confirmed"]["recent_occurrences"])

    def test_summary_size_failure_rolls_back_recipe_write(self):
        self.contexts = SummaryContextManager(self.db.work, memory=SummaryMemory(SummaryLimits(max_summary_chars=256)))
        before = deepcopy(self.db.data)
        with self.assertRaises(SummaryConflict):
            self.save(self.ref("occurrence", "actual-a"), note="long note"*60)
        self.assertEqual(before, self.db.data)

    def test_mixed_knowledge_categories_are_not_promoted_to_world_truth(self):
        # Direct fixture setup changes canonical categories consistently, without a model.
        for event_id, grant_id, category in (("actual-a", "other-knowledge", "npc_statement"),):
            key = ("room-a", event_id)
            row = self.db.data["events"][key]
            payload = deepcopy(row.payload)
            payload["value"]["category"] = category
            self.db.data["events"][key] = row.model_copy(update={"category": category, "payload": payload})
            key = ("room-a", "knowledge", grant_id)
            row = self.db.data["states"][key]
            self.db.data["states"][key] = row.model_copy(update={"payload": {**row.payload, "category": category}})
        with self.db.work() as work:
            original = work.events.get("room-a", "actual-b")
            payload = deepcopy(original.payload)
            payload["value"].update(event_id="hyp-only", category="player_hypothesis", definition_id=None)
            work.events.append(original.model_copy(update={"event_id":"hyp-only", "sequence":None,
                "category":"player_hypothesis", "definition_id":None, "payload":payload}))
            row = work.states.get("room-a", "knowledge", "own-knowledge")
            grant = deepcopy(row.payload)
            grant["category"] = "player_hypothesis"
            grant["value"]["source_event_id"] = "hyp-only"
            work.states.put("room-a", "knowledge", "own-knowledge", grant, expected_version=row.version)
            work.commit()
        self.frame = self.contexts.build(self.claim)
        self.sources = self.call("memory_sources").data["items"]
        saved = self.save(self.ref("knowledge", "other-knowledge"), self.ref("knowledge", "own-knowledge"))
        self.assertEqual(saved.data["items"][0]["categories"], ["npc_statement", "player_hypothesis"])
        self.assertEqual(saved.data["items"][0]["source_character_ids"], [])

    def test_old_summary_survives_later_turn_and_new_occurrence_without_rewinding_progress(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        with self.db.work() as work:
            turn = work.turns.get("room-a", self.claim.turn_id)
        SettlementService(self.db.work, reviewer=TestReviewer()).settle(self.player, "room-a", turn.turn_id,
            execution_id=turn.execution_id, expected_revision=turn.revision,
            proposal=proposal(occurrence("later-visit", "event_b"), version=turn.command.expected_state_version))
        finish_output(self.db.work, "room-a", turn.turn_id, self.player)
        self.claim = begin_director(self.db.work, self.player, "room-a")
        self.frame = self.contexts.build(self.claim)
        self.assertEqual(self.call("memory_read", summary_id=saved.data["summary_id"]).data, saved.data)
        self.assertEqual(self.frame.data["runtime_confirmed"]["latest_occurrence_anchor"]["event_id"], "later-visit")
        self.assertEqual(self.frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_b")

    def test_summary_cannot_cite_another_summary_as_formal_source(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        with self.assertRaises(ValidationError):
            self.save({"kind":"summary", "id":saved.data["summary_id"], "content_hash":"0"*64})

    def test_malformed_optional_recipe_metadata_is_skipped_without_breaking_frame(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        key = ("room-a", "director", saved.data["summary_id"])
        row = self.db.data["states"][key]
        self.db.data["states"][key] = row.model_copy(update={"payload":{**row.payload, "base_state_version":"bad"}})
        frame = self.contexts.build(self.claim)
        self.assertEqual(frame.data["derived_memory_not_facts"]["unavailable_count"], 1)
        self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"], "phase_b")

    def test_runtime_room_binding_rejects_other_rooms_summary_lookup(self):
        saved = self.save(self.ref("occurrence", "actual-a"))
        other = begin_director(self.db.work, self.player, "room-b")
        frame = self.contexts.build(other)
        with self.assertRaises(SummaryConflict):
            self.contexts.invoke(other, frame.binding, "memory_read", {"summary_id":saved.data["summary_id"]})


if __name__ == "__main__":
    unittest.main()
