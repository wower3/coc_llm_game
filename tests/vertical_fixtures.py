"""Explicit four-role protocol doubles, never scenario-specific runtime behavior."""

import json

from src_test.domain.game.settlement import receipt_from_record
from src_test.service.harness.narration_context import fact
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.review_fixtures import review_reply
from tests.test_director_actions import call
from tests.test_narration_runner import verdict


def models_for_journey(f, trajectory, *, database=None):
    replies = []
    text = "你仍在墓地周边，可以自由调查。"
    for index,_ in enumerate(trajectory["steps"]):
        intent = {"steps":[{"kind":"record_occurrence","value":{"event_id":"observation",
            "category":"observation","description":"明确标注的程序协议观察，不是自然模型的语义裁定。",
            "evidence":[{"kind":"source_excerpt","id":"ex_arrival"}]}}],
            "disclosures":[{"text":text,"character_ids":[f.character],"source_event_ids":["observation"]}]}
        replies.extend([call("propose_settlement",intent,"proposal-"+str(index)),
            {"content":json.dumps(draft_data("phase_cemetery_visit",source_ids=("ex_arrival",)),ensure_ascii=False)}])
    count = len(trajectory["steps"])
    models = [ScriptedDirectorModel(replies,database=database),
        ScriptedDirectorModel([review_reply(source="ex_arrival") for _ in range(count)],database=database),
        ScriptedDirectorModel([{"content":text} for _ in range(count)],database=database),
        ScriptedDirectorModel([],database=database)]
    def output_review(index,messages):
        with f.factory() as work:
            events = work.events.list(f.room,limit=1000)
        receipt = receipt_from_record([e for e in events if e.payload.get("record_type")=="settlement_receipt"][-1])
        models[3].replies.append(verdict(fact(receipt,0,receipt.proposal.disclosures[0]).ref))
    models[3].hook = output_review
    return tuple(models)
