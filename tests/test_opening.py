"""Opening authority, atomicity and exact replay; no semantic model claims."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from scripts import prepare_opening
from src_test.adapter.cli import runtime_client
from src_test.domain.game.opening import OpeningConflict, OpeningSpec
from src_test.domain.game.storage import StateRecord
from src_test.service.opening_service import RECEIPT_ID, OpeningService
from tests.fakes_runtime import MemoryDatabase, MemoryWork
from tests.opening_fixtures import NewOpeningRoom, PASSWORD
from tests.test_game_entry import scripted_harness
from tests.test_runtime_client import bridge


class OpeningTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.f = NewOpeningRoom(self.db.work)
        self.addCleanup(self.f.client.close)

    def test_new_public_room_prepared_reviewed_initialized_then_normal_action(self):
        f = self.f
        self.assertEqual(f.submit().status_code, 409)
        plan = f.prepare()
        self.assertEqual(f.rooms.room(f.owner, f.room).state_version, 0)
        review = f.client.get(f.path+"/opening/plans/"+plan.plan_id, headers=f.owner_headers)
        self.assertEqual(review.status_code, 200)
        self.assertEqual(review.json()["content_hash"], plan.content_hash)
        self.assertIn("opening-private-test-note", review.text)
        result = f.initialize()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["current_state_version"], 1)
        with self.db.work() as work:
            char = work.states.get(f.room, "character", f.character)
            self.assertEqual(char.payload["baseline"]["sheet"], f.spec.characters[0].sheet.model_dump())
            self.assertTrue(char.payload["baseline"]["source_revision"].startswith("sha256:"))
            events = work.events.list(f.room)
            self.assertEqual(len(events), 1)
            self.assertIsNone(events[0].turn_id)
            self.assertEqual(events[0].payload["record_type"], "progress_revision")
            self.assertEqual(work.states.get(f.room,"progress","current").payload["confirmed_event_definition_ids"], [])
            self.assertEqual(work.states.list(f.room,"knowledge"), ())
        self.assertEqual(f.submit().status_code, 202)

    def test_preparation_and_initialization_exact_retry_are_immutable(self):
        f = self.f
        first = f.prepare()
        self.db.clock = lambda:9999999999
        self.assertEqual(f.prepare(), first)
        result = f.initialize().json()
        before = deepcopy(self.db.data)
        self.assertEqual(f.initialize().json(), result)
        self.assertEqual(self.db.data, before)

    def test_replay_after_normal_worker_progress_never_resets_world(self):
        f = self.f
        f.prepare()
        self.assertEqual(f.initialize().status_code, 200)
        self.assertEqual(f.submit().status_code, 202)
        harness, models, room = scripted_harness(self.db.work, database=self.db, source="ex_arrival",
            phase="phase_cemetery_visit", disclosures=False)
        room[0] = f.room
        harness.executor(worker_id="opening-test").run_once()
        self.assertEqual(models[0].calls, 2)
        current = f.rooms.room(f.owner, f.room).state_version
        self.assertGreater(current, 1)
        before = deepcopy(self.db.data)
        self.assertEqual(f.initialize().json()["current_state_version"], current)
        self.assertEqual(self.db.data, before)

    def test_players_cannot_prepare_review_list_or_initialize(self):
        f = self.f
        plan = f.prepare()
        for suffix in ("/opening/plans", "/opening/plans/"+plan.plan_id):
            self.assertEqual(f.client.get(f.path+suffix, headers=f.player_headers).status_code, 403)
        self.assertEqual(f.client.post(f.path+"/opening", headers=f.player_headers,
                                     json=f.request.model_dump()).status_code, 403)
        status = f.client.get(f.path+"/opening", headers=f.player_headers)
        self.assertEqual(status.status_code, 200)
        self.assertNotIn("private", status.text)
        self.assertNotIn("phase", status.text)
        self.assertEqual(f.client.post(f.path+"/opening/plans", headers=f.owner_headers,
                                     json=f.spec.model_dump(mode="json")).status_code, 405)

    def test_public_command_rejects_raw_state_and_source_fields(self):
        f = self.f
        f.prepare()
        for name, value in (("phase_id","phase_cemetery_visit"), ("sheet",{}), ("owner_user_id",f.owner.user_id),
                            ("legacy_card_id","arbitrary-card"), ("human_confirmed",True)):
            with self.subTest(name=name):
                body = {**f.request.model_dump(), name:value}
                response = f.client.post(f.path+"/opening", headers=f.owner_headers, json=body)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json(), {"error":"invalid_request"})

    def test_hash_version_and_request_conflicts(self):
        f = self.f
        f.prepare()
        for field, value in (("confirmed_plan_hash","f"*64), ("expected_state_version",1), ("plan_id","missing")):
            response = f.client.post(f.path+"/opening", headers=f.owner_headers,
                                    json={**f.request.model_dump(), field:value})
            self.assertEqual(response.status_code, 409)
        self.assertEqual(f.initialize().status_code, 200)
        response = f.client.post(f.path+"/opening", headers=f.owner_headers,
                                json={**f.request.model_dump(), "request_id":"another"})
        self.assertEqual(response.status_code, 409)
        with self.assertRaises(OpeningConflict):
            f.openings.prepare(f.owner, f.room, f.spec)

    def test_control_reassignment_and_new_unassigned_or_missing_slots_reject(self):
        f = self.f
        f.prepare()
        before = deepcopy(self.db.data)
        f.rooms.assign_character(f.owner, f.room, f.character, None)
        self.assertEqual(f.initialize().status_code, 409)
        self.db.data = deepcopy(before)
        f.rooms.assign_character(f.owner, f.room, f.character, f.owner.user_id)
        self.assertEqual(f.initialize().status_code, 409)
        self.db.data = deepcopy(before)
        f.rooms.create_character(f.owner, f.room, f.player.user_id)
        self.assertEqual(f.initialize().status_code, 409)
        self.db.data = deepcopy(before)
        del self.db.data["controls"][(f.room, f.character)]
        self.assertEqual(f.initialize().status_code, 409)

    def test_removed_controller_or_disabled_owner_cannot_initialize(self):
        f = self.f
        f.prepare()
        f.rooms.remove_member(f.owner, f.room, f.player.user_id)
        self.assertEqual(f.initialize().status_code, 409)
        account = self.db.data["accounts"][f.owner.user_id]
        self.db.data["accounts"][f.owner.user_id] = account.model_copy(update={"active":False})
        self.assertEqual(f.initialize().status_code, 401)

    def test_plan_cannot_be_used_in_another_room(self):
        f = self.f
        f.prepare()
        response = f.client.post("/runtime/sessions", headers=f.owner_headers, json={"request_id":"second-room",
            "scenario_id":f.spec.scenario_id, "scenario_version":f.spec.scenario_version})
        other = response.json()["session_id"]
        with self.assertRaises(OpeningConflict):
            f.openings.initialize(f.owner, other, f.request)

    def test_bound_sources_phase_locations_entities_and_holders_checked(self):
        data = self.f.spec.model_dump(mode="json")
        mutations = [dict(bundle_hash="0"*64), dict(source_refs=["not_source"]), dict(phase_id="not_phase"),
            dict(world={"location_ids":["npc_jefferson"]}), dict(items=[{**data["items"][0],
                "value":{**data["items"][0]["value"], "holder":{"kind":"npc","id":"missing"}}}]),
            dict(npcs=[{**data["npcs"][0], "source_refs":["missing"]}])]
        for mutation in mutations:
            with self.subTest(fields=list(mutation)):
                with self.assertRaises(OpeningConflict):
                    self.f.openings.prepare(self.f.owner, self.f.room, OpeningSpec.model_validate({**data, **mutation}))
        self.assertEqual(self.f.rooms.room(self.f.owner, self.f.room).state_version, 0)

    def test_any_preexisting_runtime_state_prevents_preparation(self):
        f = self.f
        for ns in ("world", "character", "npc", "inventory", "progress", "knowledge"):
            with self.subTest(ns=ns):
                row = StateRecord(session_id=f.room, namespace=ns, entity_id="orphan", version=0, payload={})
                self.db.data["states"][(f.room, ns, "orphan")] = row
                with self.assertRaises(OpeningConflict):
                    f.openings.prepare(f.owner, f.room, f.spec)
                del self.db.data["states"][(f.room, ns, "orphan")]

    def test_historical_canceled_turn_prevents_preparation(self):
        f = self.f
        from src_test.domain.game.contracts import PlayerCommand
        from src_test.service.turn_service import TurnService
        turns = TurnService(self.db.work)
        turn = turns.submit(f.player, f.room, f.character,
            PlayerCommand(command_id="old", expected_state_version=0, message="历史测试"))
        row = self.db.data["turns"][(f.room, turn.turn_id)]
        self.db.data["turns"][(f.room, turn.turn_id)] = type(row).model_validate({**row.model_dump(), "status":"cancelled"})
        self.db.data["slots"].clear()
        with self.assertRaises(OpeningConflict):
            f.openings.prepare(f.owner, f.room, f.spec)

    def test_late_write_or_commit_failure_rolls_back_everything(self):
        f = self.f
        f.prepare()
        before = deepcopy(self.db.data)
        for mode in ("receipt", "commit"):
            class FaultWork(MemoryWork):
                def __enter__(unit):
                    super().__enter__()
                    put = unit.states.put
                    def fail(*args, **kwargs):
                        if mode == "receipt" and args[2] == RECEIPT_ID:
                            raise RuntimeError("test late write failure")
                        return put(*args, **kwargs)
                    unit.states.put = fail
                    return unit
                def commit(unit):
                    if mode == "commit":
                        raise RuntimeError("test commit failure")
                    return super().commit()
            with self.assertRaises(RuntimeError):
                OpeningService(lambda:FaultWork(self.db)).initialize(f.owner, f.room, f.request)
            self.assertEqual(self.db.data, before)
        self.assertEqual(f.initialize().status_code, 200)

    def test_corrupt_plan_and_receipt_fail_closed_without_repair(self):
        f = self.f
        f.prepare()
        key = (f.room, "director", f.plan.plan_id)
        saved = self.db.data["states"][key]
        payload = deepcopy(saved.payload)
        payload["spec"]["characters"][0]["sheet"]["vitals"]["sanity"] = 99
        self.db.data["states"][key] = saved.model_copy(update={"payload":payload})
        self.assertEqual(f.initialize().status_code, 409)
        self.db.data["states"][key] = saved
        self.assertEqual(f.initialize().status_code, 200)
        receipt_key = (f.room, "director", RECEIPT_ID)
        receipt = self.db.data["states"][receipt_key]
        payload = deepcopy(receipt.payload)
        payload["revision_id"] = "nonexistent"
        self.db.data["states"][receipt_key] = receipt.model_copy(update={"payload":payload})
        before = deepcopy(self.db.data)
        self.assertEqual(f.initialize().status_code, 409)
        self.assertEqual(self.db.data, before)

    def test_snapshot_shape_limits_and_duplicate_identity(self):
        data = self.f.spec.model_dump(mode="json")
        for mutation in (dict(characters=data["characters"]*2), dict(world={"location_ids":["location_cemetery"],
                "elapsed_minutes":1}), dict(completed_events=["invented"]), dict(rationale="x"*4001)):
            with self.assertRaises(ValidationError):
                OpeningSpec.model_validate({**data, **mutation})

    def test_explicit_root_selection_preserves_partial_order_without_array_routing(self):
        from hashlib import sha256
        from src_test.domain.scenario.models import ScenarioPackage
        from src_test.domain.scenario.preparation import digest
        from src_test.domain.scenario.releases import ConfirmedScenario
        from tests.settlement_fixtures import order_bundle
        base = order_bundle()  # Synthetic protocol and confirmation double only.
        data = base.definition.model_dump(mode="json")
        data["entities"] = [{"id":"loc_x","kind":"location","name":"测试地点","description":"协议夹具",
                             "source_refs":["quote"]}]
        # Another independent root deliberately appears AFTER ordered phases.
        data["phases"].append({**data["phases"][0], "id":"phase_independent"})
        definition = ScenarioPackage.model_validate(data)
        confirmation = base.confirmation.model_copy(update={"package_content_sha256":digest(data),
            "package_file_sha256":sha256(json.dumps(data).encode()).hexdigest()})
        bundle = ConfirmedScenario(definition=definition, confirmation=confirmation, sources=base.sources)
        f = NewOpeningRoom(self.db.work, bundle=bundle)
        self.addCleanup(f.client.close)
        values = f.spec.model_dump(mode="json")
        values.update(source_refs=["quote"], world={"location_ids":["loc_x"]}, npcs=[], items=[])
        values["characters"][0]["location_id"] = "loc_x"
        for phase in ("phase_b", "phase_c"):
            with self.assertRaises(OpeningConflict):
                f.openings.prepare(f.owner, f.room, OpeningSpec.model_validate({**values,"phase_id":phase}))
        f.spec = OpeningSpec.model_validate({**values,"phase_id":"phase_independent"})
        f.prepare()
        self.assertEqual(f.initialize().status_code, 200)
        with self.db.work() as work:
            self.assertEqual(work.states.get(f.room,"progress","current").payload["entered_phase_ids"], ["phase_independent"])

    def test_immutable_plan_limit_and_bounded_metadata(self):
        f = self.f
        for index in range(20):
            f.openings.prepare(f.owner, f.room, f.spec.model_copy(update={"title":"plan-"+str(index)}))
        with self.assertRaises(OpeningConflict):
            f.prepare()
        plans = f.openings.plans(f.owner,f.room)
        self.assertEqual(len(plans),20)
        self.assertTrue(all("spec" not in value for value in plans))

    def test_exact_replay_reauthorizes_but_allows_later_character_reassignment(self):
        f = self.f
        f.prepare()
        self.assertEqual(f.initialize().status_code,200)
        f.rooms.assign_character(f.owner,f.room,f.character,f.owner.user_id)
        before = deepcopy(self.db.data)
        self.assertEqual(f.initialize().status_code,200)
        self.assertEqual(self.db.data,before)
        member = self.db.data["members"][(f.room,f.owner.user_id)]
        self.db.data["members"][(f.room,f.owner.user_id)] = member.model_copy(update={"active":False})
        self.assertEqual(f.initialize().status_code,403)

    def test_cli_owner_review_initialize_retry_and_player_status(self):
        f = self.f
        f.prepare()
        def run(action, login):
            output = StringIO()
            with patch.object(runtime_client.getpass,"getpass",return_value=PASSWORD), redirect_stdout(output):
                code = runtime_client.main(["--server","http://testserver","--login",login,*action],
                    client_factory=lambda **kw:httpx.Client(transport=bridge(f.client), **kw))
            return code, json.loads(output.getvalue())
        code, review = run(["opening-review","--session",f.room,"--plan-id",f.plan.plan_id],f.owner_login)
        self.assertEqual(code, 0)
        self.assertEqual(review["content_hash"], f.plan.content_hash)
        args = ["initialize","--session",f.room,"--plan-id",f.plan.plan_id,"--plan-hash",f.plan.content_hash,
                "--version","0","--request-id",f.request.request_id]
        code, result = run(args,f.owner_login)
        self.assertEqual(code, 0)
        self.assertEqual(run(args,f.owner_login), (code,result))
        self.assertEqual(run(["opening","--session",f.room],f.player_login)[1]["initialized"], True)
        self.assertEqual(run(["opening-plans","--session",f.room],f.player_login)[0], 1)

    def test_prepare_cli_defaults_no_database_and_requires_review_for_write(self):
        f = self.f
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder)/"opening.json"
            file.write_text(f.spec.model_dump_json(),encoding="utf-8")
            factory = unittest.mock.Mock(return_value=f.openings)
            def run(extra):
                output = StringIO()
                with redirect_stdout(output):
                    code = prepare_opening.main([str(file),*extra], service_factory=factory)
                self.assertNotIn("opening-private-test-note", output.getvalue())
                return code, json.loads(output.getvalue())
            self.assertEqual(run([])[1]["prepared"], False)
            factory.assert_not_called()
            args = ["--apply","--database","explicit-test","--owner",f.owner.user_id,"--session",f.room]
            self.assertEqual(run(args)[0], 1)
            factory.assert_not_called()
            self.assertEqual(run([*args,"--operator-reviewed"])[0], 0)
            self.assertEqual(f.rooms.room(f.owner,f.room).state_version, 0)


if __name__ == "__main__":
    unittest.main()
