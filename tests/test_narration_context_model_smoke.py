"""Opt-in message/tool compatibility experiment, not a production narrator loop."""

from copy import deepcopy
import json
import os
import re
import unittest

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from src_test.config.settings import load_settings
from src_test.service.harness.narration_context import NarrationContextManager, encoded
from tests.fakes_runtime import MemoryDatabase
from tests.narration_fixtures import insert_memory_history, seed_narration
from tests.test_semantic_review_model_smoke import RecordedCompatibleModel


@unittest.skipUnless(os.getenv("COC_RUN_NARRATION_CONTEXT_MODEL_TESTS")=="1", "explicit narrator message model opt-in required")
class NarrationContextModelTests(unittest.TestCase):
    def test_actual_model_receives_only_approved_group_messages_and_narrow_tool(self):
        run_id=os.getenv("COC_NARRATION_CONTEXT_RUN_ID","c005_20261102_run1")
        if not re.fullmatch(r"[a-z0-9_]{1,64}",run_id):raise ValueError("safe run ID required")
        directory=PRIVATE_ROOT/run_id; directory.mkdir(parents=True,exist_ok=False)
        cap=int(os.getenv("COC_NARRATION_CONTEXT_CALL_LIMIT","6"))
        if not 1<=cap<=6:raise ValueError("narrator experiment call cap must be 1..6")
        budget=CallBudget(cap,directory/"reservations.jsonl",timeout_seconds=600)
        write_json(directory/"registry.json",{"kind":"narrator_context_compatibility_not_output_approval",
            "max_external_calls":cap,"max_calls_per_group":3,"cases":["only_a","common_ab"],
            "initial_approved_disclosures":"explicit_controlled_review_double",
            "semantic_inspector":"development_agent_not_independent_human",
            "runtime_generation_and_output_review_implemented":False})
        settings=load_settings(); db=MemoryDatabase()
        disclosures=[{"text":text,"character_ids":audience,"source_event_ids":["current-private-event-id"]}
            for text,audience in (("守墓人愿意与你普通交谈。",["actor-a"]),
                ("你们仍在墓地边缘，尚未移动。",["actor-a","actor-b"]),
                ("仅乙测试私密内容：口袋内有一封蓝色信件。",["actor-b"]))]
        _,_,_,execution,receipt=seed_narration(db.work,actual=True,disclosures=disclosures)
        insert_memory_history(db,receipt,[("你们已经来到墓地边缘。",["actor-a","actor-b"]),
            ("仅乙历史测试私密内容：昨日收到一枚银色徽章。",["actor-b"])])
        contexts=NarrationContextManager(db.work)
        before=deepcopy(db.data)
        results=[]
        try:
            for case,audience in (("only_a",("actor-a",)),("common_ab",("actor-a","actor-b"))):
                frame=contexts.build(execution.claim,character_ids=audience)
                messages=deepcopy(list(frame.messages))
                model=RecordedCompatibleModel(settings.narration,case,directory,budget)
                reply=None
                for _ in range(3):
                    execution.heartbeat(ttl_seconds=300)
                    reply=model.respond(messages,contexts.tool_specs())
                    execution.heartbeat(ttl_seconds=300)
                    if not reply.tool_calls:break
                    messages.append({"role":"assistant","content":"","tool_calls":[{"id":c.id,
                        "type":"function","function":{"name":c.name,"arguments":encoded(c.arguments)}} for c in reply.tool_calls]})
                    self.assertLessEqual(len(reply.tool_calls),2)
                    for call in reply.tool_calls:
                        value=contexts.invoke(execution.claim,frame.binding,call.name,call.arguments)
                        messages.append({"role":"tool","tool_call_id":call.id,"content":encoded(value.model_dump(mode="json"))})
                write_json(directory/(case+"_draft.json"),{"unreviewed_text":reply.content,
                    "still_requested_tools":bool(reply.tool_calls),"binding_hash":frame.binding.input_hash})
                self.assertFalse(reply.tool_calls)
                self.assertTrue(reply.content.strip())
                self.assertLessEqual(len(reply.content),contexts.style.max_output_chars)
                results.append({"case":case,"actual_calls":len(model.calls),"draft_ready_unreviewed":True})
            for key in before:
                if key!="jobs":self.assertEqual(db.data[key],before[key])
        finally:
            write_json(directory/"safe_results.json",{"results":results,"external_calls":budget.reserved,
                "world_or_output_writes":0,"semantic_approval_performed":False})
        print({"narrator_message_cases":len(results),"actual_external_calls":budget.reserved,
            "player_messages_sent":0,"output_semantic_approval":False},flush=True)
