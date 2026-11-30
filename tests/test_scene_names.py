"""Name lookup is deterministic metadata handling, not a scene-selection agent."""
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest

from pydantic import ValidationError
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.service.harness.scene_names import SceneNameRejected, resolve_scene_name, available_scene_names
from src_test.service.harness.short_tools import SubmitBriefSettlement, SubmitNamedBriefSettlement


def bind_fixture_scene_names(database):
    """Extend only the explicitly synthetic protocol release, never real user data."""
    for key, release in list(database.data["releases"].items()):
        values = release.bundle.definition.model_dump(mode="json")
        values["entities"] = [{"id": k, "kind": "location", "name": n, "description": "协议测试地点",
                               "source_refs": ["quote"]} for k,n in (("loc_x", "宅邸"), ("loc_y", "附近街区"))]
        definition = ScenarioPackage.model_validate(values)
        confirmation = release.bundle.confirmation.model_copy(update={
            "package_content_sha256": digest(values), "package_file_sha256": sha256(json.dumps(values).encode()).hexdigest()})
        bundle = ConfirmedScenario(definition=definition, confirmation=confirmation, sources=release.bundle.sources)
        database.data["releases"][key] = release.model_copy(update={"bundle": bundle, "bundle_hash": bundle.bundle_hash})
        for room, binding in list(database.data["session_bindings"].items()):
            if binding.release_id == key:
                database.data["session_bindings"][room] = binding.model_copy(update={"bundle_hash": bundle.bundle_hash})


def bundle(names):
    return SimpleNamespace(definition=SimpleNamespace(entities=[
        SimpleNamespace(id=key, name=name, kind="location") for key,name in names]), scenes={})


class SceneNameTests(unittest.TestCase):
    def test_chinese_names_map_to_registered_ids(self):
        b=bundle([("loc_x","宅邸"),("loc_y","附近街区")])
        self.assertEqual(resolve_scene_name(b, ("loc_x","loc_y"), " 附近街区 "), "loc_y")
        self.assertEqual(available_scene_names(b, ("loc_x","loc_y"),"loc_x","free"),("宅邸","附近街区"))

    def test_unknown_id_and_material_ref_are_rejected_with_chinese_candidates(self):
        b=bundle([("loc_y","附近街区")])
        for target in ("neighborhood","loc_y","不存在的地点"):
            with self.assertRaises(SceneNameRejected) as caught:
                resolve_scene_name(b,("loc_y",),target)
            self.assertIn("附近街区",caught.exception.instruction)
            self.assertNotIn("loc_y",caught.exception.instruction)

    def test_unregistered_location_is_not_a_target_or_a_suggested_name(self):
        b=bundle([("loc_x","宅邸"),("loc_y","保密地点")])
        with self.assertRaises(SceneNameRejected) as caught: resolve_scene_name(b,("loc_x",),"保密地点")
        self.assertNotIn("保密地点",caught.exception.instruction)

    def test_duplicate_name_never_selects_an_arbitrary_location(self):
        b=bundle([("loc_x","同名街区"),("loc_y","同名街区")])
        with self.assertRaises(SceneNameRejected) as caught:resolve_scene_name(b,("loc_x","loc_y"),"同名街区")
        self.assertEqual(caught.exception.code,"scene_name_ambiguous")

    def test_short_authored_room_title_is_an_alias_but_long_hosting_guide_is_not(self):
        b=bundle([("loc_x","陵墓")]);b.scenes={"loc_x":SimpleNamespace(guidance="陵墓门外")}
        self.assertEqual(resolve_scene_name(b,("loc_x",),"陵墓门外"),"loc_x")
        b.scenes["loc_x"].guidance="主持秘密\n将来的剧情"
        with self.assertRaises(SceneNameRejected):resolve_scene_name(b,("loc_x",),"主持秘密\n将来的剧情")

    def test_named_contract_has_no_ascii_id_pattern_and_old_contract_is_retained(self):
        request=SubmitNamedBriefSettlement(settlement={"facts":"调查员走到附近街区。","move_to":"附近街区"},reply="你抵达街区。")
        self.assertEqual(request.settlement.move_to,"附近街区")
        with self.assertRaises(ValidationError):SubmitBriefSettlement.model_validate(request.model_dump())

    def test_lookup_is_bound_to_each_scenario_version(self):
        a=bundle([("loc_a","图书馆")]);b=bundle([("loc_b","图书馆")])
        self.assertEqual(resolve_scene_name(a,("loc_a",),"图书馆"),"loc_a")
        self.assertEqual(resolve_scene_name(b,("loc_b",),"图书馆"),"loc_b")
