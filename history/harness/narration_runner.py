from history.harness.resources import HARNESS_ROOT
"""Durable generation/review with exact-source fallback and atomic output saving."""

from copy import deepcopy
import json
from src_test.domain.game.runtime_budget import used
import math
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError, DirectorReply
from src_test.domain.game.narration import NarrationContextError
from src_test.domain.game.narration_work import (
    NarrationBusy, NarrationConflict, NarrationGroup, NarrationLimit, NarrationLimits,
    NarrationResult, NarrationWork, OutputEvaluation, OutputReview,
)
from src_test.domain.game.storage import OutboxRecord
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService, without_lease
from src_test.service.harness.narration_context import NarrationContextManager, encoded
from src_test.service.harness.runtime_budget import RuntimeBudget, increased
from src_test.service.harness.model_messages import assistant_message, validated_reply
from src_test.service.harness.narration_fidelity import review_packet,validation_paths


def work_id(turn_id):return "narration-work-" + digest(turn_id)
def change(record, **values):return NarrationWork.model_validate({**record.model_dump(), **values})
def group_change(group, **values):return NarrationGroup.model_validate({**group.model_dump(), **values})
def replace_group(record, index, group, **values):
    groups=list(record.groups);groups[index]=group
    return change(record,groups=tuple(groups),**values)


class NarrationRunner:
    def __init__(self, work_factory, model, reviewer, *, contexts=None, limits=None, runtime_budget=None,
                 render_mode='approved_source', contract_guidance=False):
        if render_mode not in ('approved_source','model_rewrite'):raise ValueError('invalid narration render mode')
        self.render_mode=render_mode
        self.contract_guidance=contract_guidance
        self.work_factory=work_factory
        self.models={"narrator":model,"output_review":reviewer}
        self.contexts=contexts or NarrationContextManager(work_factory)
        self.limits=limits or NarrationLimits()
        self.runtime_budget=runtime_budget or RuntimeBudget()
        self.review_prompt=(HARNESS_ROOT / "prompts"/"narration_output_review_v2.md").read_text(encoding="utf-8")
        self.profile_hash=digest({"roles":{k:{"model":v.model,"configuration":v.configuration_hash} for k,v in self.models.items()},
            "context":self.contexts.profile_hash,"review_prompt":self.review_prompt,"review_schema":OutputReview.wire_schema(),
            "limits":self.limits.model_dump(),"runtime_limits":self.runtime_budget.limits.model_dump(),
            'render_mode':self.render_mode, **({'tool_feedback':'public-arguments-2'} if contract_guidance else {})})
        self.ttl_seconds=max(300,math.ceil(max(m.timeout_seconds for m in self.models.values()))+60)
        if self.ttl_seconds>3600:raise ValueError("narration timeout leaves no bounded lease margin")
        self.legacy_runner = NarrationRunner(work_factory,model,reviewer,contexts=self.contexts,limits=self.limits,
            runtime_budget=self.runtime_budget,render_mode=render_mode) if contract_guidance else None

    def _guard(self,work,execution,record=None,index=None):
        job,receipt,_=self.contexts._load(work,execution.claim)
        if record:
            if (record.session_id,record.turn_id,record.receipt_id,record.state_version,record.profile_hash)!=(
                    job.session_id,job.turn_id,receipt.receipt_id,receipt.state_version,self.profile_hash):
                raise NarrationConflict("saved narration has another input or profile")
            indexes=range(len(record.groups)) if index is None else (index,)
            for i in indexes:
                group=record.groups[i]
                binding,_,history=self.contexts._scope(work,execution.claim,group.character_ids)
                if binding.input_hash!=group.input_hash:raise NarrationConflict("narration inputs changed")
                allowed={h.ref:h for h in history}
                if any(allowed.get(h.ref)!=h for h in group.exposed_history):
                    raise NarrationConflict("saved history was not authorized for this group")
        return job,receipt

    def _start(self,execution):
        groups=self.contexts.groups(execution.claim)
        if len(groups)>self.limits.max_groups:raise NarrationLimit("audience_group_budget")
        frames=[self.contexts.build(execution.claim,character_ids=g) for g in groups]
        with self.work_factory() as work:
            job,receipt=self._guard(work,execution)
            row=work.states.get(job.session_id,"director",work_id(job.turn_id),for_update=True)
            if row:
                record=NarrationWork.model_validate(row.payload)
                self._guard(work,execution,record)
                if tuple(g.character_ids for g in record.groups)!=groups:
                    raise NarrationConflict("saved narration audience changed")
                if record.lease_id==job.lease_id and record.attempt_id is not None:
                    raise NarrationBusy("another handler owns this narration attempt")
                record=change(record,status="running",lease_id=job.lease_id,attempt_id="narration-attempt-"+uuid4().hex,
                    active_call_id=None,call_role=None)
            else:
                record=NarrationWork(session_id=job.session_id,turn_id=job.turn_id,receipt_id=receipt.receipt_id,
                    state_version=receipt.state_version,profile_hash=self.profile_hash,limits=self.limits,status="running",
                    lease_id=job.lease_id,attempt_id="narration-attempt-"+uuid4().hex,
                    groups=tuple(NarrationGroup(character_ids=g,input_hash=f.binding.input_hash) for g,f in zip(groups,frames)))
            self._guard(work,execution,record)
            work.states.put(job.session_id,"director",work_id(job.turn_id),record.model_dump(mode="json"),
                expected_version=row.version if row else None)
            work.commit()
        return record,frames

    def _update(self,execution,attempt,transform,*,index=None):
        with self.work_factory() as work:
            job,_=self._guard(work,execution)
            row=work.states.get(job.session_id,"director",work_id(job.turn_id),for_update=True)
            if row is None:raise NarrationConflict("narration work missing")
            record=NarrationWork.model_validate(row.payload)
            if record.lease_id!=job.lease_id or record.attempt_id!=attempt:
                raise NarrationConflict("narration attempt lost ownership")
            self._guard(work,execution,record,index)
            result=transform(record)
            if increased(record,result) and not self.runtime_budget.allow_in(work,job.session_id,job.turn_id,
                    candidate_key=row.entity_id,candidate=result,create=True):
                # Keep earlier precharges, but do not charge a call never issued.
                work.commit()
                raise NarrationLimit("turn_budget_or_deadline")
            work.states.put(job.session_id,"director",row.entity_id,result.model_dump(mode="json"),expected_version=row.version)
            work.commit()
            return result

    def _call(self,execution,record,index,role,messages,tools):
        execution.heartbeat(ttl_seconds=self.ttl_seconds)
        count=len(encoded(messages))+len(encoded(tools))
        def reserve(r):
            if (used(r,"reserved_calls")>=r.limits.max_model_calls or count>r.limits.max_input_chars
                    or used(r,"total_input_chars")+count>r.limits.max_total_input_chars):
                raise NarrationLimit("narration_model_or_input_budget")
            if r.status!="running":raise NarrationBusy("narration call is already outstanding")
            return change(r,status="calling",active_call_id="narration-call-"+uuid4().hex,call_role=role,
                reserved_calls=r.reserved_calls+1,total_input_chars=r.total_input_chars+count,
                trace_hashes=(*r.trace_hashes,digest({"role":role,"messages":messages,"tools":tools})))
        record=self._update(execution,record.attempt_id,reserve,index=index)
        call_id=record.active_call_id
        try:
            reply=self.models[role].respond(messages,tools)
            reply=validated_reply(reply)
            if len(encoded(reply.model_dump(mode="json")))>self.limits.max_output_chars+12000:
                raise DirectorProtocolError("oversized narration protocol")
        except DirectorModelError as error:
            known={"provider_rate_limited","provider_server_error","provider_connection_failed","provider_timeout",
                "adapter_request_protocol","model_request_failed","model_output_truncated"}
            raise NarrationLimit(error.code if error.code in known else "model_request_failed") from None
        except DirectorModelUnavailable:raise NarrationLimit("model_unavailable") from None
        except (DirectorProtocolError,ValidationError,RecursionError):raise NarrationLimit("model_protocol_invalid") from None
        execution.heartbeat(ttl_seconds=self.ttl_seconds)
        def received(r):
            if r.active_call_id!=call_id or r.call_role!=role:raise NarrationConflict("reply reservation disagrees")
            return change(r,status="running",active_call_id=None,call_role=None,
                trace_hashes=(*r.trace_hashes,digest(reply.model_dump(mode="json"))))
        record=self._update(execution,record.attempt_id,received,index=index)
        return record,reply

    def _generate(self,execution,record,index,frame):
        group=record.groups[index];messages=deepcopy(list(frame.messages));tools=self.contexts.tool_specs();seen=set()
        if group.exposed_history:
            messages.append({"role":"user","content":encoded({"previously_read_authorized_history":[h.model_dump() for h in group.exposed_history]})})
        if group.feedback:
            messages.append({"role":"user","content":encoded({"output_review_feedback_not_history":group.feedback.result.model_dump(),
                "instruction":"重新生成完整草稿，保留所有批准披露；反馈不是新事实，不要按被指出的增写继续发挥。"})})
        while True:
            record,reply=self._call(execution,record,index,"narrator",messages,tools)
            if not reply.tool_calls:
                text=reply.content.strip()
                if not text or len(text)>min(self.limits.max_output_chars,self.contexts.style.max_output_chars):
                    raise NarrationLimit("narration_text_invalid_or_over_budget")
                return self._update(execution,record.attempt_id,lambda r:replace_group(r,index,
                    group_change(r.groups[index],status="draft",draft=text,output_text=None)),index=index)
            ids=[c.id for c in reply.tool_calls]
            if len(ids)!=len(set(ids)) or seen.intersection(ids):raise NarrationLimit("duplicate_narration_tool_id")
            seen.update(ids)
            messages.append(assistant_message(reply))
            for call in reply.tool_calls:
                def tool_reserve(r):
                    if used(r,"tool_calls")>=r.limits.max_tool_calls:raise NarrationLimit("narration_tool_budget")
                    return change(r,tool_calls=r.tool_calls+1)
                record=self._update(execution,record.attempt_id,tool_reserve,index=index)
                execution.heartbeat(ttl_seconds=self.ttl_seconds)
                public_validated=False
                try:
                    if self.contract_guidance and call.name=="narration_history":
                        from src_test.domain.game.narration import NarrationHistoryQuery
                        NarrationHistoryQuery.model_validate(call.arguments)
                        public_validated=True
                    page=self.contexts.invoke(execution.claim,frame.binding,call.name,call.arguments)
                    history={h.ref:h for h in record.groups[index].exposed_history}
                    history.update({h.ref:h for h in page.items})
                    record=self._update(execution,record.attempt_id,lambda r:replace_group(r,index,
                        group_change(r.groups[index],exposed_history=tuple(history.values()))),index=index)
                    payload={"status":"ok","result":page.model_dump(mode="json")}
                except (ValidationError,NarrationContextError,AccessDenied) as error:
                    if self.contract_guidance and isinstance(error,ValidationError):
                        from .tool_contracts import argument_feedback, conversion_feedback
                        payload=(conversion_feedback() if public_validated else
                            argument_feedback(error,next((s for s in tools if s['name']==call.name),None),tool=call.name))
                    else:
                        payload={"status":"rejected","code":"unavailable_narration_read"}
                        if self.contract_guidance:
                            payload["instruction"]="该历史读取在当前受众及版本范围内不可用。使用本次返回的历史引用，首次省略after_ref；不要从不可用推断新剧情。"
                messages.append({"role":"tool","tool_call_id":call.id,"content":encoded(payload)})

    def _review_data(self,frame,group):
        return review_packet(frame.data,group.draft,[h.model_dump() for h in group.exposed_history])

    def _review_hash(self,frame,group):
        return digest({"data":self._review_data(frame,group),"profile":self.profile_hash,"source_binding":group.input_hash})

    @staticmethod
    def _review_valid(result,frame,group):
        return not validation_paths(result,frame.data,group.draft,[h.model_dump() for h in group.exposed_history])

    def _review(self,execution,record,index,frame):
        group=record.groups[index];key=self._review_hash(frame,group)
        cached=next((e for e in group.evaluations if e.input_hash==key),None)
        if cached:return record,cached
        messages=[{"role":"system","content":self.review_prompt+"\nJSON Schema:\n"+encoded(OutputReview.wire_schema())},
            {"role":"user","content":encoded(self._review_data(frame,group))}]
        while True:
            record,reply=self._call(execution,record,index,"output_review",messages,())
            try:
                if reply.tool_calls:raise ValueError("output reviewer has no tools")
                result=OutputReview.model_validate(json.loads(reply.content))
                if not self._review_valid(result,frame,group):raise ValueError("review references or quote unavailable")
            except (ValueError,RecursionError):
                def repair(r):
                    if used(r,"format_revisions")>=r.limits.max_format_revisions:raise NarrationLimit("output_review_format_budget")
                    return change(r,format_revisions=r.format_revisions+1)
                record=self._update(execution,record.attempt_id,repair,index=index)
                messages.append({"role":"user","content":encoded({"validation_code":"invalid_review_schema_reference_or_exact_quote",
                    "current_refs":[v["ref"] for v in frame.data["current_approved_disclosures"]],
                    "required_unit_ids":[u['unit_id'] for u in self._review_data(frame,group)['review_units']],
                    "instruction":"完整重审；批准须双向覆盖全部单元与当前披露，只能引用已给 ref；不支持或不确定时给非批准结论，不能为修格式改成支持。quote 须逐字存在或留空。"})})
                continue
            evaluation=OutputEvaluation(input_hash=key,candidate_hash=digest(group.draft),result=result)
            record=self._update(execution,record.attempt_id,lambda r:replace_group(r,index,
                group_change(r.groups[index],evaluations=(*r.groups[index].evaluations,evaluation))),index=index)
            return record,evaluation

    def _fallback(self,execution,record,index,frame,code):
        text="\n\n".join(d["text"] for d in frame.data["current_approved_disclosures"])
        blocked=not text or len(text)>self.limits.max_output_chars
        if any(i.category=="source_problem" for e in record.groups[index].evaluations for i in e.result.issues):blocked=True
        def save(r):
            return replace_group(r,index,group_change(r.groups[index],status="blocked" if blocked else "fallback",
                output_text=None if blocked else text,error_code="approved_source_or_fallback_unavailable" if blocked else code),
                status="running",active_call_id=None,call_role=None)
        return self._update(execution,record.attempt_id,save,index=index)

    def _decide(self,execution,record,index,frame,evaluation):
        result=evaluation.result
        if result.verdict=="approve":
            return self._update(execution,record.attempt_id,lambda r:replace_group(r,index,
                group_change(r.groups[index],status="approved",output_text=r.groups[index].draft)),index=index)
        if result.verdict!="revise" or any(i.category=="source_problem" for i in result.issues):
            return self._fallback(execution,record,index,frame,"output_not_approved")
        group=record.groups[index]
        if evaluation.input_hash in group.consumed_feedback or used(record,"revisions")>=record.limits.max_revisions:
            return self._fallback(execution,record,index,frame,"output_revision_stalled_or_exhausted")
        return self._update(execution,record.attempt_id,lambda r:replace_group(r,index,
            group_change(r.groups[index],status="pending",draft=None,feedback=evaluation,
                consumed_feedback=(*r.groups[index].consumed_feedback,evaluation.input_hash)),revisions=r.revisions+1),index=index)

    @staticmethod
    def _result(record):
        return NarrationResult(status="completed" if record.status=="completed" else (
            "needs_evidence" if record.error_code=="approved_source_or_fallback_unavailable" else "stopped"),
            turn_id=record.turn_id,approved_narration_id=record.approved_narration_id,message_ids=record.message_ids,
            fallback_groups=sum(g.status=="fallback" for g in record.groups),error_code=record.error_code)

    def _terminal(self,execution):
        with self.work_factory() as work:
            work.sessions.lock(execution.claim.session_id)
            job=work.jobs.get(execution.claim.session_id,execution.claim.job_id)
            if job is None or job.kind!="narration":raise AccessDenied("narration job required")
            if job.turn_id!=execution.claim.turn_id:raise NarrationConflict("narration claim turn differs")
            row=work.states.get(job.session_id,"director",work_id(job.turn_id))
            if row is None:return None
            record=NarrationWork.model_validate(row.payload)
            if (record.session_id,record.turn_id)!=(job.session_id,job.turn_id):raise NarrationConflict("output identity differs")
            if job.status=="succeeded":
                if record.status!="completed" or job.result_refs.get("approved_narration_id")!=record.approved_narration_id:
                    raise NarrationConflict("completed output reference differs")
                if len(record.message_ids)!=len(record.groups) or len(record.recipient_users)!=len(record.groups):
                    raise NarrationConflict("completed output groups disagree")
                for key,group,users in zip(record.message_ids,record.groups,record.recipient_users):
                    message=work.outbox.get(job.session_id,key)
                    if message is None or message.payload!=self._payload(record,group) or message.audience!=users:
                        raise NarrationConflict("completed message content differs")
                return self._result(record)
            if record.status=="blocked" and record.budget_start is None:return self._result(record)
            return None

    @staticmethod
    def _payload(record,group):
        return {"schema_version":"narration-message-1","turn_id":record.turn_id,
            "state_version":record.state_version,"text":group.output_text}

    def _finish(self,execution,record,frames):
        with self.work_factory() as work:
            job,_=self._guard(work,execution,record)
            row=work.states.get(job.session_id,"director",work_id(job.turn_id),for_update=True)
            saved=NarrationWork.model_validate(row.payload)
            if saved!=record or record.lease_id!=job.lease_id:raise NarrationConflict("output changed before saving")
            users=[]
            for group,frame in zip(record.groups,frames):
                if group.status=="approved":
                    key=self._review_hash(frame,group)
                    verdict=next((e for e in group.evaluations if e.input_hash==key),None)
                    if (verdict is None or verdict.result.verdict!="approve" or verdict.candidate_hash!=digest(group.draft)
                            or group.output_text!=group.draft):raise NarrationConflict("output lacks bound saved approval")
                elif group.status in ("fallback","approved_source"):
                    if group.output_text!="\n\n".join(v["text"] for v in frame.data["current_approved_disclosures"]):
                        raise NarrationConflict("fallback changed approved text")
                else:raise NarrationLimit("approved_source_or_fallback_unavailable")
                recipients=[]
                for character in group.character_ids:
                    control=work.controls.get(job.session_id,character)
                    member=work.members.get(job.session_id,control.controller_user_id) if control and control.controller_user_id else None
                    if member is None or not member.active:raise NarrationLimit("recipient_unavailable")
                    recipients.append(member.user_id)
                users.append(tuple(sorted(set(recipients))))
            approved="narration-"+digest({"receipt":record.receipt_id,"profile":record.profile_hash,
                "groups":[{"characters":g.character_ids,"text":g.output_text,"mode":g.status} for g in record.groups]})
            messages=tuple(OutboxRecord(session_id=job.session_id,message_id="narration-message-"+digest([approved,i]),
                topic="narration.ready",payload=self._payload(record,g),audience=users[i]) for i,g in enumerate(record.groups))
            complete=change(record,status="completed",attempt_id=None,active_call_id=None,call_role=None,
                approved_narration_id=approved,message_ids=tuple(m.message_id for m in messages),recipient_users=tuple(users))
            work.states.put(job.session_id,"director",row.entity_id,complete.model_dump(mode="json"),expected_version=row.version)
            JobService(self.work_factory).finish_narration_in(work,execution.claim,approved_narration_id=approved,
                approved_messages=messages,allow_empty=not record.groups)
            work.commit()
            return self._result(complete)

    def _hold(self,execution,code):
        with self.work_factory() as work:
            job,_=self._guard(work,execution)
            row=work.states.get(job.session_id,"director",work_id(job.turn_id),for_update=True)
            if row:
                record=NarrationWork.model_validate(row.payload)
                record=change(record,status="blocked",attempt_id=None,active_call_id=None,call_role=None,error_code=code)
                work.states.put(job.session_id,"director",row.entity_id,record.model_dump(mode="json"),expected_version=row.version)
            work.jobs.save(without_lease(job,"failed",error_code="state_conflict"),expected_revision=job.revision)
            work.commit()
            return self._result(record) if row else NarrationResult(status="stopped",turn_id=job.turn_id,error_code=code)

    def run(self,execution):
        done=self._terminal(execution)
        if done is not None:return done
        if self.legacy_runner is not None:
            with self.work_factory() as work:
                job,_=self._guard(work,execution)
                row=work.states.get(job.session_id,"director",work_id(job.turn_id))
                legacy = row is not None and row.payload.get("profile_hash")==self.legacy_runner.profile_hash
            if legacy:return self.legacy_runner.run(execution)
        try:record,frames=self._start(execution)
        except NarrationLimit as error:return self._hold(execution,str(error))
        except NarrationContextError:return self._hold(execution,"narration_context_unavailable")
        for index,frame in enumerate(frames):
            try:
                if self.render_mode=='approved_source':
                    record=self._fallback(execution,record,index,frame,'approved_source_selected')
                    if record.groups[index].status=='blocked':return self._hold(execution,'approved_source_or_fallback_unavailable')
                    record=self._update(execution,record.attempt_id,lambda r:replace_group(r,index,
                        group_change(r.groups[index],status='approved_source',error_code=None)),index=index)
                    continue
                while record.groups[index].status in ("pending","draft"):
                    if record.groups[index].status=="pending":record=self._generate(execution,record,index,frame)
                    record,evaluation=self._review(execution,record,index,frame)
                    record=self._decide(execution,record,index,frame,evaluation)
            except NarrationLimit as error:
                record=self._fallback(execution,record,index,frame,str(error))
            if record.groups[index].status=="blocked":return self._hold(execution,"approved_source_or_fallback_unavailable")
        try:return self._finish(execution,record,frames)
        except NarrationLimit as error:return self._hold(execution,str(error))
