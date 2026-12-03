"""Offline-only pre-CHG-290 composition; not a service launch path."""
from . import versions
from src_test.service.check_service import CheckService

def assemble_harness(work, settings, *, director_model=None, review_model=None,
                     narration_model=None, output_model=None, condition_model=None,
                     director_semantic_version=versions.CURRENT_DIRECTOR_VERSION,
                     reuse_confirmation_prefix=True, budget_multiplier=1, relaxed_execution_budget=False,
                     review_tools=False, single_review_feedback=True, mount_runtime_knowledge=True, mount_memory=True,
                     mount_knowledge_sharing=True, direct_investigator_value=False):
    """One explicit composition path; model clients remain lazy until execution."""
    from src_test.domain.game.context import ContextBudget
    from src_test.domain.game.director import DirectorLimits
    from src_test.domain.game.narration import NarrationBudget, NarrationStyle
    from src_test.domain.game.narration_work import NarrationLimits
    from src_test.domain.game.review import ReviewLimits
    from src_test.domain.game.runtime_budget import RuntimeLimits
    from src_test.domain.game.summary import SummaryLimits
    from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
    from src_test.service.harness.director_actions import DirectorActions
    from history.harness.director_runner import DirectorRunner
    from src_test.service.harness.context_manager import ContextManager
    from src_test.service.harness.narration_context import NarrationContextManager
    from history.harness.narration_runner import NarrationRunner
    from src_test.service.harness.reviewed_director import ReviewedDirector
    from src_test.service.harness.runtime_budget import RuntimeBudget
    from src_test.service.harness.runtime_harness import RuntimeHarness
    from history.harness.semantic_reviewer import SemanticReviewer
    from src_test.service.harness.summary_context import SummaryContextManager
    from src_test.service.harness.summary_memory import SummaryMemory
    from src_test.domain.scenario.preparation import digest

    if type(budget_multiplier) is not int or budget_multiplier not in (1, 2):
        raise ValueError("unsupported Harness execution budget multiplier")

    def scaled(limits, *, fixed=()):
        return type(limits).model_validate({key: value * budget_multiplier if type(value) is int and key not in fixed else value
                                           for key, value in limits.model_dump().items()})

    def execution_limits(limits, overrides, *, fixed=()):
        limits = scaled(limits, fixed=fixed)
        if not relaxed_execution_budget:
            return limits
        values = limits.model_dump()
        for name, minimum in overrides.items():
            values[name] = max(values[name], minimum)
        return type(limits).model_validate(values)

    director_model = director_model or CompatibleDirectorModel(settings.director)
    review_model = review_model or CompatibleDirectorModel(settings.review or settings.director)
    narration_model = narration_model or CompatibleDirectorModel(settings.narration or settings.director)
    output_model = output_model or CompatibleDirectorModel(settings.review or settings.director)
    budget = RuntimeBudget(execution_limits(RuntimeLimits(), {
        "max_model_calls": 120, "max_tool_calls": 192, "max_total_input_chars": 4_000_000}))
    actions = DirectorActions(work, checks=CheckService(work, require_protocol=director_semantic_version >= 7))
    tool_contracts_v2 = versions.tool_contracts_v2_for(director_semantic_version)
    director = DirectorRunner(work, director_model, contexts=SummaryContextManager(work,
        budget=scaled(ContextBudget()), memory=SummaryMemory(scaled(SummaryLimits()))), actions=actions,
        limits=execution_limits(DirectorLimits(max_model_calls=settings.max_model_calls, max_revisions=settings.max_revisions),
            {"max_model_calls": 48, "max_tool_calls": 64, "max_revisions": 16,
             "max_total_input_chars": 2_000_000}),
        runtime_budget=budget, enable_progress_skill=True, semantic_view=True, semantic_version=director_semantic_version,
        reuse_confirmation_prefix=reuse_confirmation_prefix, mount_runtime_knowledge=mount_runtime_knowledge,
        mount_memory=mount_memory, mount_knowledge_sharing=mount_knowledge_sharing,
        direct_investigator_value=direct_investigator_value, tool_contracts_v2=tool_contracts_v2)
    review_version = versions.review_version_for(director_semantic_version,
                                                 review_tools=review_tools, single_review_feedback=single_review_feedback)
    reviewer = SemanticReviewer(work, review_model, contexts=ContextManager(work, budget=scaled(ContextBudget())),
                                limits=execution_limits(ReviewLimits(), {"max_model_calls": 30, "max_tool_calls": 64,
                                    "max_requests": 10, "max_format_revisions": 3, "max_semantic_revisions": 5,
                                    "max_total_input_chars": 2_000_000}), runtime_budget=budget, semantic_view=True,
                                semantic_version=review_version, contract_guidance=tool_contracts_v2 and review_version<8,
                                snapshot_version=director_semantic_version)
    narrator = NarrationRunner(work, narration_model, output_model, runtime_budget=budget,
        contexts=NarrationContextManager(work, budget=scaled(NarrationBudget()), style=scaled(NarrationStyle())),
        limits=execution_limits(NarrationLimits(), {"max_model_calls": 48, "max_tool_calls": 64,
            "max_revisions": 8, "max_total_input_chars": 2_000_000}, fixed=("max_groups",)),
        render_mode=settings.narration_render_mode, contract_guidance=tool_contracts_v2)
    conditions = None
    if director_semantic_version >= versions.CONDITION_AGENT_FROM:
        from history.harness.scene_condition_agent import SceneConditionAgent
        conditions = SceneConditionAgent(work, condition_model or CompatibleDirectorModel(settings.director), runtime_budget=budget,
                                         approval_profile=digest(reviewer.profile.model_dump(mode="json")),
                                         endpoint_only=director_semantic_version >= versions.ENDPOINT_ONLY_FROM,
                                         snapshot_version=director_semantic_version)
    harness=RuntimeHarness(work, ReviewedDirector(work, director, reviewer,condition_agent=conditions), narrator)
    if director_semantic_version < versions.CONDITION_AGENT_FROM:
        harness.scene_factory=lambda: assemble_harness(work,settings,director_model=director_model,review_model=review_model,
            narration_model=narration_model,output_model=output_model,condition_model=condition_model,
            director_semantic_version=versions.CURRENT_DIRECTOR_VERSION,
            reuse_confirmation_prefix=reuse_confirmation_prefix,budget_multiplier=budget_multiplier,
            relaxed_execution_budget=relaxed_execution_budget,review_tools=review_tools,single_review_feedback=single_review_feedback,
            mount_runtime_knowledge=mount_runtime_knowledge,mount_memory=mount_memory,mount_knowledge_sharing=mount_knowledge_sharing,
            direct_investigator_value=direct_investigator_value).reviewed_director
    return harness
