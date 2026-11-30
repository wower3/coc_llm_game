"""A genuinely new public room; opening snapshots are explicit test inputs."""

from uuid import uuid4

from fastapi.testclient import TestClient

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.opening import InitializeOpeningRequest, OpeningSpec
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.game_service import GameService
from src_test.service.opening_service import OpeningService
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.memory_fixtures import approved_slice
from tests.room_state_fixtures import baseline


PASSWORD = "opening-test-password-only"


class NewOpeningRoom:
    def __init__(self, factory, *, bundle=None, spec_factory=None):
        self.factory = factory
        self.auth = AuthService(factory, ScryptPasswords())
        prefix = uuid4().hex[:12]
        self.owner = self.auth.provision(prefix+"-owner", PASSWORD)
        self.player = self.auth.provision(prefix+"-player", PASSWORD)
        self.rooms = SessionService(factory)
        self.openings = OpeningService(factory)
        self.bundle = bundle or approved_slice()
        ScenarioService(factory).import_confirmed(self.owner, self.bundle)
        self.client = TestClient(create_app(create_runtime_app(self.auth, self.rooms,
            turn_service=GameService(factory), scenario_service=ScenarioService(factory),
            opening_service=self.openings)), raise_server_exceptions=False)
        self.owner_login, self.player_login = prefix+"-owner", prefix+"-player"
        self.owner_headers = {"Authorization":"Bearer "+self.auth.login(self.owner_login, PASSWORD).access_token}
        self.player_headers = {"Authorization":"Bearer "+self.auth.login(self.player_login, PASSWORD).access_token}
        response = self.client.post("/runtime/sessions", headers=self.owner_headers,
            json={"request_id":"new-room", "scenario_id":self.bundle.definition.scenario_id,
                  "scenario_version":self.bundle.definition.version})
        if response.status_code != 201:
            raise AssertionError("public new-room creation failed: "+str(response.status_code))
        self.room = response.json()["session_id"]
        self.path = "/runtime/sessions/"+self.room
        response = self.client.post(self.path+"/members", headers=self.owner_headers,
                                   json={"user_id":self.player.user_id})
        if response.status_code != 200:
            raise AssertionError("public membership failed")
        response = self.client.post(self.path+"/characters", headers=self.owner_headers,
                                   json={"user_id":self.player.user_id})
        if response.status_code != 201:
            raise AssertionError("public character slot failed: "+str(response.status_code))
        self.character = response.json()["character_id"]
        if spec_factory is not None:
            self.spec = spec_factory(self)
            return
        self.spec = OpeningSpec(title="程序验证快照，不是新的人工作品确认", scenario_id=self.bundle.definition.scenario_id,
            scenario_version=self.bundle.definition.version, bundle_hash=self.bundle.bundle_hash,
            phase_id="phase_cemetery_visit", rationale="测试由受信操作者显式选择已确认局部起点。",
            source_refs=("ex_arrival",), world={"location_ids":["location_cemetery"]},
            characters=({"character_id":self.character, "controller_user_id":self.player.user_id,
                "source_id":"test-full-snapshot-not-legacy-lookup", "sheet":baseline().sheet,
                "location_id":"location_cemetery"},),
            npcs=({"instance_id":"guardian", "source_refs":["ex_arrival"], "value":{
                "definition_id":"npc_jefferson", "name":"测试人物", "location_id":"location_cemetery",
                "keeper_notes":["opening-private-test-note"]}},),
            items=({"instance_id":"bottle", "source_refs":["ex_bottle"], "value":{
                "definition_id":"item_bottle", "name":"测试物品", "quantity":1,
                "holder":{"kind":"npc", "id":"guardian"}}},))

    def prepare(self):
        self.plan = self.openings.prepare(self.owner, self.room, self.spec)
        self.request = InitializeOpeningRequest(request_id="opening-request", plan_id=self.plan.plan_id,
            confirmed_plan_hash=self.plan.content_hash, expected_state_version=0)
        return self.plan

    def initialize(self):
        return self.client.post(self.path+"/opening", headers=self.owner_headers, json=self.request.model_dump())

    def submit(self):
        return self.client.post(self.path+"/characters/"+self.character+"/commands", headers=self.player_headers,
            json={"command_id":"first-action", "expected_state_version":1, "message":"我尝试普通交谈。"})
