"""Synthetic scene-mode fixtures, never real content approval or model results."""
from hashlib import sha256
import json
from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.domain.game.opening import OpeningSpec
from tests.release_fixtures import confirmed_bundle
from tests.room_state_fixtures import baseline


def scene_bundle():
    old = confirmed_bundle(version="scene-test-1")
    values = old.definition.model_dump(mode="json")
    values.pop("phases")
    values.update(schema_version="2.0", entities=[
        {"id":key,"kind":"location","name":name,"description":"Synthetic scene.","source_refs":["quote"]}
        for key,name in [("loc_x","甲地"),("loc_y","乙地")]],
        events=[{"id":"event_one","title":"One actual event","description":"A synthetic event.","source_refs":["quote"]},
                {"id":"event_two","title":"Later actual event","description":"A synthetic event.","source_refs":["quote"]}],
        constraints=[{"id":"event_order","kind":"event","before_id":"event_one","after_id":"event_two",
                      "rationale":"Explicit fixture event order.","source_refs":["quote"]}],
        materials={"material":{"title":"Synthetic material","description":"Full original excerpt.","refs":["quote"]}},
        scenes={key:{"title":name,"first":["material"],"directory":[],"entry_condition":"无条件进入","exit_condition":"无条件离开"}
                for key,name in [("loc_x","甲地"),("loc_y","乙地")]},
        connections=[{"origin":a,"destination":b,"travel_requirement":"无额外行程要求","source_refs":["quote"]}
                     for a,b in [("loc_x","loc_y"),("loc_y","loc_x")]])
    definition = SceneScenarioPackage.model_validate(values)
    confirmation = old.confirmation.model_copy(update={"package_content_sha256":digest(definition.model_dump(mode="json")),
        "package_file_sha256":sha256(json.dumps(definition.model_dump(mode="json"),ensure_ascii=False).encode()).hexdigest()})
    return ConfirmedScenario(definition=definition,confirmation=confirmation,sources=old.sources)


def scene_opening(f):
    return OpeningSpec(schema_version="opening-spec-scene-1",title="Scene opening protocol fixture",
        scenario_id=f.bundle.definition.scenario_id,scenario_version=f.bundle.definition.version,bundle_hash=f.bundle.bundle_hash,
        rationale="The actor actually starts in scene X.",source_refs=["quote"],world={"location_ids":["loc_x","loc_y"]},
        characters=[{"character_id":f.character,"controller_user_id":f.player.user_id,"source_id":"scene-test-sheet",
                     "sheet":baseline().sheet,"location_id":"loc_x"}])


def scene_execution(f):
    from src_test.domain.game.contracts import PlayerCommand
    from src_test.service.turn_service import TurnService
    from src_test.service.job_service import JobService,JobExecution,job_id
    view=TurnService(f.factory).submit(f.player,f.room,f.character,
        PlayerCommand(command_id="scene-command",expected_state_version=1,message="前往乙地。"))
    jobs=JobService(f.factory)
    claim=jobs.claim(f.room,job_id(f.room,view.turn_id,"director"),worker_id="scene-test-worker",ttl_seconds=900,expected_turn_revision=0)
    return JobExecution(jobs,claim)
