"""Small generic order protocol, not a scenario route or human confirmation."""

from hashlib import sha256
import json

from src_test.domain.game.memory import ProgressRevisionInput
from src_test.domain.game.room_state import ItemHolder, ItemState, NPCState, WorldState
from src_test.domain.game.settlement import SettlementProposal, SettlementReviewDecision
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.service.room_state_service import RoomStateService
from tests.memory_fixtures import seed_memory_rooms
from tests.release_fixtures import confirmed_bundle


def order_bundle():
    base = confirmed_bundle()
    values = base.definition.model_dump()
    values.update(version="order-protocol-1", title="通用偏序协议测试，无叙事含义",
        phases=[dict(id=p, title=p, goal="协议", completion_guidance="由 Agent 解释，测试不构造剧情路线。",
            free_investigation="阶段内自由", source_refs=["quote"]) for p in ("phase_a", "phase_b", "phase_c")],
        events=[dict(id=e, title=e, phase_id=p, description="明确标注的程序协议节点。", source_refs=["quote"],
            occurrence=o, critical=(e=="event_a")) for e,p,o in (
            ("event_aux", "phase_a", "once"), ("event_c", "phase_c", "once"),
            ("event_a", "phase_a", "once"), ("event_b", "phase_b", "repeatable"))],
        constraints=[dict(id=k, kind=kind, before_id=a, after_id=b, rationale="只测试声明的偏序。", source_refs=["quote"])
            for k,kind,a,b in (("phase_ab","phase","phase_a","phase_b"),
                ("phase_bc","phase","phase_b","phase_c"),("event_ac","event","event_a","event_c"))])
    definition = ScenarioPackage.model_validate(values)
    data = json.dumps(definition.model_dump(mode="json"), ensure_ascii=False).encode()
    confirmation = base.confirmation.model_copy(update={"version": definition.version,
        "package_content_sha256": digest(definition.model_dump(mode="json")),
        "package_file_sha256": sha256(data).hexdigest()})
    return ConfirmedScenario(definition=definition, confirmation=confirmation, sources=base.sources)


def seed_settlement_rooms(work, *, prefix="", actual=False):
    options = {} if actual else {"bundle": order_bundle(), "initial_revision": ProgressRevisionInput(
        revision_id="initial-progress", phase_id="phase_a", rationale="测试显式起点，不自动选第一阶段。",
        evidence=({"kind":"source_excerpt","id":"quote"},))}
    owner, player, other = seed_memory_rooms(work, prefix=prefix, **options)
    for suffix in ("room-a", "room-b"):
        room = prefix + suffix
        editor = RoomStateService.for_initialization(work, owner, room, expected_state_version=1)
        editor.put_world(WorldState(location_ids=("loc_x", "loc_y")))
        editor.put_npc("npc-1", NPCState(name="测试人物", location_id="loc_x", keeper_notes=("test-private-npc",)))
        editor.put_item("item-1", ItemState(name="测试物品", quantity=1, holder=ItemHolder(kind="location", id="loc_x")))
    return owner, player, other


def occurrence(key="actual-a", definition="event_a", *, evidence=None, category="observation"):
    return {"kind":"record_occurrence", "value":{"event_id":key, "category":category,
        "definition_id":definition, "description":"测试主持记录 test-private-event。",
        "evidence":evidence or [{"kind":"source_excerpt","id":"quote"}]}}


def revision(key, phase, source):
    return {"kind":"revise_progress", "value":{"revision_id":key,"phase_id":phase,
        "rationale":"测试中的显式阶段决定。", "evidence":[{"kind":"game_event","id":source}]}}


def proposal(*steps, checks=(), version=2, key="proposal-1", disclosures=()):
    return SettlementProposal(proposal_id=key, expected_state_version=version,
        steps=steps, check_ids=checks, disclosures=disclosures)


class TestReviewer:
    """Explicit server review double; not actual semantic or human approval."""
    def __init__(self, database=None, *, hook=None, verdict="approve"):
        self.database, self.hook, self.verdict = database, hook, verdict
        self.calls = 0
        self.contexts = []

    def review(self, context, plan):
        if self.database is not None:
            assert self.database.active_works == 0, "review held a database transaction"
        self.calls += 1
        self.contexts.append(context)
        if self.hook:
            self.hook(context, plan)
        return SettlementReviewDecision(review_id="test-only-review-"+str(self.calls), request_hash=context.request_hash,
            verdict=self.verdict, reason="test-only protocol verdict; no actual model review")
