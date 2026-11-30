"""Explicit semantic protocol replies; never claimed to be actual review judgments."""

import json

from src_test.domain.game.access import Principal
from src_test.service.settlement_service import SettlementService
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from tests.director_fixtures import ScriptedDirectorModel,draft_data
from tests.test_director_actions import call


def review_reply(verdict="approve",*,source="quote",category="disclosure_support",path=("disclosures","0","text")):
    ref={"kind":"source_excerpt","id":source}
    result={"verdict":verdict,"summary":"测试用审阅结论，非真实语义审核。","evidence":[ref],"issues":[]}
    if verdict!="approve":result["issues"]=[{"category":category,"target_path":list(path),
        "explanation":"测试指出这个字段需要依据。","revision_hint":"根据已有来源修订完整提案。","evidence":[ref]}]
    return {"content":json.dumps(result,ensure_ascii=False)}


def stage_director(database,execution,*,source="quote",phase="phase_a",text="候选中可披露的信息。"):
    intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"talk",
        "description":"候选中的普通交互。","category":"npc_statement",
        "evidence":[{"kind":"source_excerpt","id":source}]}}],
        "disclosures":[{"text":text,"character_ids":["actor-a"],"source_event_ids":["talk"]}]}
    model=ScriptedDirectorModel([call("propose_settlement",intent),
        {"content":json.dumps(draft_data(phase,source_ids=(source,)),ensure_ascii=False)}],database=database)
    runner=DirectorRunner(database.work,model,actions=DirectorActions(database.work))
    record=runner.run(execution)
    return runner,model,record


def review_context(factory,execution,proposal):
    with factory() as work:
        turn=work.turns.get(execution.claim.session_id,execution.claim.turn_id)
        _,context,_=SettlementService(factory)._prepare(work,Principal(user_id=turn.user_id),turn.session_id,turn.turn_id,
            turn.execution_id,turn.revision,proposal)
        return context
