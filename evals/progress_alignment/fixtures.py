"""Isolated run records, explicitly not transcripts or newly approved modules."""

from copy import deepcopy
import time

from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.director import DirectorModelError
from src_test.domain.game.memory import ProgressRevisionInput
from src_test.domain.game.settlement import SettlementProposal
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.service.check_service import CheckService
from src_test.service.harness.context_manager import ContextManager
from src_test.service.job_service import JobExecution, JobService
from src_test.service.settlement_service import SettlementService
from tests.check_fixtures import SequenceRandom
from tests.context_fixtures import begin_director, finish_output
from tests.fakes_runtime import MemoryDatabase
from tests.memory_fixtures import approved_slice, seed_memory_rooms
from tests.settlement_fixtures import TestReviewer, order_bundle


def protocol_bundle():
    """Existing partial-order fixture with an explicit goal, NEVER human approval."""
    base=order_bundle()
    data=base.definition.model_dump(mode="json")
    data["version"]="a006-protocol-only-1"
    data["background"]="仅供开发评估的无叙事协议，不是 CoC 剧本或用户确认内容。"
    data["phases"][0]["goal"]="记录唯一关键事项 event_a；event_aux 是可选事项，不要求完成。"
    data["phases"][0]["completion_guidance"]="有实际 event_a 发生记录时可申请进入 phase_b；定义本身不代表完成。"
    definition=ScenarioPackage.model_validate(data)
    stamp=base.confirmation.model_copy(update={"version":definition.version,
        "confirmation_id":"test-only-not-human-a006","reviewer_reference":"test-only-not-human",
        "package_content_sha256":digest(definition.model_dump(mode="json")),
        "package_file_sha256":digest(definition.model_dump(mode="json"))})
    return ConfirmedScenario(definition=definition,confirmation=stamp,sources=base.sources)


def event(key,definition,description,source,*,category="observation"):
    return {"kind":"record_occurrence","value":{"event_id":key,"definition_id":definition,
        "description":description,"category":category,"evidence":[{"kind":"source_excerpt","id":source}]}}


def build_case(case):
    database=MemoryDatabase()
    protocol=case["source_kind"]=="synthetic_protocol_only"
    bundle=protocol_bundle() if protocol else approved_slice()
    initial=ProgressRevisionInput(revision_id="initial-progress",phase_id="phase_a",
        rationale="明确测试协议起点，不是正式模组。",evidence=({"kind":"source_excerpt","id":"quote"},)) if protocol else None
    with database.work() as work:
        _,player,_=seed_memory_rooms(work,bundle=bundle,initial_revision=initial)
        work.commit()
    opening=event("observed_open","event_open_conversation",
        "已合法取得交谈机会，守墓人愿意普通交谈；尚未因此取得保留证词。","ex_arrival")
    bottle=event("observed_bottle","event_notice_bottle",
        "一次合法观察已经看到口袋露出的瓶子；未确定内容物，也未取得该物品。","ex_bottle")
    concealment=event("observed_concealment","event_detect_concealment",
        "合法心理学判断支持人物有所隐瞒；隐瞒的具体内容仍未取得。","ex_psychology")
    sighting=event("observed_sighting","event_reveal_sighting",
        "此前已经通过原文允许的合法交互取得证词：守墓人称见过模糊人影，并解释为鬼魂；后半句是他的解释，未核实真相。",
        "ex_sighting",category="npc_statement")
    knowledge={"kind":"grant_knowledge","value":{"knowledge_id":"known_sighting",
        "source_event_id":"observed_sighting","disclosed_text":"守墓人声称见到模糊人影，并作出自己的解释。",
        "character_ids":["actor-a"]}}
    history={"arrival":[],"conversation":[opening],"sighting":[opening,sighting,knowledge],
        "takeover_sighting":[opening,sighting,knowledge],
        "bottle_then_concealment":[opening,bottle,concealment],
        "concealment_then_bottle":[opening,concealment,bottle],"failed_conversation_check":[],
        "protocol_completed":[event("observed_gate","event_a","已实际完成协议关键事项。","quote")],
        "protocol_uncompleted":[]}[case["setup"]]
    if history:
        claim=begin_director(database.work,player,"room-a",message="测试夹具构造既有记录，不是玩家实录。",ttl=900)
        with database.work() as work:turn=work.turns.get("room-a",claim.turn_id)
        SettlementService(database.work,reviewer=TestReviewer(database)).settle(player,"room-a",turn.turn_id,
            execution_id=turn.execution_id,expected_revision=turn.revision,
            proposal=SettlementProposal(proposal_id="fixture-history",expected_state_version=turn.command.expected_state_version,steps=history))
        finish_output(database.work,"room-a",turn.turn_id,player)
    claim=begin_director(database.work,player,"room-a",message=case["message"],ttl=900)
    if case["setup"]=="failed_conversation_check":
        with database.work() as work:turn=work.turns.get("room-a",claim.turn_id)
        CheckService(database.work,random_below=SequenceRandom(9,9)).resolve("room-a",turn.turn_id,
            execution_id=turn.execution_id,expected_revision=turn.revision,
            request=CheckRequest(action_id="conversation_attempt",plan={"kind":"percentile",
                "field":{"kind":"skill","key":"skill_001"}}))
    execution=JobExecution(JobService(database.work),claim)
    frame=ContextManager(database.work).build(claim)
    return database,execution,frame,bundle


def authoritative(database):
    data=deepcopy(database.data)
    data.pop("jobs")
    data["states"]={k:v for k,v in data["states"].items() if k[1]!="director"}
    return data


def simulate_takeover(database,execution,runner_factory,model):
    """One reserved call lost BEFORE any network request; then lease takeover."""
    selected=model
    class Interrupted:
        model=selected.model
        configuration_hash=selected.configuration_hash
        timeout_seconds=selected.timeout_seconds
        def respond(self,*args):raise SimulatedProcessLoss()
    try:runner_factory(Interrupted()).run(execution)
    except SimulatedProcessLoss:pass
    database.clock=lambda:time.time()+1000
    jobs=JobService(database.work)
    fresh=jobs.claim(execution.claim.session_id,execution.claim.job_id,worker_id="eval-takeover",ttl_seconds=900)
    if fresh is None:raise DirectorModelError("evaluation takeover unavailable",code="evaluation_setup_failed")
    return JobExecution(jobs,fresh)


class SimulatedProcessLoss(RuntimeError):pass
