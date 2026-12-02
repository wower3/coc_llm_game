"""Bounded native read-tool loop. Durable work never becomes game truth here."""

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
from . import prompt_source
from .atomic_tools import ATOMIC_PREPARATIONS, BASIC_ATOMIC, RESOURCE_ACTIONS
from .confirmation_prefix import ConfirmationPrefix, ConfirmationPrefixes, confirmation_signature
from .context_manager import ContextManager
from .model_messages import assistant_message, encoded, validated_reply
from .input_sections import check_line, director_input, review_notice
from .tool_feedback import (
    director_validation_feedback, invalid_arguments, read_rejection, place_execution_budget, revision_feedback,
)
from .investigator_context import invoke_model_read, scoped_record_tools, without_investigator_sheet
from .compact_input import compact_packet, compact_view
from .material_view import brief_turn_history, calculation_result, material_packet, names_from, read_material
from .review_items import render_revision
from .short_actions import check_request, guard_cancelled_plan, prepare, propose
from .scene_names import SceneNameRejected
from .short_tools import (
    AGENT_CHECK_TOOL, ATOMIC_EXTRA, BASE, BRIEF_SETTLEMENT_TOOL, FINISHED_SCENE_TOOL, MARKDOWN_FINISHED_SCENE_TOOL, ROUTED_SCENE_TOOLS, NAMED_SETTLEMENT_TOOL, CONFIRM_BASE, CONFIRM_EXTRA, DSH_SKILL_BASE, EXTRA, HIDDEN_TOOL, INVESTIGATOR_VALUE_TOOL,
    EXPLAINED_CHECK_TOOL, REQUIRED_CHECK_TOOL, LIMITED_RESOURCE_TOOLS, MATERIAL_BASE, MATERIAL_EXTRA,
    PACKAGED_BASE, PublicMagicCheck, ResourceParameters, SCRIPT_TOOL, SEPARATE_PROMPT_BASE, SETTLEMENT_PROMPT_BASE,
    SHARED_SETTLEMENT_PROMPT_BASE, SKILL_CATALOG_REMINDER,
    SKILL_GUIDANCE, SKILL_REFERENCE, STABLE_BASE, TIME_ACTIONS,
    TurnTools, WORKFLOW_BASE,
    short_read_result, specs,
)
from .skill_packages import SCRIPT_SKILL_ROOT, STABLE_SKILL_ROOT, atomic_skill_packages, dsh_skill_packages, load_skill_packages
from src_test.domain.game.capabilities import GameplayError
from .director_exposure import Exposure
from .event_references import project_event_references, resolve_event_references
from .semantic_view import (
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
                 legacy_ladder=True):
        from .runtime_budget import RuntimeBudget
        self.runtime_budget=runtime_budget or RuntimeBudget()
        self.work_factory,self.model=work_factory,model
        self.contexts=contexts or ContextManager(work_factory)
        self.actions=actions
        self.action_names={t["name"] for t in actions.tool_specs()} if actions else set()
        self.tools=(*self.contexts.tool_specs(),*(actions.tool_specs() if actions else ()))
        self.limits=DirectorLimits.model_validate((limits or DirectorLimits()).model_dump())
        self.prompt=(Path(__file__).with_name("prompts")/"director_decide.md").read_text(encoding="utf-8")
        if actions:
            self.prompt+="\n"+(Path(__file__).with_name("prompts")/"director_actions.md").read_text(encoding="utf-8")
        self.context_prompt=self.contexts.prompt_text
        self.profile=DirectorProfile(model=model.model,configuration_hash=model.configuration_hash,
            prompt_hash=digest({"context":self.context_prompt,"director":self.prompt}),tools_hash=digest(self.tools),
            schema_hash=digest((DirectorConclusion if actions else DirectorDraft).model_json_schema()),limits=self.limits)
        self.progress_skill = None
        self.previous_profile = None
        if enable_progress_skill:
            self.previous_profile = self.profile
            skill_file = Path(__file__).with_name("prompts") / "critical_progress_check.md"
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
        # Snapshot source: the ladder below exists to produce prompt/tools/skills/identity, and a
        # frozen directory already holds the result. Loading it lets the ladder be skipped without
        # moving it yet. Two switches are needed, not one: `semantic_view` guards the first half,
        # but the mounting block that follows sits at function level and still tests the version
        # numbers, so the version is parked at 0 for the duration and restored right after.
        if semantic_view and prompt_source.using_snapshot():
            self._from_snapshot(reuse_confirmation_prefix=reuse_confirmation_prefix,
                                mount_runtime_knowledge=mount_runtime_knowledge, mount_memory=mount_memory,
                                mount_knowledge_sharing=mount_knowledge_sharing,
                                direct_investigator_value=direct_investigator_value)
            self._frozen_version = (self.semantic_version, self.tool_contracts_v2)
            self.semantic_version = 0
            self.tool_contracts_v2 = False
            semantic_view = False
        if semantic_view:
            self.pre_view_profile = self.profile
            self.prompt = (Path(__file__).with_name("prompts") / "director_semantic.md").read_text(encoding="utf-8")
            if self.progress_skill is not None:
                self.prompt += "\n" + PROGRESS_CHECK_PROMPT
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "director-semantic-1", "prompt": self.prompt,
                                       "progress_skill": self.progress_skill}),
            })
            if self.semantic_version >= 2:
                self.previous_semantic_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "semantic_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "director-semantic-2", "prompt": self.prompt,
                                           "progress_skill": self.progress_skill}),
                })
            if self.semantic_version >= 3:
                self.pre_actor_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "investigator_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.tools = scoped_record_tools(self.tools)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "director-semantic-3", "prompt": self.prompt,
                                           "progress_skill": self.progress_skill}),
                    "tools_hash": digest(self.tools),
                })
            if self.semantic_version >= 4:
                self.pre_compact_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "compact_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "director-semantic-4", "prompt": self.prompt,
                                           "progress_skill": self.progress_skill}),
                })
            if self.semantic_version >= 5:
                self.pre_short_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "director_short_tools.md").read_text(encoding="utf-8")
                self.tools = specs(BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest([self.prompt, self.progress_skill, SKILL_GUIDANCE]),
                    "tools_hash": digest([self.tools, {name: specs(group) for name, group in EXTRA.items()},
                                          specs(LIMITED_RESOURCE_TOOLS)]),
                    "schema_hash": digest("compact_propose_turn_terminal"),
                })
            if self.semantic_version >= 6:
                self.pre_material_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "material_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.tools = specs(MATERIAL_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-material-6", self.prompt, self.progress_skill, SKILL_GUIDANCE]),
                    "tools_hash": digest([self.tools, {name: specs(group) for name, group in MATERIAL_EXTRA.items()},
                                          specs(LIMITED_RESOURCE_TOOLS)]),
                })
            if self.semantic_version >= 7:
                self.pre_confirm_profile = self.profile
                guidance = Path(__file__).with_name("prompts")
                self.prompt = (guidance / "director_confirmed_rolls.md").read_text(encoding="utf-8")
                self.prompt += "\n" + (guidance / "material_input.md").read_text(encoding="utf-8")
                self.tools = specs(CONFIRM_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-confirm-7", self.prompt, self.progress_skill, SKILL_GUIDANCE]),
                    "tools_hash": digest([self.tools, specs(HIDDEN_TOOL), PublicMagicCheck.model_json_schema(),
                                          {name: specs(group) for name, group in CONFIRM_EXTRA.items()},
                                          specs(LIMITED_RESOURCE_TOOLS)]),
                })
            if self.semantic_version >= 8:
                from .director_skills import WORKFLOW_SKILLS
                self.pre_workflow_profile = self.profile
                self.prompt += ("\n根据 references.skills 中的触发描述选择本轮所需指引。"
                                "已有材料足以主持时直接继续。加载后按主持流程判断，调用参数以当次工具声明为准。")
                self.tools = specs(WORKFLOW_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-workflow-8", self.prompt, WORKFLOW_SKILLS]),
                    "tools_hash": digest([self.tools, self.pre_workflow_profile.tools_hash]),
                })
            if self.semantic_version >= 9:
                self.pre_packaged_profile = self.profile
                self.skill_packages = load_skill_packages()
                self.prompt = self.prompt.replace("critical_progress_check", "critical-progress-check")
                self.prompt += ("\n用 references.skills 中的名称加载对应 Skill 正文。"
                                "遇到正文标出的特殊情况时，再读取相关参考资料。")
                self.tools = specs(PACKAGED_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-packaged-9", self.prompt, self.skill_packages]),
                    "tools_hash": digest([self.tools, specs(SKILL_REFERENCE), self.pre_packaged_profile.tools_hash]),
                })
            if self.semantic_version >= 10:
                self.pre_atomic_profile = self.profile
                self.skill_packages = atomic_skill_packages(self.skill_packages)
                self.prompt += ("\n按本轮任务选择交易、线索分享、场景状态或规则资源的 Skill。"
                                "属于同一笔已达成交易的付款和交付放在同一提案中。")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-atomic-10", self.prompt, self.skill_packages]),
                    "tools_hash": digest([self.pre_atomic_profile.tools_hash,
                                          {name: specs(group) for name, group in ATOMIC_EXTRA.items()},
                                          specs(BASIC_ATOMIC)]),
                })
            if self.semantic_version >= 11:
                self.pre_stable_profile = self.profile
                skill_base_prompt = self.prompt
                self.skill_packages = load_skill_packages(STABLE_SKILL_ROOT)
                self.prompt += ("\nSkill 正文提供程序操作的用法。收到 load_skill 的结果后，"
                                "通过 run_skill_action 调用其中的 available_actions。需要正文链接的资料时，"
                                "给 load_skill 填 name 和 ref。")
                self.tools = specs(STABLE_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-stable-11", self.prompt, self.skill_packages]),
                    "tools_hash": digest([self.pre_stable_profile.tools_hash, self.tools,
                                          specs({str(expanded): entry for expanded, entry in TIME_ACTIONS.items()})]),
                })
            if self.semantic_version >= 12:
                from .memory_script import MEMORY_SCRIPT
                from .script_capabilities import ScriptRegistry

                self.pre_script_profile = self.profile
                self.skill_packages.update(load_skill_packages(SCRIPT_SKILL_ROOT))
                self.scripts = ScriptRegistry(SCRIPT_SKILL_ROOT, self.skill_packages, (MEMORY_SCRIPT,))
                self.prompt += ("\nSkill 正文会说明何时需要运行脚本。加载后，通过 run_script 调用 "
                                "available_scripts 中的名称。检定工具返回真实结果后，直接处理结果。")
                self.tools = specs({**STABLE_BASE, **SCRIPT_TOOL})
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-script-12", self.prompt, self.skill_packages]),
                    "tools_hash": digest([self.pre_script_profile.tools_hash, self.tools, self.scripts.manifest()]),
                })
                if reuse_confirmation_prefix:
                    self.confirmation_prefixes = ConfirmationPrefixes()
            if self.semantic_version >= 13:
                self.pre_dsh_skill_profile = self.profile
                self.skill_packages = dsh_skill_packages(self.skill_packages)
                self.prompt = (skill_base_prompt.replace("load_skill", "skill").replace("references.skills", "<available_skills>")
                               + "\n按 <available_skills> 的触发描述选择需要的指引。用 skill 传入准确名称，"
                               "收到 <skill_content> 后按完整指引判断。按需用 read_skill_reference 读取正文链接。"
                               "需要执行时，使用已提供的常驻工具，或根据指引调用 run_action、run_script。"
                               "检定工具返回真实结果后，直接处理结果。")
                self.tools = specs(DSH_SKILL_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-dsh-skill-13", self.prompt, self.skill_packages]),
                    "tools_hash": digest([self.pre_dsh_skill_profile.tools_hash, self.tools]),
                })
            if self.semantic_version >= 14:
                self.pre_all_skills_profile = self.profile
                self.prompt += ("\n目录中的主持指引均可按需读取。执行游戏操作或脚本时，以 Skill 回包列出的"
                                "本房间可用能力为准。")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-all-skills-14", self.prompt, self.skill_packages]),
                })
            if self.semantic_version >= 15:
                self.pre_separate_prompt_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "director_v15.md").read_text(encoding="utf-8").strip()
                self.tools = specs(SEPARATE_PROMPT_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-separate-prompt-15", self.prompt, SKILL_CATALOG_REMINDER,
                                           self.skill_packages]),
                    "tools_hash": digest([self.pre_separate_prompt_profile.tools_hash, self.tools]),
                })
            if self.semantic_version >= 16:
                self.pre_ordered_input_profile = self.profile
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-ordered-input-16", self.profile.prompt_hash]),
                })
            if self.semantic_version >= 17:
                self.pre_semantic_input_profile = self.profile
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-semantic-input-17", self.profile.prompt_hash]),
                })
            if self.semantic_version >= 18:
                self.pre_review_evidence_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "director_review_evidence.md").read_text(
                    encoding="utf-8").strip()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-review-evidence-18", self.profile.prompt_hash, self.prompt]),
                })
            if self.semantic_version >= 19:
                self.pre_grouped_proposal_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "director_grouped_proposal.md").read_text(
                    encoding="utf-8").strip()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-grouped-proposal-19", self.profile.prompt_hash, self.prompt]),
                })
            if self.semantic_version >= 20:
                self.pre_single_settlement_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "director_settlement.md").read_text(
                    encoding="utf-8").strip()
                self.tools = specs(SETTLEMENT_PROMPT_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-settlement-20", self.profile.prompt_hash, self.prompt]),
                    "tools_hash": digest([self.profile.tools_hash, self.tools]),
                })
            if self.semantic_version >= 21:
                self.pre_shared_settlement_profile = self.profile
                prompts = Path(__file__).with_name("prompts")
                for name in ("director_review_evidence.md", "director_grouped_proposal.md", "director_settlement.md"):
                    self.prompt = self.prompt.replace("\n\n" + (prompts / name).read_text(encoding="utf-8").strip(), "", 1)
                self.prompt += "\n\n" + (prompts / "director_shared_evidence.md").read_text(encoding="utf-8").strip()
                self.tools = specs(SHARED_SETTLEMENT_PROMPT_BASE)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest(["director-shared-evidence-21", self.profile.prompt_hash, self.prompt]),
                    "tools_hash": digest([self.profile.tools_hash, self.tools]),
                })
        knowledge_unmounted_profile = self.profile.model_copy(update={
            "tools_hash": digest([self.profile.tools_hash, "director-without-runtime-knowledge-1"]),
        })
        self.tool_profiles = {
            (True, True, True, False): self.profile,
            (False, True, True, False): knowledge_unmounted_profile,
        }
        if self.semantic_version >= 12:
            if self.semantic_version >= 13:
                unmounted_prompt = self.prompt.replace("调用 run_action、run_script。", "调用 run_action。", 1)
            else:
                unmounted_prompt = self.prompt.replace(
                    "Skill 正文会说明何时需要运行脚本。加载后，通过 run_script 调用 available_scripts 中的名称。",
                    "", 1,
                )
            for knowledge, profile in ((True, self.profile), (False, knowledge_unmounted_profile)):
                self.tool_profiles[knowledge, False, True, False] = profile.model_copy(update={
                    "prompt_hash": digest([profile.prompt_hash, unmounted_prompt]),
                    "tools_hash": digest([profile.tools_hash, "director-without-memory-skill-and-script-1"]),
                })
        if self.semantic_version >= 10:
            for (knowledge, memory, _, _), profile in tuple(self.tool_profiles.items()):
                self.tool_profiles[knowledge, memory, False, False] = profile.model_copy(update={
                    "tools_hash": digest([profile.tools_hash, "director-without-knowledge-sharing-skill-1"]),
                })
        if self.semantic_version >= 11:
            value_tool_specs = specs(INVESTIGATOR_VALUE_TOOL)
            for (knowledge, memory, sharing, _), profile in tuple(self.tool_profiles.items()):
                self.tool_profiles[knowledge, memory, sharing, True] = profile.model_copy(update={
                    "tools_hash": digest([profile.tools_hash, "director-investigator-value-tool-1", value_tool_specs]),
                })
        self.mount_runtime_knowledge, self.mount_memory = mount_runtime_knowledge, mount_memory
        self.mount_knowledge_sharing = mount_knowledge_sharing or self.semantic_version < 10
        self.direct_investigator_value = direct_investigator_value and self.semantic_version >= 11
        mounts = (mount_runtime_knowledge, mount_memory, self.mount_knowledge_sharing, self.direct_investigator_value)
        self.profile = self.tool_profiles[mounts]
        self.brief_tool_profiles = {}
        self.short_reference_profiles = {}
        self.paced_profiles = {}
        self.required_check_profiles = {}
        self.agent_push_profiles = {}
        if self.semantic_version >= 22:
            brief_file = ("director_finished_scene.md" if self.semantic_version >= 28 else
                          "director_named_settlement.md" if self.semantic_version >= 27 else "director_brief_settlement.md")
            brief_prompt = (prompts / brief_file).read_text(encoding="utf-8").strip()
            self.prompt = self.prompt.replace((prompts / "director_shared_evidence.md").read_text(encoding="utf-8").strip(),
                                              brief_prompt, 1)
            brief_specs = specs(MARKDOWN_FINISHED_SCENE_TOOL if self.semantic_version >= 32 else
                                FINISHED_SCENE_TOOL if self.semantic_version >= 28 else
                                NAMED_SETTLEMENT_TOOL if self.semantic_version >= 27 else BRIEF_SETTLEMENT_TOOL)
            self.brief_tool_profiles = {flags: profile.model_copy(update={
                "prompt_hash": digest([profile.prompt_hash, self.prompt]),
                "tools_hash": digest([profile.tools_hash, brief_specs]),
            }) for flags, profile in self.tool_profiles.items()}
            self.profile = self.brief_tool_profiles[mounts]
        if self.semantic_version >= 23:
            self.short_reference_profiles = {flags: profile.model_copy(update={
                "prompt_hash": digest([profile.prompt_hash, "director-event-references-12-23"]),
            }) for flags, profile in self.brief_tool_profiles.items()}
            self.profile = self.short_reference_profiles[mounts]
        if self.semantic_version >= 24:
            self.prompt += "\n\n" + (prompts / "director_pacing.md").read_text(encoding="utf-8").strip()
            self.paced_profiles = {flags: profile.model_copy(update={
                "prompt_hash": digest([profile.prompt_hash, self.prompt, "director-pacing-24"]),
                "tools_hash": digest([profile.tools_hash, specs(EXPLAINED_CHECK_TOOL)]),
            }) for flags, profile in self.short_reference_profiles.items()}
            self.profile = self.paced_profiles[mounts]
        if self.semantic_version >= 25:
            self.prompt += "\n\n" + (prompts / "director_required_checks.md").read_text(encoding="utf-8").strip()
            self.required_check_profiles = {flags: profile.model_copy(update={
                "prompt_hash": digest([profile.prompt_hash, self.prompt, "director-required-checks-25"]),
                "tools_hash": digest([profile.tools_hash, specs(REQUIRED_CHECK_TOOL)]),
            }) for flags, profile in self.paced_profiles.items()}
            self.profile = self.required_check_profiles[mounts]
        if self.semantic_version >= 26:
            self.prompt = self.prompt.replace(
                (prompts / "director_pacing.md").read_text(encoding="utf-8").strip(),
                (prompts / "director_pacing_v26.md").read_text(encoding="utf-8").strip(), 1)
            self.agent_push_profiles = {flags: profile.model_copy(update={
                "prompt_hash": digest([profile.prompt_hash, self.prompt, "director-agent-push-26"]),
                "tools_hash": digest([profile.tools_hash, specs(AGENT_CHECK_TOOL)]),
            }) for flags, profile in self.required_check_profiles.items()}
            self.profile = self.agent_push_profiles[mounts]
        if self.semantic_version >= 30:
            guidance = (prompts / "director_history_and_scenes.md").read_text(encoding="utf-8").strip()
            self.prompt = self.prompt.replace("## 检定与披露", guidance + "\n\n## 检定与披露", 1)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest([self.profile.prompt_hash, self.prompt, "director-history-and-scenes-30"]),
            })
        excluded = set()
        if not mount_runtime_knowledge:
            excluded.add("runtime_knowledge")
        if not mount_memory:
            if self.semantic_version < 22:
                self.prompt = unmounted_prompt
            excluded.add("run_script")
        self.tools = tuple(tool for tool in self.tools if tool["name"] not in excluded)
        if self.direct_investigator_value:
            self.tools += value_tool_specs
        if self.semantic_version >= 22:
            self.tools = tuple(tool for tool in self.tools if tool["name"] != "propose_turn") + brief_specs
        if self.semantic_version >= 24:
            self.tools = tuple(tool for tool in self.tools if tool["name"] != "check") + specs(EXPLAINED_CHECK_TOOL)
        if self.semantic_version >= 25:
            self.tools = tuple(tool for tool in self.tools if tool["name"] != "check") + specs(REQUIRED_CHECK_TOOL)
        if self.semantic_version >= 26:
            self.tools = tuple(tool for tool in self.tools if tool["name"] != "check") + specs(AGENT_CHECK_TOOL)
        if self.tool_contracts_v2:
            from .tool_contracts import CHECK, REQUEST_CHECK, ROOM_FIND, action_declarations, declarations, skill_text
            prompts = Path(__file__).with_name("prompts")
            if self.semantic_version >= 28:
                self.skill_packages = {key: {**package, "instructions": skill_text(package["instructions"]),
                    "references": {ref: skill_text(body) for ref, body in package["references"].items()}}
                    for key, package in self.skill_packages.items()}
            guide = "director_tool_contracts.md" if self.semantic_version >= 28 else "director_tool_reads.md"
            self.prompt += "\n\n" + (prompts / guide).read_text(encoding="utf-8").strip()
            entries = declarations(SEPARATE_PROMPT_BASE if self.semantic_version >= 15 else PACKAGED_BASE,
                                   history_references=self.semantic_version >= 30)
            if self.semantic_version >= 28:
                entries["propose_turn"] = (MARKDOWN_FINISHED_SCENE_TOOL if self.semantic_version >= 32 else
                                           FINISHED_SCENE_TOOL)["propose_turn"]
            entries["check"] = CHECK if self.semantic_version >= 26 else REQUEST_CHECK
            if self.direct_investigator_value:
                entries.update(declarations(INVESTIGATOR_VALUE_TOOL))
            entries = {name: entry for name, entry in entries.items() if name not in excluded}
            self.tools = specs(entries)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest([self.profile.prompt_hash, self.prompt, self.skill_packages, "tool-contracts-29"]),
                "tools_hash": digest([self.profile.tools_hash, self.tools, specs({"find_scenario": ROOM_FIND}),
                    {name: specs(action_declarations(group)) for name, group in
                        (ATOMIC_EXTRA if self.semantic_version >= 10 else CONFIRM_EXTRA).items()},
                    specs(action_declarations(BASIC_ATOMIC)), specs(action_declarations(LIMITED_RESOURCE_TOOLS)),
                    "skill-parameter-schemas-and-argument-paths-2"]),
            })
        if self.semantic_version >= 31:
            from .tool_contracts import SCENE_FIND
            self.progress_skill = None
            self.skill_packages = {key:package for key,package in self.skill_packages.items()
                if "prepare_progress" not in package.get("operations",{}) and key not in ("critical_progress_check","critical-progress-check")}
            self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in (
                "director_scene.md","director_scene_history.md","director_finished_scene.md","director_scene_pacing.md",
                "director_tool_contracts.md"))
            self.tools = tuple(tool for tool in self.tools if tool["name"] != "find_scenario") + specs({"find_scenario":SCENE_FIND})
            self.profile = self.profile.model_copy(update={"prompt_hash":digest([self.prompt,self.skill_packages,"scene-director-31"]),
                "schema_hash":digest(SceneDirectorDraft.model_json_schema()),"tools_hash":digest([self.tools,self.skill_packages])})
        if self.semantic_version >= 33:
            route_base_prompt = self.prompt
            self.prompt += "\n\n" + (prompts / "director_scene_routes.md").read_text(encoding="utf-8").strip()
            self.tools = tuple(tool for tool in self.tools if tool["name"] != "propose_turn") + specs(ROUTED_SCENE_TOOLS)
            self.profile = self.profile.model_copy(update={"prompt_hash": digest([self.prompt, self.skill_packages, "scene-director-routes-33"]),
                "tools_hash": digest([self.tools, self.skill_packages])})
        if self.semantic_version >= 34:
            self.prompt = route_base_prompt + "\n\n" + (prompts / "director_visited_scene_routes.md").read_text(encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={"prompt_hash": digest([
                self.prompt, self.skill_packages, "scene-director-visited-routes-34"])})
        if self.semantic_version >= 35:
            self.prompt = route_base_prompt + "\n\n" + (prompts / "director_scene_routes_user.md").read_text(encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={"prompt_hash": digest([
                self.prompt, self.skill_packages, "scene-director-user-routes-35"])})
        if getattr(self, "_frozen_version", None) is not None:
            self.semantic_version, self.tool_contracts_v2 = self._frozen_version
            del self._frozen_version
        self.ttl_seconds=max(300,math.ceil(model.timeout_seconds)+60)
        if self.ttl_seconds>3600:raise ValueError("Director timeout leaves no bounded lease margin")
        self.legacy_scene_runners = ()
        self.legacy_contract_runner = None
        if legacy_ladder and self.tool_contracts_v2 and self.semantic_version < 28:
            # The pre-contract variant of a version is a *different* composition of the same
            # ladder, and the snapshot froze one composition per version (the one the harness
            # actually builds). Reconstructing this one from the code source would pair frozen
            # text nowhere and a live text everywhere, so it is simply not available here: a
            # record pinned to it is re-planned instead of resumed.
            if prompt_source.using_snapshot():
                self.legacy_contract_runner = None
            else:
                self.legacy_contract_runner = DirectorRunner(work_factory, model, contexts=self.contexts,
                    limits=self.limits, actions=actions, runtime_budget=self.runtime_budget,
                    enable_progress_skill=enable_progress_skill, semantic_view=semantic_view, semantic_version=semantic_version,
                    protect_actor_data=protect_actor_data, reuse_confirmation_prefix=reuse_confirmation_prefix,
                    mount_runtime_knowledge=mount_runtime_knowledge, mount_memory=mount_memory,
                    mount_knowledge_sharing=mount_knowledge_sharing, direct_investigator_value=direct_investigator_value,
                    tool_contracts_v2=False)
        if legacy_ladder and self.semantic_version >= 28:
            def older(version):
                # The older runners exist only so a work record written by an older prompt can still
                # be resumed; they are matched by profile and then run, never asked for their own
                # older siblings, so the ladder is flattened here instead of built recursively.
                return DirectorRunner(work_factory, model, contexts=self.contexts,
                    limits=self.limits, actions=actions, runtime_budget=self.runtime_budget,
                    enable_progress_skill=enable_progress_skill, semantic_view=True, semantic_version=version,
                    protect_actor_data=protect_actor_data, reuse_confirmation_prefix=reuse_confirmation_prefix,
                    mount_runtime_knowledge=mount_runtime_knowledge, mount_memory=mount_memory,
                    mount_knowledge_sharing=mount_knowledge_sharing, direct_investigator_value=direct_investigator_value,
                    legacy_ladder=False)
            runners = []
            for version in range(self.semantic_version - 1, 21, -1):
                try:
                    runners.append(older(version))
                except prompt_source.SnapshotUnavailable:
                    # Only reachable from the snapshot source: a version before v31 folds the
                    # context into its prompt_hash, so it can only be rebuilt at the budget the
                    # snapshot was taken with. Dropping that one sibling costs the ability to
                    # resume a work record pinned to it; failing the whole Runner would cost the
                    # current turn.
                    continue
            self.legacy_scene_runners = tuple(runners)

    def _from_snapshot(self, *, reuse_confirmation_prefix, mount_runtime_knowledge, mount_memory,
                       mount_knowledge_sharing, direct_investigator_value):
        """Take prompt, tools, skills and identity from the frozen directory for this version.

        What the ladder also *mounts* cannot be read off a text file, so those flags are decided
        here from the same version number. Only the default mounting was frozen: accepting another
        combination would pair correct prompt text with the wrong identity, which is worse than
        refusing, so a non-default request is sent back to the code source by name.
        """
        sharing = mount_knowledge_sharing or self.semantic_version < 10
        investigator = direct_investigator_value and self.semantic_version >= 11
        if not (mount_runtime_knowledge and mount_memory and sharing) or investigator:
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
            model=self.model.model, configuration_hash=frozen.configuration_hash,
            prompt_hash=frozen.identity["prompt_hash"], tools_hash=frozen.identity["tools_hash"],
            schema_hash=frozen.schema_hash, limits=self.limits)
        # These maps exist so work stored under a same-version intermediate profile can still be
        # resumed. A snapshot has no intermediate states, so they stay empty; `pre_*` stay None.
        self.tool_profiles = {}
        self.brief_tool_profiles = {}
        self.short_reference_profiles = {}
        self.paced_profiles = {}
        self.required_check_profiles = {}
        self.agent_push_profiles = {}
        self.mount_knowledge_sharing = sharing
        self.direct_investigator_value = investigator
        if self.semantic_version >= 12:
            from .memory_script import MEMORY_SCRIPT
            from .script_capabilities import ScriptRegistry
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
                    compatible = self._profile_at_configured_revision_limit(record.profile)
                    if ((self.legacy_contract_runner is not None and compatible == self.legacy_contract_runner.profile)
                            or any(compatible == runner.profile for runner in self.legacy_scene_runners)
                            or compatible in self.tool_profiles.values() or compatible in self.brief_tool_profiles.values()
                            or compatible in self.short_reference_profiles.values()
                            or compatible in self.agent_push_profiles.values()
                            or compatible in self.paced_profiles.values() or compatible in (
                                      *self.required_check_profiles.values(),
                                      self.previous_profile, self.pre_view_profile,
                                      self.previous_semantic_profile, self.pre_actor_profile,
                                      self.pre_compact_profile, self.pre_short_profile, self.pre_material_profile,
                                      self.pre_confirm_profile, self.pre_workflow_profile, self.pre_packaged_profile,
                                      self.pre_atomic_profile, self.pre_stable_profile, self.pre_script_profile,
                                      self.pre_dsh_skill_profile, self.pre_all_skills_profile,
                                      self.pre_separate_prompt_profile, self.pre_ordered_input_profile,
                                      self.pre_semantic_input_profile, self.pre_review_evidence_profile,
                                      self.pre_grouped_proposal_profile, self.pre_single_settlement_profile,
                                      self.pre_shared_settlement_profile)):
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
            from .runtime_budget import increased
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
                    from .scene_routes import query_route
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
                from .tool_contracts import budget_feedback
                payload = budget_feedback(call.name, room=frame.data.get("tool_contract_mode") == "room_materials")
            else:
                payload={"status":"rejected","code":"query_budget_exceeded_use_smaller_range_or_page"}
        except ValidationError as error:
            if self.tool_contracts_v2:
                from .tool_contracts import argument_feedback, conversion_feedback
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
                from .tool_contracts import read_feedback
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
                from .tool_contracts import argument_feedback, conversion_feedback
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
                    from .tool_contracts import capability_instruction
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

    def run(self,execution,*,retry_failed=False):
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
            if self.legacy_contract_runner is not None and self._profile_at_configured_revision_limit(record.profile) == self.legacy_contract_runner.profile:
                return self.legacy_contract_runner.run(execution, retry_failed=retry_failed)
            for previous in self.legacy_scene_runners:
                if self._profile_at_configured_revision_limit(record.profile) == previous.profile:
                    return previous.run(execution, retry_failed=retry_failed)
            # Resume existing work with its original prompt and tool definitions.
            compatible = self._profile_at_configured_revision_limit(record.profile)
            mounts = next((flags for flags, profile in self.tool_profiles.items() if profile == compatible), None)
            previous_version = min(self.semantic_version, 21) if mounts is not None else {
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
                mounts, previous_version = brief_mounts, min(self.semantic_version, 22)
            short_mounts = next((flags for flags, profile in self.short_reference_profiles.items() if profile == compatible), None)
            if short_mounts is not None:
                mounts, previous_version = short_mounts, min(self.semantic_version, 23)
            paced_mounts = next((flags for flags, profile in self.paced_profiles.items() if profile == compatible), None)
            if paced_mounts is not None:
                mounts, previous_version = paced_mounts, 24
            required_mounts = next((flags for flags, profile in self.required_check_profiles.items() if profile == compatible), None)
            if required_mounts is not None:
                mounts, previous_version = required_mounts, 25
            agent_push_mounts = next((flags for flags, profile in self.agent_push_profiles.items() if profile == compatible), None)
            if agent_push_mounts is not None:
                mounts, previous_version = agent_push_mounts, 26
            recovery_knowledge, recovery_memory, recovery_sharing, recovery_direct_value = (
                mounts if mounts is not None else (True, True, True, False)
            )
            previous = DirectorRunner(self.work_factory, self.model, contexts=self.contexts,
                                      limits=record.profile.limits, actions=self.actions, runtime_budget=self.runtime_budget,
                                      enable_progress_skill=self.progress_skill is not None and (
                                          compatible in (self.profile, self.pre_view_profile) or bool(previous_version)),
                                      semantic_view=bool(previous_version), semantic_version=previous_version,
                                      protect_actor_data=self.protect_actor_data,
                                      reuse_confirmation_prefix=self.confirmation_prefixes is not None,
                                      mount_runtime_knowledge=recovery_knowledge, mount_memory=recovery_memory,
                                      mount_knowledge_sharing=recovery_sharing,
                                      direct_investigator_value=recovery_direct_value)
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
                from .tool_contracts import CHECK, REQUEST_CHECK, declarations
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
