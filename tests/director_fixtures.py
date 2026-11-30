"""Deterministic model replies are protocol tests, not narrative validation."""

from copy import deepcopy

from src_test.domain.game.director import DirectorReply
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobExecution,JobService
from tests.context_fixtures import begin_director
from tests.settlement_fixtures import seed_settlement_rooms


def draft_data(phase="phase_a",*,source_ids=("quote",),event_ids=(),target_ids=()):
    return {"assessment":{"confirmed_phase_id":phase,"current_step_summary":"仍在当前已确认阶段，先核对依据。",
        "assessment":"continue_current","supporting_event_ids":list(event_ids),"source_excerpt_ids":list(source_ids),
        "explanation":"这里只提出未审候选，不把意图当作成功。"},
        "proposal":{"action":{"kind":"custom","target_entity_ids":list(target_ids),
            "approach":"依据背景考虑玩家提出的新办法，先了解情况再决定是否需要检定。"},
            "facts":[],"proposed_disclosure":"候选回应需等待执行与审阅。"},"rule_considerations":["适用规则和未知前提需要后续受控工具核验。"]}


class ScriptedDirectorModel:
    model="test-only-director"
    timeout_seconds=0.1
    configuration_hash=digest("test-only-director-profile")

    def __init__(self,replies,*,database=None,hook=None):
        self.replies=list(replies)
        self.database,self.hook=database,hook
        self.calls=0
        self.requests=[]

    def respond(self,messages,tools):
        if self.database is not None:assert self.database.active_works==0,"model call held a database transaction"
        self.requests.append(deepcopy(messages));self.calls+=1
        if self.hook:self.hook(self.calls,messages)
        result=self.replies.pop(0)
        if isinstance(result,Exception):raise result
        if hasattr(result,'for_messages'):result=result.for_messages(messages)
        return DirectorReply.model_validate(result) if isinstance(result,dict) else result


def seed_director(database,*,actual=False,message="请先查原文，再考虑一个合理新办法。"):
    with database.work() as work:
        owner,player,other=seed_settlement_rooms(work,actual=actual)
        work.commit()
    claim=begin_director(database.work,player,"room-a",message=message,ttl=900)
    return owner,player,other,JobExecution(JobService(database.work),claim)
