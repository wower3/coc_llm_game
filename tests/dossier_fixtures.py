"""Explicit synthetic dossier data; approval doubles are not model evidence."""
from src_test.domain.game.room_state import CharacterRuntime, CharacterSheet, ItemHolder, ItemState, Vitals
from src_test.service.harness.narration_runner import NarrationRunner
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.room_state_service import RoomStateService
from src_test.service.settlement_service import SettlementService
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.memory_fixtures import start_turn
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms


def dossier_fixture(*, include_other=True, narrative=None, render=False):
    db = MemoryDatabase()
    with db.work() as work:
        owner, player, other = seed_settlement_rooms(work)
        editor = RoomStateService.for_initialization(work, owner, "room-a", expected_state_version=2)
        current = editor.character("actor-a")
        editor.update_character("actor-a", CharacterRuntime(sheet=CharacterSheet(name="艾琳·默瑟（演示）",
            attributes={"strength": 55, "constitution": 50, "size": 55, "dexterity": 60,
                "intelligence": 70, "power": 60, "education": 65, "appearance": 50},
            skills={"listen": 50, "spot_hidden": 55, "library_use": 60},
            vitals=Vitals(hit_points=10, magic_points=12, sanity=54, luck=45)),
            location_id="loc_x", keeper_notes=("D004_PRIVATE_CHARACTER",)), expected_version=current.version)
        for key, name, quantity in (("held-book", "速记簿", 1), ("held-light", "手电筒", 1),
                ("held-pencil", "铅笔", 2), ("held-zero", "已用完的电池", 0)):
            editor.put_item(key, ItemState(name=name, quantity=quantity,
                holder=ItemHolder(kind="character", id="actor-a"), keeper_notes=("D004_PRIVATE_ITEM",)))
        editor.put_item("other-item", ItemState(name="D004_OTHER_ITEM", quantity=9,
            holder=ItemHolder(kind="character", id="actor-b")))
        editor.put_item("npc-item", ItemState(name="D004_NPC_ITEM", quantity=3,
            holder=ItemHolder(kind="npc", id="npc-1")))
        work.commit()
    run = start_turn(db.work, player)
    disclosures = [
        {"text": "门房里亮着一盏灯。（演示观察）", "character_ids": ["actor-a"], "source_event_ids": ["seen"]},
        {"text": "守门人说他昨夜一直在值班。（演示人物说法）", "character_ids": ["actor-a"], "source_event_ids": ["claim"]},
        {"text": "我猜灯是守门人点的，尚未核实。（演示推测）", "character_ids": ["actor-a"], "source_event_ids": ["guess"]},
        {"text": "人物的说法与我的猜测需要分别核实。（演示综合记录）", "character_ids": ["actor-a"], "source_event_ids": ["claim", "guess"]},
        {"text": "墓园铁门半掩。（演示记录）", "character_ids": ["actor-a", "actor-b"] if include_other else ["actor-a"], "source_event_ids": ["seen"]},
    ]
    if include_other:
        disclosures.append({"text": "D004_B_ONLY_RECORD", "character_ids": ["actor-b"], "source_event_ids": ["claim"]})
    if narrative:
        disclosures.insert(0, {"text": narrative, "character_ids": ["actor-a"], "source_event_ids": ["seen"]})
    plan = proposal(occurrence("seen", None, category="observation"), occurrence("claim", None, category="npc_statement"),
        occurrence("guess", None, category="player_hypothesis"), version=run.command.expected_state_version,
        disclosures=disclosures)
    receipt = SettlementService(db.work, reviewer=TestReviewer()).settle(player, "room-a", run.turn_id,
        execution_id=run.execution_id, expected_revision=run.revision, proposal=plan)
    if render:
        claim = JobService(db.work).claim("room-a", job_id("room-a", run.turn_id, "narration"), worker_id="dossier-demo-narrator")
        models = [ScriptedDirectorModel([]), ScriptedDirectorModel([])]
        result = NarrationRunner(db.work, *models).run(JobExecution(JobService(db.work), claim))
        assert result.status == "completed" and all(model.calls == 0 for model in models)
    return db, owner, player, other, receipt
