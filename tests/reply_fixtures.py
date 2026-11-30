"""Generic no-effect reply through independently reviewed settlement and output."""

import json

from src_test.domain.game.settlement import receipt_from_record
from src_test.service.harness.director_runner import work_id
from src_test.service.harness.narration_context import fact
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.review_fixtures import review_reply
from tests.test_director_actions import call
from tests.test_narration_runner import verdict


def reply_models(f, trajectory, *, database=None, review="approve", private_reasoning=False):
    text="目前仍在当前调查阶段。你提出的进度猜测还不是已确认事实，可以继续选择合理的调查办法。"
    director=ScriptedDirectorModel([call("propose_reply",{"text":text},"reply-one")],database=database)
    if private_reasoning:
        director.replies[0]["reasoning_content"]="PRIVATE_DIRECTOR_THINKING"
    def final(index,messages):
        if index!=2:return
        with f.factory() as work:
            turn=work.turns.active(f.room)
            record=work.states.get(f.room,"director",work_id(turn.turn_id)).payload
        conclusion={"assessment":draft_data("phase_cemetery_visit",source_ids=("ex_arrival",))["assessment"],
            "staged_proposal_hash":record["staged_proposal"]["proposal_id"],
            "action":{"kind":"custom","approach":"复盘当前可信状态，不制造新发生。"},"rule_considerations":[]}
        from src_test.domain.game.settlement import SettlementProposal
        conclusion["staged_proposal_hash"]=SettlementProposal.model_validate(record["staged_proposal"]).content_hash
        director.replies.append({"content":json.dumps(conclusion,ensure_ascii=False)})
    director.hook=final
    models=[director,ScriptedDirectorModel([review_reply(review,source="ex_arrival")],database=database),
        ScriptedDirectorModel([{"content":text}],database=database),ScriptedDirectorModel([],database=database)]
    def output(index,messages):
        with f.factory() as work:
            events=work.events.list(f.room,limit=1000)
        receipt=receipt_from_record([e for e in events if e.payload.get("record_type")=="settlement_receipt"][-1])
        models[3].replies.append(verdict(fact(receipt,0,receipt.proposal.disclosures[0]).ref))
    models[3].hook=output
    return tuple(models)
