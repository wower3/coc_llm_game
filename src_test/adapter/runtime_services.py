"""Composition root for the new runtime; importing never opens a connection."""

from functools import lru_cache
import atexit

from src_test.config.settings import load_settings
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.database.read_snapshot import MySQLReadUnitOfWork
from src_test.infrastructure.database.connection_pool import ConnectionPool
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.session_service import SessionService
from src_test.service.room_state_service import RoomStateService
from src_test.service.game_service import GameService
from src_test.service.check_service import CheckService
from src_test.service.job_service import JobService
from src_test.service.content_service import ContentService
from src_test.service.scenario_service import ScenarioService
from src_test.service.opening_service import OpeningService
from src_test.service.feed_service import FeedService
from src_test.infrastructure.llm.preparation_model import PreparationModel


@lru_cache(maxsize=1)
def preparation_model():
    settings = load_settings()
    return PreparationModel(settings.preparation or settings.director, max_calls=settings.preparation_max_calls,scene_mode=True)


@lru_cache(maxsize=1)
def runtime_work_factory():
    settings = load_settings()
    namespace = RuntimeNamespace(settings.runtime_table_prefix)
    factory = ConnectionPool(mysql_connection_factory(settings.database))
    atexit.register(factory.close)
    def work():
        return MySQLUnitOfWork(factory, namespace=namespace)
    def read():
        return MySQLReadUnitOfWork(factory, namespace=namespace)
    work.close = factory.close
    work.read = read
    return work


@lru_cache(maxsize=1)
def opening_service():
    return OpeningService(runtime_work_factory())


@lru_cache(maxsize=1)
def authoring_service():
    from src_test.service.authoring_service import AuthoringService
    return AuthoringService(runtime_work_factory())


@lru_cache(maxsize=1)
def feed_service():
    work=runtime_work_factory()
    return FeedService(work,read_work_factory=work.read)


@lru_cache(maxsize=1)
def dossier_service():
    from src_test.service.dossier_service import DossierService
    return DossierService(runtime_work_factory().read)


@lru_cache(maxsize=1)
def presentation_service():
    from src_test.service.presentation_service import PresentationService
    return PresentationService(runtime_work_factory().read)


@lru_cache(maxsize=1)
def entry_service():
    from src_test.service.entry_service import EntryService
    return EntryService(runtime_work_factory().read)


@lru_cache(maxsize=1)
def runtime_services() -> tuple[AuthService, SessionService, RoomStateService, GameService, CheckService, JobService, ContentService, ScenarioService]:
    work = runtime_work_factory()
    return (AuthService(work, ScryptPasswords()), SessionService(work,read_work_factory=work.read), RoomStateService(work),
            GameService(work,read_work_factory=work.read), CheckService(work, require_protocol=True), JobService(work), ContentService(work, preparation_model().profile),ScenarioService(work))


DIRECTOR_SEMANTIC_VERSION = 9


def assemble_harness(work, settings, *, director_model=None, review_model=None,
                     narration_model=None, output_model=None, condition_model=None, director_semantic_version=DIRECTOR_SEMANTIC_VERSION,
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
    from src_test.service.harness.director_runner import DirectorRunner
    from src_test.service.harness.context_manager import ContextManager
    from src_test.service.harness.narration_context import NarrationContextManager
    from src_test.service.harness.narration_runner import NarrationRunner
    from src_test.service.harness.reviewed_director import ReviewedDirector
    from src_test.service.harness.runtime_budget import RuntimeBudget
    from src_test.service.harness.runtime_harness import RuntimeHarness
    from src_test.service.harness.semantic_reviewer import SemanticReviewer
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
    tool_contracts_v2 = director_semantic_version == DIRECTOR_SEMANTIC_VERSION or director_semantic_version >= 29
    director = DirectorRunner(work, director_model, contexts=SummaryContextManager(work,
        budget=scaled(ContextBudget()), memory=SummaryMemory(scaled(SummaryLimits()))), actions=actions,
        limits=execution_limits(DirectorLimits(max_model_calls=settings.max_model_calls, max_revisions=settings.max_revisions),
            {"max_model_calls": 48, "max_tool_calls": 64, "max_revisions": 16,
             "max_total_input_chars": 2_000_000}),
        runtime_budget=budget, enable_progress_skill=True, semantic_view=True, semantic_version=director_semantic_version,
        reuse_confirmation_prefix=reuse_confirmation_prefix, mount_runtime_knowledge=mount_runtime_knowledge,
        mount_memory=mount_memory, mount_knowledge_sharing=mount_knowledge_sharing,
        direct_investigator_value=direct_investigator_value, tool_contracts_v2=tool_contracts_v2)
    review_version = 7 if director_semantic_version >= 17 else min(6, max(4, director_semantic_version - 1))
    if director_semantic_version >= 18 and not review_tools:
        review_version = 8
    if director_semantic_version >= 19 and not review_tools:
        review_version = 9
    if director_semantic_version >= 20 and not review_tools:
        review_version = 10
    if director_semantic_version >= 21 and not review_tools:
        review_version = 13 if single_review_feedback else 11
    if director_semantic_version >= 26 and not review_tools and single_review_feedback:
        review_version = 14
    if director_semantic_version >= 28 and not review_tools and single_review_feedback:
        review_version = 15
    if director_semantic_version >= 30 and not review_tools and single_review_feedback:
        review_version = 16
    if director_semantic_version >= 31:
        review_version = 20
    if director_semantic_version >= 33:
        review_version = 21
    if director_semantic_version >= 35:
        review_version = 22
    reviewer = SemanticReviewer(work, review_model, contexts=ContextManager(work, budget=scaled(ContextBudget())),
                                limits=execution_limits(ReviewLimits(), {"max_model_calls": 30, "max_tool_calls": 64,
                                    "max_requests": 10, "max_format_revisions": 3, "max_semantic_revisions": 5,
                                    "max_total_input_chars": 2_000_000}), runtime_budget=budget, semantic_view=True,
                                semantic_version=review_version, contract_guidance=tool_contracts_v2 and review_version<8)
    narrator = NarrationRunner(work, narration_model, output_model, runtime_budget=budget,
        contexts=NarrationContextManager(work, budget=scaled(NarrationBudget()), style=scaled(NarrationStyle())),
        limits=execution_limits(NarrationLimits(), {"max_model_calls": 48, "max_tool_calls": 64,
            "max_revisions": 8, "max_total_input_chars": 2_000_000}, fixed=("max_groups",)),
        render_mode=settings.narration_render_mode, contract_guidance=tool_contracts_v2)
    conditions = None
    if director_semantic_version >= 31:
        from src_test.service.harness.scene_condition_agent import SceneConditionAgent
        conditions = SceneConditionAgent(work, condition_model or CompatibleDirectorModel(settings.director), runtime_budget=budget,
                                         approval_profile=digest(reviewer.profile.model_dump(mode="json")),
                                         endpoint_only=director_semantic_version >= 35)
    harness=RuntimeHarness(work, ReviewedDirector(work, director, reviewer,condition_agent=conditions), narrator)
    if director_semantic_version < 31:
        harness.scene_factory=lambda: assemble_harness(work,settings,director_model=director_model,review_model=review_model,
            narration_model=narration_model,output_model=output_model,condition_model=condition_model,director_semantic_version=35,
            reuse_confirmation_prefix=reuse_confirmation_prefix,budget_multiplier=budget_multiplier,
            relaxed_execution_budget=relaxed_execution_budget,review_tools=review_tools,single_review_feedback=single_review_feedback,
            mount_runtime_knowledge=mount_runtime_knowledge,mount_memory=mount_memory,mount_knowledge_sharing=mount_knowledge_sharing,
            direct_investigator_value=direct_investigator_value).reviewed_director
    return harness
