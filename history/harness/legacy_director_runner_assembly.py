"""Historical prompt generator and explicit legacy compatibility assembly.

Normal scene runtime reads verified snapshots instead of executing this ladder.
"""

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
from src_test.service.harness.confirmation_prefix import ConfirmationPrefix, ConfirmationPrefixes, confirmation_signature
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


from .director_runner import LOAD_SKILL_TOOL, PROGRESS_CHECK_PROMPT

def initialize_director(self,work_factory,model,*,contexts=None,limits=None,actions=None,runtime_budget=None,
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
    if semantic_view:
        self.pre_view_profile = self.profile
        self.prompt = ((HARNESS_ROOT / "prompts") / "director_semantic.md").read_text(encoding="utf-8")
        if self.progress_skill is not None:
            self.prompt += "\n" + PROGRESS_CHECK_PROMPT
        self.profile = self.profile.model_copy(update={
            "prompt_hash": digest({"view": "director-semantic-1", "prompt": self.prompt,
                                   "progress_skill": self.progress_skill}),
        })
        if self.semantic_version >= 2:
            self.previous_semantic_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "semantic_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "director-semantic-2", "prompt": self.prompt,
                                       "progress_skill": self.progress_skill}),
            })
        if self.semantic_version >= 3:
            self.pre_actor_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "investigator_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.tools = scoped_record_tools(self.tools)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "director-semantic-3", "prompt": self.prompt,
                                       "progress_skill": self.progress_skill}),
                "tools_hash": digest(self.tools),
            })
        if self.semantic_version >= 4:
            self.pre_compact_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "compact_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "director-semantic-4", "prompt": self.prompt,
                                       "progress_skill": self.progress_skill}),
            })
        if self.semantic_version >= 5:
            self.pre_short_profile = self.profile
            self.prompt = ((HARNESS_ROOT / "prompts") / "director_short_tools.md").read_text(encoding="utf-8")
            self.tools = specs(BASE)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest([self.prompt, self.progress_skill, SKILL_GUIDANCE]),
                "tools_hash": digest([self.tools, {name: specs(group) for name, group in EXTRA.items()},
                                      specs(LIMITED_RESOURCE_TOOLS)]),
                "schema_hash": digest("compact_propose_turn_terminal"),
            })
        if self.semantic_version >= 6:
            self.pre_material_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "material_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.tools = specs(MATERIAL_BASE)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest(["director-material-6", self.prompt, self.progress_skill, SKILL_GUIDANCE]),
                "tools_hash": digest([self.tools, {name: specs(group) for name, group in MATERIAL_EXTRA.items()},
                                      specs(LIMITED_RESOURCE_TOOLS)]),
            })
        if self.semantic_version >= 7:
            self.pre_confirm_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts")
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
            from src_test.service.harness.director_skills import WORKFLOW_SKILLS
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
            from src_test.service.harness.memory_script import MEMORY_SCRIPT
            from src_test.service.harness.script_capabilities import ScriptRegistry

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
            self.prompt = ((HARNESS_ROOT / "prompts") / "director_v15.md").read_text(encoding="utf-8").strip()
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
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "director_review_evidence.md").read_text(
                encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest(["director-review-evidence-18", self.profile.prompt_hash, self.prompt]),
            })
        if self.semantic_version >= 19:
            self.pre_grouped_proposal_profile = self.profile
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "director_grouped_proposal.md").read_text(
                encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest(["director-grouped-proposal-19", self.profile.prompt_hash, self.prompt]),
            })
        if self.semantic_version >= 20:
            self.pre_single_settlement_profile = self.profile
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "director_settlement.md").read_text(
                encoding="utf-8").strip()
            self.tools = specs(SETTLEMENT_PROMPT_BASE)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest(["director-settlement-20", self.profile.prompt_hash, self.prompt]),
                "tools_hash": digest([self.profile.tools_hash, self.tools]),
            })
        if self.semantic_version >= 21:
            self.pre_shared_settlement_profile = self.profile
            prompts = (HARNESS_ROOT / "prompts")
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
        from src_test.service.harness.tool_contracts import CHECK, REQUEST_CHECK, ROOM_FIND, action_declarations, declarations, skill_text
        prompts = (HARNESS_ROOT / "prompts")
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
        from src_test.service.harness.tool_contracts import SCENE_FIND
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
    self.ttl_seconds=max(300,math.ceil(model.timeout_seconds)+60)
    if self.ttl_seconds>3600:raise ValueError("Director timeout leaves no bounded lease margin")
