"""Bounded native read-tool loop. Durable work never becomes game truth here."""

from .resources import HARNESS_ROOT

import json
import math
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.context import ContextBudgetExceeded, ContextError
from src_test.domain.game.contracts import Contract
from src_test.domain.game.director import (
    DirectorBusy,DirectorConflict,DirectorConclusion,DirectorDraft,DirectorLimits,DirectorModelError,DirectorModelUnavailable,
    DirectorProfile,DirectorProtocolError,DirectorReply,DirectorRun,DirectorTrace,SceneDirectorDraft,
)
from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.game.checks import CheckConflict, PercentileTargetUnavailable, UnsupportedRule
from src_test.domain.game.settlement import InvestigatorValueEvidence, SettlementConflict
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.runtime_budget import used
from src_test.domain.game.memory import MemoryConflict
from src_test.domain.game.settlement import ConstraintViolation
from src_test.domain.game.storage import VersionConflict
from src_test.domain.game.turns import TurnConflict
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService
from src_test.service.confirmed_rolls import RollExplanation
from . import prompt_source, versions
from src_test.service.harness.atomic_tools import ATOMIC_PREPARATIONS, BASIC_ATOMIC, RESOURCE_ACTIONS
from src_test.service.harness.confirmation_prefix import ConfirmationPrefixes, confirmation_signature
from .confirmation_prefix import ConfirmationPrefix
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.model_messages import assistant_message, encoded, validated_reply
from src_test.service.harness.input_sections import check_line, director_input, review_notice
from src_test.service.harness.tool_feedback import (
    director_validation_feedback, invalid_arguments, read_rejection, place_execution_budget, revision_feedback,
)
from src_test.service.harness.investigator_context import invoke_model_read, scoped_record_tools, without_investigator_sheet
from src_test.service.harness.compact_input import compact_packet, compact_view
from src_test.service.harness.material_view import brief_turn_history, calculation_result, material_packet, names_from, read_material
from src_test.service.harness.review_items import render_revision
from src_test.service.harness.short_actions import check_request, guard_cancelled_plan, prepare, propose
from src_test.service.harness.scene_names import SceneNameRejected
from src_test.service.harness.short_tools import (
    AGENT_CHECK_TOOL, ATOMIC_EXTRA, BASE, BRIEF_SETTLEMENT_TOOL, FINISHED_SCENE_TOOL, MARKDOWN_FINISHED_SCENE_TOOL, ROUTED_SCENE_TOOLS, NAMED_SETTLEMENT_TOOL, CONFIRM_BASE, CONFIRM_EXTRA, DSH_SKILL_BASE, EXTRA, HIDDEN_TOOL, INVESTIGATOR_VALUE_TOOL,
    EXPLAINED_CHECK_TOOL, REQUIRED_CHECK_TOOL, LIMITED_RESOURCE_TOOLS, MATERIAL_BASE, MATERIAL_EXTRA,
    PACKAGED_BASE, PublicMagicCheck, ResourceParameters, SCRIPT_TOOL, SEPARATE_PROMPT_BASE, SETTLEMENT_PROMPT_BASE,
    SHARED_SETTLEMENT_PROMPT_BASE, SKILL_CATALOG_REMINDER,
    SKILL_GUIDANCE, SKILL_REFERENCE, STABLE_BASE, TIME_ACTIONS,
    TurnTools, WORKFLOW_BASE,
    short_read_result, specs,
)
from src_test.service.harness.skill_packages import SCRIPT_SKILL_ROOT, STABLE_SKILL_ROOT, atomic_skill_packages, dsh_skill_packages, load_skill_packages
from src_test.domain.game.capabilities import GameplayError
from src_test.service.harness.director_exposure import Exposure
from src_test.service.harness.event_references import project_event_references, resolve_event_references
from src_test.service.harness.semantic_view import (
    check_view, director_view, fields, proposal_view, query_view, semantic_check, semantic_packet, semantic_query_view,
)


class LoadSkillQuery(Contract):
    name: Literal["critical_progress_check"]


LOAD_SKILL_TOOL = {
    "name": "load_skill",
    "description": "读取关键阶段推进核对指南，供可能满足关键条件或拟改变正式进度时使用。",
    "parameters": LoadSkillQuery.model_json_schema(),
}

PROGRESS_CHECK_PROMPT = (
    "轻量进度判断：以 runtime_confirmed 的已确认阶段和实际结果为起点，"
    "对照 current_phase 的推进指引和当前阶段的关键事件，判断本轮新增事实是否可能满足关键条件。"
    "如有相关新证据，或准备确认关键事件、切换阶段，调用 load_skill 读取 critical_progress_check 后核对依据。"
    "仅有重访、相似描述或玩家猜测时，继续按当前阶段主持。已读指南在本次调用链内直接复用。"
)


def work_id(turn_id):return "director-"+digest(turn_id)


def changed(record,**values):return DirectorRun.model_validate({**record.model_dump(),**values})


def terminal(record,status,code,*,draft=None):
    return changed(record,status=status,error_code=code,draft=draft,attempt_id=None,active_call_id=None)


class DirectorRunner:
    def __init__(self,work_factory,model,*,contexts=None,limits=None,actions=None,runtime_budget=None,
                 enable_progress_skill=False, semantic_view=False, semantic_version=4, protect_actor_data=False,
                 reuse_confirmation_prefix=True, mount_runtime_knowledge=True, mount_memory=True,
                 mount_knowledge_sharing=True, direct_investigator_value=False, tool_contracts_v2=None,
                 resume=True):
        self.resume = resume
        self._progress_skill_enabled = enable_progress_skill
        from src_test.service.harness.runtime_budget import RuntimeBudget
        self.runtime_budget=runtime_budget or RuntimeBudget()
        self.work_factory,self.model=work_factory,model
        self.contexts=contexts or ContextManager(work_factory)
        self.actions=actions
        self.action_names={t["name"] for t in actions.tool_specs()} if actions else set()
        self.tools=(*self.contexts.tool_specs(),*(actions.tool_specs() if actions else ()))
        self.limits=DirectorLimits.model_validate((limits or DirectorLimits()).model_dump())
        self.prompt=((HARNESS_ROOT / "prompts")/"director_decide.md").read_text(encoding="utf-8")
        if actions:
            self.prompt+="\n"+((HARNESS_ROOT / "prompts")/"director_actions.md").read_text(encoding="utf-8")
        self.context_prompt=self.contexts.prompt_text
        self.profile=DirectorProfile(model=model.model,configuration_hash=model.configuration_hash,
            prompt_hash=digest({"context":self.context_prompt,"director":self.prompt}),tools_hash=digest(self.tools),
            schema_hash=digest((DirectorConclusion if actions else DirectorDraft).model_json_schema()),limits=self.limits)
        self.progress_skill = None
        self.previous_profile = None
        if enable_progress_skill:
            self.previous_profile = self.profile
            skill_file = (HARNESS_ROOT / "prompts") / "critical_progress_check.md"
            self.progress_skill = skill_file.read_text(encoding="utf-8")
            self.tools = (*self.tools, LOAD_SKILL_TOOL)
            self.prompt += "\n" + PROGRESS_CHECK_PROMPT
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"context": self.context_prompt, "director": self.prompt,
                                       "critical_progress_check": self.progress_skill}),
                "tools_hash": digest(self.tools),
            })
        self.semantic_view = semantic_view
        self.semantic_version = semantic_version if semantic_view else 0
        self.tool_contracts_v2 = self.semantic_version >= 29 if tool_contracts_v2 is None else tool_contracts_v2
        if not mount_runtime_knowledge and self.semantic_version < 5:
            raise ValueError("unmounting runtime_knowledge requires the scoped Director tools")
        if not mount_memory and self.semantic_version < 12:
            raise ValueError("unmounting the memory Skill with its script requires the scripted Director profile")
        self.protect_actor_data = protect_actor_data or self.semantic_version >= 3
        self.pre_view_profile = None
        self.previous_semantic_profile = None
        self.pre_actor_profile = None
        self.pre_compact_profile = None
        self.pre_short_profile = None
        self.pre_material_profile = None
        self.pre_confirm_profile = None
        self.pre_workflow_profile = None
        self.pre_packaged_profile = None
        self.pre_atomic_profile = None
        self.pre_stable_profile = None
        self.pre_script_profile = None
        self.pre_dsh_skill_profile = None
        self.pre_all_skills_profile = None
        self.pre_separate_prompt_profile = None
        self.pre_ordered_input_profile = None
        self.pre_semantic_input_profile = None
        self.pre_review_evidence_profile = None
        self.pre_grouped_proposal_profile = None
        self.pre_single_settlement_profile = None
        self.pre_shared_settlement_profile = None
        self.skill_packages = None
        self.scripts = None
        self.confirmation_prefixes = None
        if semantic_view and prompt_source.using_snapshot(self.semantic_version):
            self._from_snapshot(reuse_confirmation_prefix=reuse_confirmation_prefix,
                                mount_runtime_knowledge=mount_runtime_knowledge, mount_memory=mount_memory,
                                mount_knowledge_sharing=mount_knowledge_sharing,
                                direct_investigator_value=direct_investigator_value)
            self.ttl_seconds=max(300,math.ceil(model.timeout_seconds)+60)
            if self.ttl_seconds>3600:raise ValueError("Director timeout leaves no bounded lease margin")
            return
        from .legacy_director_runner_assembly import initialize_director
        initialize_director(self, work_factory, model, contexts=contexts, limits=limits, actions=actions,
            runtime_budget=runtime_budget, enable_progress_skill=enable_progress_skill,
            semantic_view=semantic_view, semantic_version=semantic_version, protect_actor_data=protect_actor_data,
            reuse_confirmation_prefix=reuse_confirmation_prefix, mount_runtime_knowledge=mount_runtime_knowledge,
            mount_memory=mount_memory, mount_knowledge_sharing=mount_knowledge_sharing,
            direct_investigator_value=direct_investigator_value, tool_contracts_v2=tool_contracts_v2, resume=resume)
        # Historical compositions are restored on demand, never prebuilt on every turn.

    def _from_snapshot(self, *, reuse_confirmation_prefix, mount_runtime_knowledge, mount_memory,
                       mount_knowledge_sharing, direct_investigator_value):
        """Take prompt, tools, skills and identity from the frozen directory for this version.

        Scene supplements carry mounting variants and intermediate identity maps.
        Earlier explicit snapshots retain their canonical mounting restriction;
        missing scene data never falls back to the historical generator.
        """
        if self.semantic_version >= versions.SCENE_PACKAGE_FROM:
            self.pre_view_profile = self.profile
        sharing = mount_knowledge_sharing or self.semantic_version < 10
        investigator = direct_investigator_value and self.semantic_version >= 11
        if self.semantic_version < versions.SCENE_PACKAGE_FROM and (not (mount_runtime_knowledge and mount_memory and sharing) or investigator):
            raise prompt_source.SnapshotUnavailable(
                "快照只冻结了默认挂载组合（runtime knowledge、memory、knowledge sharing 全开，"
                f" investigator value 关闭）；本次请求不同，请把 {prompt_source.MODE_ENV} 设为 code")
        frozen = prompt_source.snapshot(self.semantic_version).director
        self.prompt = frozen.prompt
        # The context is *not* taken from the snapshot: it carries the summary limits, which the
        # execution budget scales (multiplier 2 gives one extra character here). Freezing it would
        # pin one budget setting and make every other setting look like a changed prompt. The
        # frozen copy is a record of the composition, not an input.
        self.tools = frozen.tools
        self.skill_packages = dict(frozen.skills) if frozen.skills else None
        # Kept, not dropped: `load_skill` answers with this body and the critical-event option keys
        # off it. Setting it to None here would have changed behaviour while the prompt still
        # advertised the tool.
        self.progress_skill = frozen.progress_skill
        if not frozen.prompt_hash_tag:
            # Versions before v31 fold the context into prompt_hash, so their identity only holds
            # at the budget the snapshot was taken with. Refuse rather than report a stale hash.
            from hashlib import sha256
            if sha256(self.context_prompt.encode("utf-8")).hexdigest() != frozen.context_sha256:
                raise prompt_source.SnapshotUnavailable(
                    f"v{self.semantic_version} 的 prompt_hash 含上下文，而上下文随执行预算变化；"
                    f"当前上下文与快照不一致，请把 {prompt_source.MODE_ENV} 设为 code")
        self.profile = DirectorProfile(
            model=self.model.model, configuration_hash=self.model.configuration_hash,
            prompt_hash=frozen.identity["prompt_hash"], tools_hash=frozen.identity["tools_hash"],
            schema_hash=frozen.schema_hash, limits=self.limits)
        # Scene supplements preserve the old intermediate identities and mounting maps;
        # canonical legacy snapshots retain their original narrower compatibility scope.
        self.tool_profiles = {}
        self.brief_tool_profiles = {}
        self.short_reference_profiles = {}
        self.paced_profiles = {}
        self.required_check_profiles = {}
        self.agent_push_profiles = {}
        self.mount_runtime_knowledge = mount_runtime_knowledge
        self.mount_memory = mount_memory
        self.mount_knowledge_sharing = sharing
        self.direct_investigator_value = investigator
        if self.semantic_version >= versions.SCENE_PACKAGE_FROM:
            variant = prompt_source.director_variant(self.semantic_version,
                progress=self._progress_skill_enabled, contracts=self.tool_contracts_v2,
                mounts=(mount_runtime_knowledge, mount_memory, sharing, investigator))
            self.prompt, self.tools, self.skill_packages = variant['prompt'], tuple(variant['tools']), variant['skills']
            expected = {'prompt_hash': digest([self.prompt, self.skill_packages, frozen.prompt_hash_tag]),
                        'tools_hash': digest([self.tools, self.skill_packages]), 'schema_hash': frozen.schema_hash}
            if variant['profile'] != expected:
                raise prompt_source.SnapshotMismatch('scene variant identity differs from frozen content')
            self.profile = self.profile.model_copy(update=variant['profile'])
            for name, profile in variant['profiles'].items():
                if name not in ('previous_profile', 'pre_view_profile'):
                    setattr(self, name, self.profile.model_copy(update=profile))
            for name, entries in variant['maps'].items():
                setattr(self, name, {tuple(flags): self.profile.model_copy(update=profile) for flags, profile in entries})
        if self.semantic_version >= 12:
            from src_test.service.harness.memory_script import MEMORY_SCRIPT
            from src_test.service.harness.script_capabilities import ScriptRegistry
            self.scripts = ScriptRegistry(SCRIPT_SKILL_ROOT, self.skill_packages, (MEMORY_SCRIPT,))
            if reuse_confirmation_prefix:
                self.confirmation_prefixes = ConfirmationPrefixes()

    def _guard(self,work,execution,frame):
        job,turn=JobService._current(work,execution.claim)
        if job.kind!="director":raise AccessDenied("Director work requires a Director job")
        session=work.sessions.lock(job.session_id)
        binding=work.session_bindings.get(job.session_id)
        if (session.state_version!=frame.binding.state_version or session.state_version!=turn.command.expected_state_version
                or binding is None or binding.bundle_hash!=frame.binding.bundle_hash or binding.release_id!=frame.binding.release_id
                or (binding.scenario_id,binding.scenario_version,binding.rules_version)!=(session.scenario_id,session.scenario_version,session.rules_version)):
            raise VersionConflict("Director input binding changed")
        if (turn.session_id,turn.turn_id,turn.execution_id,turn.revision)!=(frame.binding.session_id,frame.binding.turn_id,
                frame.binding.execution_id,frame.binding.turn_revision):
            raise DirectorConflict("Director execution binding changed")
        return turn

    def _profile_at_configured_revision_limit(self, profile):
        if profile.limits.max_revisions >= self.limits.max_revisions:
            return profile
        limits = profile.limits.model_copy(update={"max_revisions": self.limits.max_revisions})
        return profile.model_copy(update={"limits": limits})

    def _mounts_for(self, compatible):
        """The mounting flags a stored profile was built with, and the version they date from.

        Same-version intermediates: the turn was written before a later composition of the same
        version (one more skill, one rearranged input) and only the mounting flags differ.
        """
        mounts = next((flags for flags, profile in self.tool_profiles.items() if profile == compatible), None)
        if mounts is not None:
            return mounts, min(self.semantic_version, 21)
        version = {
            self.previous_semantic_profile: 1, self.pre_actor_profile: 2,
            self.pre_compact_profile: 3, self.pre_short_profile: 4,
            self.pre_material_profile: 5,
            self.pre_confirm_profile: 6,
            self.pre_workflow_profile: 7,
            self.pre_packaged_profile: 8,
            self.pre_atomic_profile: 9,
            self.pre_stable_profile: 10,
            self.pre_script_profile: 11,
            self.pre_dsh_skill_profile: 12,
            self.pre_all_skills_profile: 13,
            self.pre_separate_prompt_profile: 14,
            self.pre_ordered_input_profile: 15,
            self.pre_semantic_input_profile: 16,
            self.pre_review_evidence_profile: 17,
            self.pre_grouped_proposal_profile: 18,
            self.pre_single_settlement_profile: 19,
            self.pre_shared_settlement_profile: 20}.get(compatible, 0)
        brief_mounts = next((flags for flags, profile in self.brief_tool_profiles.items() if profile == compatible), None)
        if brief_mounts is not None:
            return brief_mounts, min(self.semantic_version, 22)
        short_mounts = next((flags for flags, profile in self.short_reference_profiles.items() if profile == compatible), None)
        if short_mounts is not None:
            return short_mounts, min(self.semantic_version, 23)
        paced_mounts = next((flags for flags, profile in self.paced_profiles.items() if profile == compatible), None)
        if paced_mounts is not None:
            return paced_mounts, 24
        required_mounts = next((flags for flags, profile in self.required_check_profiles.items() if profile == compatible), None)
        if required_mounts is not None:
            return required_mounts, 25
        agent_push_mounts = next((flags for flags, profile in self.agent_push_profiles.items() if profile == compatible), None)
        if agent_push_mounts is not None:
            return agent_push_mounts, 26
        return None, version

    def _version_for_profile(self, profile):
        if profile.model != self.model.model:
            return None
        version = prompt_source.version_for_profile(
            profile.prompt_hash, profile.tools_hash, profile.schema_hash, profile.configuration_hash,
            model_configuration_hash=self.model.configuration_hash)
        if version is None and profile.configuration_hash == self.model.configuration_hash:
            options = self._scene_options_for_profile(profile)
            return options['version'] if options else None
        return version

    def _scene_options_for_profile(self, profile):
        if (profile.model, profile.configuration_hash) != (self.model.model, self.model.configuration_hash):
            return None
        # Legacy-only temporary snapshot roots may not have a scene supplement.
        if not (prompt_source.ROOT / 'variants' / 'index.json').is_file():
            return None
        return prompt_source.scene_options_for_profile(profile, prefer_mounts=(
            self.mount_runtime_knowledge, self.mount_memory, self.mount_knowledge_sharing, self.direct_investigator_value))

    def _resume_runner(self, profile):
        """Build the one Runner able to continue the stored composition.

        Nothing is built ahead of time any more: keeping a sibling Runner per version cost one
        construction per version on every turn. The record is matched here instead, once, and a
        single Runner is built for it — from the same-version mounting maps, or, for a version
        whose static identity is frozen, after checking the actual model configuration.
        """
        if (profile.model, profile.configuration_hash) != (self.model.model, self.model.configuration_hash):
            raise DirectorConflict("stored Director work has another input or profile")
        compatible = self._profile_at_configured_revision_limit(profile)
        # Static identity beats intermediate maps whose normalized limits can match a neighbour.
        # The snapshot's fixture configuration never participates in identifying a real record.
        exact = self._version_for_profile(profile)
        mounts, mapped_version = self._mounts_for(compatible)
        previous_version = exact if exact is not None else mapped_version
        flags = None if exact is not None else mounts
        knowledge, memory, sharing, direct_value = flags if flags is not None else (True, True, True, False)
        if exact is not None:
            # v35 clears progress_skill, so its current state cannot describe an older runner.
            progress_enabled = prompt_source.snapshot(exact).director.progress_skill is not None
            contracts = versions.tool_contracts_v2_for(exact)
            options = self._scene_options_for_profile(profile)
            if options:
                knowledge, memory, sharing, direct_value = options['mounts']
                progress_enabled, contracts = options['progress'], options['contracts']
        else:
            progress_enabled = self._progress_skill_enabled and (
                compatible in (self.profile, self.pre_view_profile) or bool(previous_version))
            contracts = None  # Preserve the original intermediate/pre-contract reconstruction.
        return DirectorRunner(self.work_factory, self.model, contexts=self.contexts,
                              limits=profile.limits, actions=self.actions, runtime_budget=self.runtime_budget,
                              enable_progress_skill=progress_enabled,
                              semantic_view=bool(previous_version), semantic_version=previous_version,
                              protect_actor_data=self.protect_actor_data,
                              reuse_confirmation_prefix=self.confirmation_prefixes is not None,
                              mount_runtime_knowledge=knowledge, mount_memory=memory,
                              mount_knowledge_sharing=sharing, direct_investigator_value=direct_value,
                              tool_contracts_v2=contracts, resume=False)

    def _start(self,execution,frame,exposure,retry_failed):
        with self.work_factory() as work:
            turn=self._guard(work,execution,frame)
            row=work.states.get(turn.session_id,"director",work_id(turn.turn_id),for_update=True)
            if row:
                record=DirectorRun.model_validate(row.payload)
                if (record.session_id,record.turn_id,record.character_id,record.base_state_version,record.bundle_hash)!=(
                        turn.session_id,turn.turn_id,turn.character_id,frame.binding.state_version,frame.binding.bundle_hash):
                    raise DirectorConflict("stored Director work has another input or profile")
                if record.profile != self.profile:
                    # Only a known intermediate or an identified static composition can continue.
                    # The rebuilt runner checks the complete stored profile before calling a model.
                    compatible = self._profile_at_configured_revision_limit(record.profile)
                    if compatible in (*self.tool_profiles.values(), *self.brief_tool_profiles.values(),
                                      *self.short_reference_profiles.values(), *self.agent_push_profiles.values(),
                                      *self.paced_profiles.values(), *self.required_check_profiles.values(),
                                      self.previous_profile, self.pre_view_profile,
                                      self.previous_semantic_profile, self.pre_actor_profile,
                                      self.pre_compact_profile, self.pre_short_profile, self.pre_material_profile,
                                      self.pre_confirm_profile, self.pre_workflow_profile, self.pre_packaged_profile,
                                      self.pre_atomic_profile, self.pre_stable_profile, self.pre_script_profile,
                                      self.pre_dsh_skill_profile, self.pre_all_skills_profile,
                                      self.pre_separate_prompt_profile, self.pre_ordered_input_profile,
                                      self.pre_semantic_input_profile, self.pre_review_evidence_profile,
                                      self.pre_grouped_proposal_profile, self.pre_single_settlement_profile,
                                      self.pre_shared_settlement_profile) or self._version_for_profile(record.profile) is not None:
                        return record
                    raise DirectorConflict("stored Director work has another input or profile")
                if record.status=="draft_ready" or record.status=="exhausted" or record.status=="failed" and not retry_failed:
                    return record
                if record.status in ("running","calling") and record.execution_id==turn.execution_id:
                    raise DirectorBusy("another handler still owns this Director attempt")
                trace=record.trace
                if record.status in ("running","calling"):
                    trace=(*trace,DirectorTrace(kind="interrupted",digest=digest(record.active_call_id),code="previous_execution_lost"))
                record=changed(record,status="running",execution_id=turn.execution_id,attempt_id="attempt-"+uuid4().hex,
                    active_call_id=None,draft=None,error_code=None,exposure=exposure.record(),trace=trace,staged_proposal=None)
            else:
                record=DirectorRun(session_id=turn.session_id,turn_id=turn.turn_id,character_id=turn.character_id,
                    base_state_version=frame.binding.state_version,bundle_hash=frame.binding.bundle_hash,profile=self.profile,
                    status="running",execution_id=turn.execution_id,attempt_id="attempt-"+uuid4().hex,exposure=exposure.record())
            work.states.put(turn.session_id,"director",work_id(turn.turn_id),record.model_dump(mode="json"),
                expected_version=row.version if row else None)
            work.commit()
            return record

    def _update(self,execution,frame,attempt,transform,*,in_work=False):
        with self.work_factory() as work:
            turn=self._guard(work,execution,frame)
            row=work.states.get(turn.session_id,"director",work_id(turn.turn_id),for_update=True)
            if row is None:raise DirectorConflict("Director work disappeared")
            record=DirectorRun.model_validate(row.payload)
            if record.attempt_id!=attempt or record.execution_id!=turn.execution_id:
                raise DirectorConflict("Director attempt no longer owns its work")
            result=transform(record,work) if in_work else transform(record)
            from src_test.service.harness.runtime_budget import increased
            if increased(record,result) and not self.runtime_budget.allow_in(work,turn.session_id,turn.turn_id,
                    candidate_key=work_id(turn.turn_id),candidate=result,create=True):
                result=terminal(record,"exhausted","turn_budget_or_deadline")
            work.states.put(turn.session_id,"director",work_id(turn.turn_id),result.model_dump(mode="json"),expected_version=row.version)
            work.commit()
            return result

    def _reserve_model(self,execution,frame,attempt,messages,tools=None):
        count=len(encoded(messages))+len(encoded(self.tools if tools is None else tools))
        def reserve(record):
            limits=record.profile.limits
            if (used(record,"reserved_calls")>=limits.max_model_calls or count>limits.max_input_chars
                    or used(record,"total_input_chars")+count>limits.max_total_input_chars):
                return terminal(record,"exhausted","model_or_input_budget")
            if record.status!="running":raise DirectorBusy("model reservation is still outstanding")
            call_id="call-"+uuid4().hex
            return changed(record,status="calling",active_call_id=call_id,reserved_calls=record.reserved_calls+1,
                total_input_chars=record.total_input_chars+count,trace=(*record.trace,
                    DirectorTrace(kind="model_reserved",digest=digest(messages),code=call_id)))
        return self._update(execution,frame,attempt,reserve)

    def _reply(self,execution,frame,attempt,call_id,reply,code="received"):
        def save(record):
            if record.active_call_id!=call_id:raise DirectorConflict("model response belongs to another reservation")
            return changed(record,status="running",active_call_id=None,trace=(*record.trace,
                DirectorTrace(kind="model_reply",digest=digest(reply.model_dump(mode="json")) if reply else digest(code),
                    code=code,input_tokens=reply.input_tokens if reply else None,output_tokens=reply.output_tokens if reply else None)))
        return self._update(execution,frame,attempt,save)

    def _repair(self,execution,frame,attempt,paths):
        paths=tuple(dict.fromkeys(str(p).strip()[:128] or "draft" for p in paths))[:12]
        def repair(record):
            if used(record,"revisions")>=record.profile.limits.max_revisions:
                return terminal(changed(record,validation_paths=paths),"exhausted","revision_budget")
            return changed(record,revisions=record.revisions+1,validation_paths=paths,trace=(*record.trace,
                DirectorTrace(kind="validation",digest=digest(paths),code="candidate_requires_revision")))
        return self._update(execution,frame,attempt,repair)

    def _tool(self,execution,frame,attempt,call,exposure,*,scope=None,offered=None,proposal_last=True,
              skill_actions=None,loaded_skills=frozenset()):
        by_name = {tool["name"]: tool for tool in (self.tools if offered is None else offered)}
        spec = by_name.get(call.name)
        def reserve(record):
            if used(record,"tool_calls")>=record.profile.limits.max_tool_calls:return terminal(record,"exhausted","tool_budget")
            return changed(record,tool_calls=record.tool_calls+1,trace=(*record.trace,
                DirectorTrace(kind="tool_reserved",digest=digest(call.model_dump(mode="json")),
                    code=call.name if call.name in by_name else "tool_not_allowed")))
        record=self._update(execution,frame,attempt,reserve)
        if record.status=="exhausted":return record,None
        if frame.event_reference_aliases:
            call = call.model_copy(update={"arguments": resolve_event_references(call.arguments, frame.event_reference_aliases)})
        value_evidence = None
        route_binding = None
        argument_path = ()
        public_validated = False
        if call.name in self.action_names:
            if scope is None:
                return self._action_tool(execution,frame,attempt,call,exposure)
        try:
            if scope is not None:
                if call.name not in by_name:
                    raise ActionRejected("tool_not_available_in_this_request")
                if not proposal_last:
                    raise ActionRejected("proposal_must_be_last")
                definition = scope.active[call.name]
                if call.name in ("run_skill_action", "run_action"):
                    command = definition[0].model_validate(call.arguments)
                    definition = skill_actions.get(command.action) if skill_actions is not None else None
                    if definition is None:
                        if scope.all_skills and any(command.action in scope.extra.get(name, {})
                                                    for name in loaded_skills):
                            raise ActionRejected("skill_action_unavailable_in_this_room")
                        raise ActionRejected("skill_action_unavailable_load_skill_first")
                    call = call.model_copy(update={"name": command.action, "arguments": command.arguments})
                    spec = specs({call.name: definition})[0]
                    argument_path = ("arguments",)
                if call.name in {"check", "combat_check", "resource_check", "hidden_check", "propose_turn", *RESOURCE_ACTIONS}:
                    return self._action_tool(execution,frame,attempt,call,exposure,scope=scope,spec=spec,definition=definition,
                                             argument_path=argument_path)
                request = definition[0].model_validate(call.arguments)
                public_validated = True
                if call.name in ("load_skill", "skill"):
                    data = scope.load(request)
                elif call.name == "run_script":
                    if self.tool_contracts_v2:
                        entry = scope.scripts.entries.get(request.script)
                        if entry is not None and entry[0].skill in loaded_skills and entry[0].skill in scope.operation_skills:
                            public_validated = False
                            spec = {"parameters": entry[0].arguments.model_json_schema()}
                            argument_path = ("arguments",)
                            entry[0].arguments.model_validate(request.arguments)
                            public_validated = True
                    data = scope.scripts.run(scope, execution.claim, request, loaded_skills)
                elif call.name == "find_scene_route":
                    from src_test.service.harness.scene_routes import query_route
                    route_binding, data = query_route(self.contexts, execution.claim, frame.binding, request.scene_name)
                elif call.name == "read_skill_reference":
                    if scope.dsh_skills and request.name.replace("-", "_") not in loaded_skills:
                        raise ActionRejected("skill_reference_not_available")
                    data = scope.skill_reference(request)
                elif call.name in ("prepare_state", "prepare_progress") or call.name in ATOMIC_PREPARATIONS:
                    data = prepare(scope, call.name, request)
                else:
                    result = scope.read(execution.claim,call.name,request)
                    exposure.tool(result.kind,result,require_excerpt_text=self.semantic_version >= 6)
                    if call.name == "read_investigator_value" and self.direct_investigator_value:
                        value_evidence = InvestigatorValueEvidence(character_id=record.character_id,
                            field_kind=request.kind, key=request.key, text=result.data["text"])
                    if self.semantic_version >= 6:
                        data = (scope.memory_source_view(result.data) if result.kind == "memory_sources"
                                else read_material(result, frame=frame, routing_hints=self.tool_contracts_v2))
                    else:
                        data = short_read_result(result)
                payload = {"status":"ok","result":data}
            elif call.name == "load_skill" and self.progress_skill is not None:
                request = LoadSkillQuery.model_validate(call.arguments)
                payload = {"status": "ok", "result": {
                    "material_kind": "director_skill_instructions",
                    "name": request.name, "instructions": self.progress_skill,
                }}
            else:
                result=invoke_model_read(self.contexts,execution.claim,frame.binding,call.name,call.arguments,
                                         scoped=self.semantic_version >= 3,protect=self.protect_actor_data)
                exposure.tool(call.name,result)
                view = semantic_query_view if self.semantic_version >= 2 else query_view
                payload={"status":"ok","result":view(result) if self.semantic_view else result.model_dump(mode="json")}
        except ContextBudgetExceeded:
            if self.tool_contracts_v2:
                from src_test.service.harness.tool_contracts import budget_feedback
                payload = budget_feedback(call.name, room=frame.data.get("tool_contract_mode") == "room_materials")
            else:
                payload={"status":"rejected","code":"query_budget_exceeded_use_smaller_range_or_page"}
        except ValidationError as error:
            if self.tool_contracts_v2:
                from src_test.service.harness.tool_contracts import argument_feedback, conversion_feedback
                payload = conversion_feedback() if public_validated else argument_feedback(error,spec,
                    tool=call.name, prefix=argument_path)
            else:
                payload=invalid_arguments(error,spec)
        except ActionRejected as error:
            payload={"status":"rejected","code":error.code}
            if isinstance(error, SceneNameRejected):
                payload["instruction"] = error.instruction
            if error.code in ("skill_action_unavailable_in_this_room", "skill_script_unavailable_in_this_room"):
                payload["instruction"] = "请按回包中本房间可用的资源继续主持。"
            elif scope is not None and scope.dsh_skills and error.code in (
                    "skill_action_unavailable_load_skill_first", "skill_script_unavailable_load_skill_first",
                    "skill_reference_not_available"):
                payload["instruction"] = "先调用 skill 加载对应指引，再根据上一个回包的资源说明选择。"
            elif error.code == "skill_action_unavailable_load_skill_first":
                payload["instruction"] = "先加载相应 Skill，再从它上一轮返回的 available_actions 中选择。"
            elif error.code == "skill_script_unavailable_load_skill_first":
                payload["instruction"] = "先加载相应 Skill，再调用它上一轮返回的 available_scripts。"
        except ContextError as error:
            if self.tool_contracts_v2:
                from src_test.service.harness.tool_contracts import read_feedback
                payload = read_feedback(error, tool=call.name)
            else:
                payload=read_rejection(error)
        def retain_read(current):
            evidence = current.investigator_value_evidence
            if value_evidence is not None and payload["status"] == "ok" and value_evidence not in evidence:
                evidence = (*evidence, value_evidence)
            routes = current.scene_routes
            if route_binding is not None and payload["status"] == "ok":
                routes = {**routes, data["route_ref"]: route_binding}
            return changed(current, exposure=exposure.record(), investigator_value_evidence=evidence, scene_routes=routes, trace=(
                *current.trace, DirectorTrace(kind="tool_result", digest=digest(payload),
                    code="read_ok" if payload["status"] == "ok" else "read_rejected")))

        record=self._update(execution,frame,attempt,retain_read)
        return record,{"role":"tool","tool_call_id":call.id,
                       "content":encoded(project_event_references(payload, frame.event_reference_aliases))}

    def _action_tool(self,execution,frame,attempt,call,exposure,*,scope=None,spec=None,definition=None,argument_path=()):
        payload={}
        public_validated = False
        def apply(record,work):
            nonlocal payload, public_validated
            name, args = call.name, call.arguments
            if scope is not None:
                request = definition[0].model_validate(args)
                public_validated = True
                if name == "propose_turn":
                    updated,result = propose(self.actions,work,frame,record,scope,request)
                elif name == "hidden_check":
                    if not any(row["id"] == request.rule for row in frame.data.get("authorized_hidden_checks", ())):
                        raise ActionRejected("hidden_check_rule_not_provided")
                    updated, result = self.actions.hidden_in(work, frame, record, request.rule)
                elif scope.confirm:
                    if name in RESOURCE_ACTIONS:
                        request = ResourceParameters.model_validate(request.resource_arguments())
                        name = "resource_check"
                    _, args = check_request(record, name, request, guided=True)
                    explanation = None
                    if self.semantic_version >= 24:
                        explanation = RollExplanation(goal=request.goal, reason=getattr(request, "reason", None),
                            pushed_from=getattr(request, "pushed_from", None), risk=getattr(request, "risk", None),
                            push=getattr(request, "push", False))
                    updated, result = self.actions.guided_in(work, frame, record, args, explanation=explanation,
                        required=getattr(request, "required", False), enforce_required=self.semantic_version >= 25)
                else:
                    name,args = check_request(record,name,request)
                    guard_cancelled_plan(work,record,args)
                    updated,result = self.actions.invoke_in(work,frame,record,name,args)
                    if updated.status == "waiting_input":
                        result = {"ref":args["action_key"],"status":"waiting_input"}
                    elif name == "request_check_confirmation":
                        result = {"ref":args["action_key"], "decision":result["decision"]}
            else:
                updated,result=self.actions.invoke_in(work,frame,record,name,args)
            if self.semantic_view and "calculation" in result:
                calculation = check_view(result["calculation"])
                if self.semantic_version >= 6:
                    result = calculation_result(calculation)
                else:
                    result = {"calculation": (semantic_check(calculation) if self.semantic_version >= 2 else calculation),
                              "world_effect_applied": False}
            payload={"status":"ok","result":result}
            return changed(updated,trace=(*updated.trace,DirectorTrace(kind="tool_result",digest=digest(payload),code="capability_ok")))
        try:
            record=self._update(execution,frame,attempt,apply,in_work=True)
            exposure.values=Exposure.from_record(record.exposure).values
        except (ValidationError,ActionRejected,CheckConflict,UnsupportedRule,SettlementConflict,MemoryConflict,GameplayError) as error:
            # The failed transaction has fully rolled back before saving rejection.
            code=error.code if isinstance(error,(ActionRejected,ConstraintViolation)) else "invalid_or_unavailable_capability"
            if self.tool_contracts_v2:
                if isinstance(error, GameplayError):
                    code = error.code
                elif isinstance(error, UnsupportedRule):
                    code = "unsupported_rule"
            payload=invalid_arguments(error,spec or next((s for s in self.tools if s['name']==call.name),None)) if isinstance(error,ValidationError) else {
                "status":"rejected","code":code,
                "instruction":"本次操作已回滚。对照当前 schema、全部保存的计算及引用范围修正；已有计算时用普通结算，不可用无效果回复跳过。"}
            if self.tool_contracts_v2 and isinstance(error, ValidationError):
                from src_test.service.harness.tool_contracts import argument_feedback, conversion_feedback
                payload = conversion_feedback() if public_validated else argument_feedback(error, spec,
                    tool=call.name, prefix=argument_path)
            if scope is not None and not isinstance(error,ValidationError):
                facts_field = "settlement" if scope.single_settlement else "events"
                payload["instruction"] = ("本次操作未应用。证据只能用已经提供或读过的引用。已有检定时在 "
                                          f"propose_turn 的 {facts_field} 中写明有依据的事实与检定结果。")
                if code == "evidence_reference_not_read_or_ambiguous":
                    payload["instruction"] = ("用摘录 ID、已发生记录 ID 或 check_id 作证据。"
                                              "原文文档 ID 与检定恢复 ref 不可引用。")
                    provided = exposure.record()
                    payload["available_evidence"] = {key: values[:8] for key, values in (
                        ("excerpts", provided.source_excerpt_ids),
                        ("checks", provided.check_ids), ("history", provided.event_ids)) if values}
                elif code == "reply_needs_source_events":
                    payload["instruction"] = ("记录本轮实际发生的事实，或在 evidence 中补入支持结算的既有发生记录。"
                                              if scope.shared_settlement else
                                              "有多条拟发生事实时，在 reply_from 中列出正文依据的 e1、e2 等位置。")
                elif code == "single_player_reply":
                    payload["instruction"] = ("用 propose_turn 的 reply 提交一份完整正文。" if scope.shared_settlement else
                                              "用 propose_turn 的 reply 提交一份完整正文，并用 reply_from 关联依据。")
                elif code == "shared_evidence_required":
                    payload["instruction"] = "将支持整份提案的原文或已发生记录 ID 放入 evidence。"
                elif code == "choose_executed_check_for_rule_result":
                    payload["instruction"] = "用规则结果的 check_id 指定本轮真实执行的检定。"
                elif scope.stable and code in ("state_change_needs_occurrence", "occurrence_reference_not_read"):
                    payload["instruction"] = "状态和正文引用已读的发生记录，或用 e1 等引用提案中在前的事实。剧本摘录可支持事实，但不能充当发生记录。"
                elif code == "check_plan_cancelled_this_turn":
                    payload["instruction"] = "玩家已取消本轮的同一检定方案。保留检定结果未定，直接提交有独立依据的回应。"
                elif code == "check_plan_already_bound_to_public_confirmation":
                    payload["instruction"] = ("本轮同一方案已有公开确认，沿用原确认的实际决定。"
                        "若已取消，不再改写行动或重新申请本轮同一检定；保留未掷骰和此前结果，提交承接取消的事实与正文。"
                        "若仍待选择，等待原请求；不得改走暗骰。")
                elif self.tool_contracts_v2:
                    from src_test.service.harness.tool_contracts import capability_instruction
                    payload["instruction"] = capability_instruction(code)
            if isinstance(error, SceneNameRejected):
                payload["instruction"] = error.instruction
            if self.semantic_version >= 17 and call.name == "check" and isinstance(error, PercentileTargetUnavailable):
                payload.update(code="check_target_unavailable", field=error.field,
                               instruction="该检定目标未配置有效数值。本次没有发起确认，也没有掷骰。")
                if error.suggested_key:
                    payload["suggested_key"] = error.suggested_key
                    payload["instruction"] += "若仍需这项检定，使用回包给出的准确标识重新发起玩家确认。"
            record=self._update(execution,frame,attempt,lambda r:changed(r,trace=(*r.trace,
                DirectorTrace(kind="tool_result",digest=digest(payload),code="capability_rejected"))))
        return record,{"role":"tool","tool_call_id":call.id,
                       "content":encoded(project_event_references(payload, frame.event_reference_aliases))}

    def run(self,execution,*,retry_failed=False,turn_scope=None):
        options = {"include_critical_events": True} if self.progress_skill is not None else {}
        if self.semantic_version >= 3:
            options["include_investigator_conditions"] = True
        if self.semantic_version >= 7:
            options["include_hidden_checks"] = True
        if self.semantic_version >= 22:
            options["include_turn_summaries"] = True
        if self.semantic_version >= 23:
            options["include_short_event_references"] = True
        if self.semantic_version >= 30:
            options["include_inline_history_references"] = True
        if self.semantic_version >= 27:
            options["include_scene_names"] = True
        if self.semantic_version >= 28:
            options["include_scene_connections"] = True
        if self.semantic_version >= 33:
            options["include_scene_routes"] = True
        if self.semantic_version >= 34:
            options["visited_scene_routes_only"] = True
        if self.tool_contracts_v2:
            options["include_tool_contract_guidance"] = True
        frame = self.contexts.build(execution.claim, **options)
        if frame.messages[0]["content"]!=self.context_prompt:
            raise DirectorConflict("context prompt changed; create a new pinned Runner")
        visible = director_view(frame) if self.semantic_view else None
        if self.semantic_version >= 4:
            visible = compact_view(visible)
        exposure=Exposure();exposure.initial(frame, visible=visible)
        record=self._start(execution,frame,exposure,retry_failed)
        if record.profile != self.profile:
            # Hand-off, built on demand: one Runner for the stored composition, never a ladder.
            # The built Runner does not hand off again -- it either matches the record or the
            # record is refused, which is what keeps this from recursing.
            if not self.resume:
                raise DirectorConflict("stored Director work has another input or profile")
            previous = self._resume_runner(record.profile)
            return previous.run(execution, retry_failed=retry_failed)
        if record.status!="running":return record
        attempt=record.attempt_id
        pending = record.pending_roll_id
        prefix = None
        resolved = None
        if self.semantic_version >= 7 and record.pending_roll_id is not None:
            if self.confirmation_prefixes is not None:
                prefix = self.confirmation_prefixes.take(record)

            def resolve(current, work):
                nonlocal resolved
                updated, resolved = self.actions.resume_guided_result_in(work, frame, current)
                return updated

            record = self._update(execution, frame, attempt, resolve, in_work=True)
            if record.status != "running":
                return record
            frame = self.contexts.build(execution.claim, **options)
            visible = compact_view(director_view(frame))
            exposure = Exposure.from_record(record.exposure)
        scope = (TurnTools(frame, self.contexts, self.progress_skill, material=self.semantic_version >= 6,
                           confirm=self.semantic_version >= 7, workflow=self.semantic_version >= 8,
                           packages=self.skill_packages, atomic=self.semantic_version >= 10,
                           stable=self.semantic_version >= 11, scripts=self.scripts,
                           dsh_skills=self.semantic_version >= 13, all_skills=self.semantic_version >= 14,
                           separate_prompt=self.semantic_version >= 15, single_reply=self.semantic_version >= 19,
                           single_settlement=self.semantic_version >= 20, shared_settlement=self.semantic_version >= 21,
                           contracts_v2=self.tool_contracts_v2, finished_scene=self.semantic_version >= 28,
                           history_references=self.semantic_version >= 30)
                 if self.semantic_version >= 5 else None)
        if scope is not None:
            if self.semantic_version >= 24:
                scope.active.update(EXPLAINED_CHECK_TOOL)
            if self.semantic_version >= 25:
                scope.active.update(REQUIRED_CHECK_TOOL)
            if self.semantic_version >= 26:
                scope.active.update(AGENT_CHECK_TOOL)
            if self.semantic_version >= 22:
                scope.active.update(MARKDOWN_FINISHED_SCENE_TOOL if self.semantic_version >= 32 else
                                    FINISHED_SCENE_TOOL if self.semantic_version >= 28 else
                                    NAMED_SETTLEMENT_TOOL if self.semantic_version >= 27 else BRIEF_SETTLEMENT_TOOL)
            if self.semantic_version >= 33:
                scope.active.update(ROUTED_SCENE_TOOLS)
            if not self.mount_runtime_knowledge:
                scope.active.pop("runtime_knowledge", None)
            if not self.mount_memory:
                scope.active.pop("run_script", None)
                scope.available.discard("memory")
                scope.operation_skills.discard("memory")
            if not self.mount_knowledge_sharing:
                scope.available.discard("knowledge_sharing")
                scope.operation_skills.discard("knowledge_sharing")
            if self.direct_investigator_value:
                scope.available.discard("investigator_value")
                scope.operation_skills.discard("investigator_value")
                scope.active.update(INVESTIGATOR_VALUE_TOOL)
            if self.tool_contracts_v2:
                from src_test.service.harness.tool_contracts import CHECK, REQUEST_CHECK, declarations
                scope.active = declarations(scope.active, room=frame.data.get("tool_contract_mode") == "room_materials",
                                            history_references=self.semantic_version >= 30,scene=bool(frame.data.get("scene_mode")))
                scope.active["check"] = CHECK if self.semantic_version >= 26 else REQUEST_CHECK
        if visible is None:
            messages = [dict(m) for m in frame.messages]
            messages[0]["content"] += "\n" + self.prompt
            if self.protect_actor_data:
                messages[1]["content"] = encoded(without_investigator_sheet(frame.data))
        else:
            packet = visible
            if self.semantic_version >= 2:
                render = (material_packet if self.semantic_version >= 6 else
                          compact_packet if self.semantic_version >= 4 else semantic_packet)
                packet = render(frame, visible, bindings=record.action_bindings,
                                separate_keeper_notes=self.semantic_version >= 17)
            if self.semantic_version >= 22:
                packet.pop("active_character_knowledge", None)
                packet["recent_occurrences"] = brief_turn_history(frame, packet, inline_references=self.semantic_version >= 30)
            if "room_material_directory" in frame.data:
                packet["room_material_directory"] = frame.data["room_material_directory"]
            if record.investigator_value_evidence:
                packet["investigator_value_reads"] = [row.text for row in record.investigator_value_evidence]
            if frame.event_reference_aliases:
                packet = project_event_references(packet, frame.event_reference_aliases)
            if scope is not None:
                refs = packet.setdefault("references", {})
                checks = refs.pop("confirmed_check_arguments_by_action_key", {})
                if checks:
                    refs["confirmed_checks"] = list(checks)
                if not scope.dsh_skills:
                    refs["skills"] = scope.skill_index()
            if self.semantic_version >= 7 and frame.data.get("authorized_hidden_checks"):
                packet["authorized_hidden_checks"] = [
                    f"[{row['id']}] {row['purpose']}。触发条件：{row['trigger']}。"
                    f"玩家可知：{row['player_view']}。原文 {'、'.join(row['source_refs'])}"
                    for row in frame.data["authorized_hidden_checks"]]
            catalog = scope.skill_catalog() if scope is not None and scope.dsh_skills else None
            content = (director_input(packet, catalog, semantic=self.semantic_version >= 17)
                       if self.semantic_version >= 16 else encoded(packet))
            messages = [{"role": "system", "content": self.prompt}, {"role": "user", "content": content}]
            if catalog and self.semantic_version < 16:
                messages.append({"role": "user", "content": catalog})
        if scope is None:
            messages[0]["content"]+="\nJSON Schema:\n"+encoded((DirectorConclusion if self.actions else DirectorDraft).model_json_schema())
        if record.validation_paths:
            messages.append({"role":"user","content":encoded(director_validation_feedback(record,actions=bool(self.actions))
                            if scope is None else {"issues":record.validation_paths,"instruction":"用 propose_turn 提交完整候选。"})})
        if self.actions and record.action_bindings and self.semantic_version < 2:
            messages.append({"role":"user","content":encoded({"harness_action_bindings_not_history":{
                key:(fields(value.model_dump(mode="json"), "plan", "hidden", "opportunity_id")
                     if self.semantic_view else value.model_dump(mode="json"))
                for key,value in record.action_bindings.items()},
                "instruction":"恢复时复用同一行动键；请求和确认不等于成功，真实结果见当前计算记录。"})})
        if self.actions and record.review_feedback and self.semantic_version >= 6:
            feedback = render_revision(record.review_feedback, names_from(frame), grouped=self.semantic_version >= 19,
                                       compact=self.semantic_version >= 20, shared=self.semantic_version >= 21,
                                       plain_labels=record.review_feedback.candidate_labels == "plain",
                                       candidate_version=record.review_feedback.candidate_version)
            feedback = project_event_references(feedback, frame.event_reference_aliases)
            messages.append({"role": "user", "content": (review_notice(feedback) if self.semantic_version >= 17
                else encoded({"review_feedback": feedback}))})
        elif self.actions and record.review_feedback:
            feedback = revision_feedback(record)
            if self.semantic_view:
                issue = feedback["review_feedback_not_history"]
                feedback["review_feedback_not_history"] = fields(issue, "summary", "issues")
                if issue.get("proposal") is not None:
                    feedback["review_feedback_not_history"]["proposal"] = proposal_view(issue["proposal"])
                feedback["harness_proposal_lifecycle"].pop("superseded_proposal_hash")
            if scope is not None:
                feedback = {"review_feedback":feedback["review_feedback_not_history"],
                            "instruction":"按审阅问题修改事实和正文，再用 propose_turn 重新提交完整候选。"}
            messages.append({"role":"user","content":encoded(feedback)})
        seen_tool_ids=set()
        budget_position=None
        fixed_offered = specs(scope.active) if scope is not None and scope.stable else None
        prefix_signature = (confirmation_signature(scope, packet, fixed_offered, record)
                            if self.confirmation_prefixes is not None else None)
        if self.semantic_version >= 12 and pending is not None:
            resumed = False
            result = (calculation_result(check_view(resolved["calculation"]))
                      if "calculation" in resolved else resolved)
            if prefix is not None and prefix.signature == prefix_signature:
                continuation = [*prefix.messages, {"role": "tool", "tool_call_id": prefix.call_id,
                                                  "content": encoded({"status": "ok", "result": result})}]
                count = len(encoded(continuation)) + len(encoded(fixed_offered))
                if (count <= record.profile.limits.max_input_chars
                        and used(record,"total_input_chars") + count <= record.profile.limits.max_total_input_chars
                        and prefix.restore_scope(scope)):
                    for key, values in prefix.exposure.model_dump().items():
                        exposure.values[key].update(values)
                    messages, seen_tool_ids = continuation, set(prefix.tool_ids)
                    resumed = True
            if not resumed and self.semantic_version >= 26:
                text = check_line(result) if "check_id" in result else result.get("text")
                if text:
                    messages.append({"role": "user", "content": "## 本轮检定确认处理结果\n" + text})
            trace = DirectorTrace(kind="confirmation_resume", digest=digest(pending),
                                  code="prefix_reused" if resumed else "packet_rebuilt")
            record = self._update(execution, frame, attempt, lambda r: changed(
                r, exposure=exposure.record(), trace=(*r.trace, trace)))
        while True:
            execution.heartbeat(ttl_seconds=self.ttl_seconds,checkpoint_refs={"director_work_id":work_id(record.turn_id)})
            if self.actions and not self.semantic_view:
                budget_position=place_execution_budget(messages,record,self.limits,budget_position)
            offered = fixed_offered or (specs(scope.active) if scope is not None else self.tools)
            record=self._reserve_model(execution,frame,attempt,messages,offered)
            if record.status=="exhausted":return record
            call_id=record.active_call_id
            try:
                reply=self.model.respond(messages,offered)
                reply=validated_reply(reply)
                if len(encoded(reply.model_dump(mode="json")))>self.limits.max_output_chars:
                    raise DirectorProtocolError("model reply exceeds output budget")
            except DirectorModelUnavailable:
                return self._update(execution,frame,attempt,lambda r:terminal(r,"failed","model_unavailable"))
            except DirectorModelError as error:
                code=error.code
                return self._update(execution,frame,attempt,lambda r:terminal(r,"failed",code))
            except (DirectorProtocolError,ValidationError) as error:
                execution.heartbeat(ttl_seconds=self.ttl_seconds)
                code = error.trace_code if isinstance(error, DirectorProtocolError) else "invalid_model_protocol"
                self._reply(execution,frame,attempt,call_id,None,code)
                record=self._repair(execution,frame,attempt,("model_reply.invalid_protocol",))
                if record.status=="exhausted":return record
                messages.append({"role":"user","content":encoded(director_validation_feedback(record,actions=bool(self.actions))
                                if scope is None else {"instruction":"按当前工具参数格式重新调用，完成时使用 propose_turn。"})})
                continue
            execution.heartbeat(ttl_seconds=self.ttl_seconds)
            record=self._reply(execution,frame,attempt,call_id,reply)
            messages.append(assistant_message(reply))
            if reply.tool_calls:
                ids=[call.id for call in reply.tool_calls]
                if len(ids)!=len(set(ids)) or seen_tool_ids.intersection(ids):
                    return self._update(execution,frame,attempt,lambda r:terminal(r,"failed","duplicate_tool_call_id"))
                seen_tool_ids.update(ids)
                skill_actions = scope.skill_actions.copy() if scope is not None and scope.stable else None
                loaded_skills = frozenset(scope.loaded) if self.scripts is not None else frozenset()
                for call in reply.tool_calls:
                    execution.heartbeat(ttl_seconds=self.ttl_seconds)
                    proposal_last = call.name != "propose_turn" or call is reply.tool_calls[-1]
                    record,result=self._tool(execution,frame,attempt,call,exposure,scope=scope,offered=offered,
                                             proposal_last=proposal_last,skill_actions=skill_actions,
                                             loaded_skills=loaded_skills)
                    if (prefix_signature is not None and record.status == "waiting_input" and call.name == "check"
                            and call is reply.tool_calls[-1] and not scope.prepared
                            and len(encoded(messages)) <= self.limits.max_input_chars):
                        self.confirmation_prefixes.save(record, ConfirmationPrefix.capture(
                            prefix_signature, messages, call.id, seen_tool_ids, scope, record))
                    if record.status in ("exhausted","waiting_input","draft_ready"):return record
                    messages.append(result)
                continue
            if scope is not None:
                messages[-1]["content"] = ""
                record=self._repair(execution,frame,attempt,("propose_turn_required",))
                if record.status=="exhausted":return record
                messages.append({"role":"user","content":"请调用 propose_turn 提交可审阅的本轮候选。"})
                continue
            try:
                value=json.loads(reply.content)
                if self.actions:
                    draft,paths=self.actions.conclusion(record,value)
                else:
                    draft,paths=DirectorDraft.model_validate(value),()
                if draft is not None:
                    paths=(*paths,*exposure.validate(draft,frame))
                    if self.actions:paths=(*paths,*self.actions.final_paths(record,draft,frame))
            except (ValueError,RecursionError) as error:
                paths=tuple(".".join(str(x) for x in e["loc"]) for e in error.errors()) if isinstance(error,ValidationError) else ("final_json_object_required",)
                draft=None
            if paths:
                messages[-1]["content"]=""  # Keep private transport reasoning; discard invalid candidate prose.
                record=self._repair(execution,frame,attempt,paths)
                if record.status=="exhausted":return record
                messages.append({"role":"user","content":encoded(director_validation_feedback(record,actions=bool(self.actions)))})
                continue
            return self._update(execution,frame,attempt,lambda r:terminal(changed(r,exposure=exposure.record(),validation_paths=()),
                "draft_ready",None,draft=draft))
