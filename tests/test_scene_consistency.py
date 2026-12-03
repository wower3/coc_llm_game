"""End-position contracts, reviewed movement and version-pinned recovery."""
import json
from pathlib import Path
import unittest

from pydantic import ValidationError

from src_test.domain.game.scene_connections import SceneConnections
from src_test.service.harness.scene_connections import TOPOLOGY_KEY, read_connections
from src_test.service.harness.scene_names import SceneNameRejected
from src_test.service.harness.short_tools import SubmitFinishedSceneSettlement
from tests import test_atomic_director_tools as fixtures
from tests.test_director_actions import call
from tests.test_scene_names import bind_fixture_scene_names


def candidate(scene="附近街区", facts="调查员实际抵达附近街区。", reply="你来到附近街区。"):
    return {"settlement": {"facts": facts, "scene_after": scene}, "reply": reply, "evidence": ["quote"]}


class SceneConsistencyTests(unittest.TestCase):
    start = fixtures.AtomicDirectorToolsTests.start
    harness = fixtures.AtomicDirectorToolsTests.harness

    def prepare(self, *, connected=True):
        self.start()
        bind_fixture_scene_names(self.db)
        release = next(iter(self.db.data["releases"].values()))
        self.bundle = release.bundle
        self.topology = SceneConnections(bundle_hash=self.bundle.bundle_hash, connections=tuple(
            {"origin": a, "destination": b, "condition": "实际完成行程；计划不算抵达。", "source_refs": ["quote"]}
            for a,b in (("loc_x", "loc_y"), ("loc_y", "loc_x")) if connected))
        with self.db.work() as work:
            row = work.states.get("room-a", "character", "actor-a")
            value = row.model_dump()["payload"]
            value["current"]["location_id"] = "loc_x"
            work.states.put("room-a", "character", "actor-a", value, expected_version=row.version)
            work.states.put("room-a", "director", TOPOLOGY_KEY, self.topology.model_dump(mode="json"))
            work.commit()

    def location(self):
        return self.db.data["states"][("room-a", "character", "actor-a")].payload["current"]["location_id"]

    def test_scene_is_required_and_legacy_move_field_cannot_replace_it(self):
        for settlement in ({"facts": "留在原地。"}, {"facts": "抵达。", "move_to": "附近街区"},
                           {"facts": "留在原地。", "scene_after": "  "}):
            with self.assertRaises(ValidationError):
                SubmitFinishedSceneSettlement(settlement=settlement, reply="正文。")

    def test_arrival_changes_storage_and_shows_actual_positions_to_reviewer(self):
        self.prepare()
        h = self.harness([call("propose_turn", candidate())], version=28)
        self.assertEqual(h.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(self.location(), "loc_y")
        prompt = self.model.requests[0][1]["content"]
        self.assertIn("直接相连的场景", prompt)
        self.assertIn("实际完成行程", prompt)
        packet = self.reviewer.requests[0][1]["content"]
        self.assertIn("当前已确认场景：宅邸", packet)
        self.assertIn("本轮拟结算后场景：附近街区", packet)
        self.assertIn("本次连接条件", packet)
        self.assertEqual(h.reviewed_director.reviewer.semantic_version, 15)
        self.assertEqual(self.reviewer.calls, 1)

    def test_plan_to_go_stays_and_creates_no_move(self):
        self.prepare()
        h = self.harness([call("propose_turn", candidate("宅邸", "调查员询问去街区的路线，尚未出发。",
                                                        "你仍在宅邸，托马斯指了指街道。"))], version=28)
        self.assertEqual(h.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(self.location(), "loc_x")
        self.assertIn("保持原场景", self.reviewer.requests[0][1]["content"])

    def test_unconnected_destination_is_rejected_before_review_and_can_be_revised(self):
        self.prepare(connected=False)
        h = self.harness([call("propose_turn", candidate(), "bad"),
            call("propose_turn", candidate("宅邸", "调查员仍在宅邸，尚未出发。", "你暂时留在宅邸。"), "fix")], version=28)
        self.assertEqual(h.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(self.location(), "loc_x")
        feedback = json.loads(self.model.requests[1][-1]["content"])
        self.assertEqual(feedback["code"], "scene_not_connected")
        self.assertEqual(self.reviewer.calls, 1)

    def test_missing_scene_is_rejected_and_correction_can_complete(self):
        self.prepare()
        missing = candidate(); del missing["settlement"]["scene_after"]
        h = self.harness([call("propose_turn", missing, "missing"),
                          call("propose_turn", candidate(), "correct")], version=28)
        self.assertEqual(h.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(self.location(), "loc_y")
        self.assertEqual(self.model.calls, 2)
        self.assertEqual(self.reviewer.calls, 1)

    def test_each_revision_appends_its_own_position_comparison(self):
        self.prepare()
        h = self.harness([call("propose_turn", candidate("宅邸"), "contradictory"),
                          call("propose_turn", candidate(), "revised")], version=28, review=("revise", "approve"))
        self.assertEqual(h.reviewed_director.run(self.execution).status, "completed")
        first, second = self.reviewer.requests
        self.assertIn("本轮拟结算后场景：宅邸", first[1]["content"])
        self.assertIn("本轮拟结算后场景：附近街区", second[-1]["content"])
        self.assertEqual(self.location(), "loc_y")

    def test_absent_config_allows_staying_but_not_moving(self):
        self.prepare()
        del self.db.data["states"][("room-a", "director", TOPOLOGY_KEY)]
        h = self.harness([call("propose_turn", candidate(), "no-config"),
            call("propose_turn", candidate("宅邸", "调查员留在原地。", "你留在宅邸。"), "stay")], version=28)
        self.assertEqual(h.reviewed_director.run(self.execution).status, "completed")
        self.assertEqual(json.loads(self.model.requests[1][-1]["content"])["code"], "scene_connections_not_configured")
        self.assertEqual(self.location(), "loc_x")

    def test_invalid_source_or_bundle_cannot_be_used(self):
        self.prepare()
        for changes in ({"bundle_hash": "0"*64}, {"connections": [{"origin": "loc_x", "destination": "loc_y",
                "condition": "条件", "source_refs": ["not_present"]}]}):
            topology = SceneConnections.model_validate({**self.topology.model_dump(), **changes})
            with self.db.work() as work:
                row = work.states.get("room-a", "director", TOPOLOGY_KEY)
                work.states.put("room-a", "director", TOPOLOGY_KEY, topology.model_dump(mode="json"), expected_version=row.version)
                work.commit()
            with self.db.work() as work, self.assertRaises(SceneNameRejected):
                read_connections(work, "room-a", self.bundle, ("loc_x", "loc_y"))

    def test_retired_scene_protocols_do_not_restore_old_releases(self):
        from history.harness.director_runner import work_id
        for version in (22, 25, 26, 27):
            with self.subTest(version=version):
                self.prepare()
                args = {"settlement": {"facts": "调查员留在宅邸。"}, "reply": "你留在宅邸。", "evidence": ["quote"]}
                old = self.harness([call("propose_turn", args)], version=version).reviewed_director.director
                run = old.run(self.execution)
                h = self.harness([], version=28)
                from copy import deepcopy
                from src_test.domain.game.director import DirectorConflict
                before = deepcopy(self.db.data)
                with self.assertRaises(DirectorConflict):
                    h.reviewed_director.director.run(self.execution)
                self.assertEqual(self.model.calls, 0)
                self.assertEqual(self.db.data, before)

    def test_duplicate_or_self_edges_are_not_accepted(self):
        edge = {"origin": "loc_x", "destination": "loc_y", "condition": "行程", "source_refs": ["quote"]}
        for edges in ((edge, edge), ({**edge, "destination": "loc_x"},)):
            with self.assertRaises(ValidationError): SceneConnections(bundle_hash="0"*64, connections=edges)

    def test_pdf_configuration_covers_all_fourteen_registered_scenes(self):
        from scripts.playtest_pdf import load_room_trial
        from scripts.playtest_scene_connections import load_connections
        root = Path(__file__).resolve().parents[1]
        source = Path.home()/"Downloads"
        try: bundle = load_room_trial(root, source, public_room_directory=True)
        except FileNotFoundError: self.skipTest("private PDF transcript is unavailable")
        topology = load_connections(root, bundle)
        self.assertEqual({e.origin for e in topology.connections}, set(bundle.scenes))
        self.assertEqual({e.destination for e in topology.connections}, set(bundle.scenes))
        self.assertEqual(len(bundle.scenes), 14)
