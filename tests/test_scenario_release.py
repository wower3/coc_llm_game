from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied,Account,Principal
from src_test.domain.scenario.releases import ConfirmedScenario,CreateSessionRequest,ScenarioConflict
from src_test.infrastructure.content.confirmed_scenario import load_confirmed_scenario,save_confirmed_bundle
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase,MemoryWork
from tests.release_fixtures import confirmed_bundle


class ScenarioReleaseTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        self.owner,self.other=Principal(user_id="owner"),Principal(user_id="other")
        with self.db.work() as work:
            for actor in (self.owner,self.other):
                work.accounts.add(Account(user_id=actor.user_id,login=actor.user_id,password_hash="test-only"))
            work.commit()
        self.scenarios=ScenarioService(self.db.work)
        self.rooms=SessionService(self.db.work)
        self.bundle=confirmed_bundle()

    def request(self,key="request-1",version="test-1"):
        return CreateSessionRequest(request_id=key,scenario_id="release_protocol",scenario_version=version)

    def publish(self,bundle=None):
        return self.scenarios.import_confirmed(self.owner,bundle or self.bundle)

    def test_exact_real_confirmation_and_saved_bundle_match(self):
        root=Path(__file__).resolve().parents[1]
        loaded=load_confirmed_scenario(root/"scenarios/drafts/cemetery_guardian/0.1.0-draft.2/review_manifest.json",
            root/"scenarios/confirmations/cemetery_guardian_slice/0.1.0-draft.2.json",source_root=root)
        saved=ConfirmedScenario.model_validate_json((root/"scenarios/confirmed/cemetery_guardian_slice/0.1.0-draft.2/bundle.json").read_text(encoding="utf-8"))
        self.assertEqual(loaded,saved)
        self.assertEqual(saved.confirmation.scope,"slice")
        self.assertIn("审核通过",saved.confirmation.evidence.text)
        self.assertEqual(len(saved.sources),2)

    def test_content_sources_and_confirmation_cannot_be_substituted(self):
        for change in ("definition","source","confirmation"):
            data=self.bundle.model_dump()
            if change=="definition":data["definition"]["background"]="changed"
            if change=="source":data["sources"][0]["text"]="changed"
            if change=="confirmation":data["confirmation"]["human_confirmed"]=False
            with self.subTest(change=change),self.assertRaises(ValidationError):
                ConfirmedScenario.model_validate(data)
        with self.assertRaises(ValidationError):
            CreateSessionRequest.model_validate({**self.request().model_dump(),"human_confirmed":True})

    def test_published_version_is_idempotent_and_cannot_be_overwritten(self):
        first=self.publish()
        self.assertEqual(self.publish(),first)
        self.assertEqual(len(self.db.data["releases"]),1)
        with self.assertRaises(ScenarioConflict):
            self.publish(confirmed_bundle(title="changed with a different test approval"))
        self.assertEqual(self.scenarios.get(self.owner,"release_protocol","test-1"),first)

    def test_catalog_is_owner_scoped_and_summary_does_not_expose_gm_material(self):
        released=self.publish()
        self.assertEqual(self.scenarios.list(self.other),())
        with self.assertRaises(AccessDenied):
            self.scenarios.get(self.other,"release_protocol","test-1")
        text=released.model_dump_json()
        for private in ("失踪事件","keeper_notes","source_files","reviewer_reference","bundle_hash"):
            self.assertNotIn(private,text)

    def test_unpublished_versions_are_not_usable_for_room_creation(self):
        with self.assertRaises(AccessDenied):
            self.rooms.create_from_release(self.owner,self.request())
        self.assertFalse(self.db.data["sessions"])
        self.publish()
        with self.assertRaises(AccessDenied):
            self.rooms.create_from_release(self.owner,self.request(version="unconfirmed-draft"))
        with self.assertRaises(AccessDenied):
            self.rooms.create_from_release(self.other,self.request())

    def test_room_owner_and_fixed_binding_are_created_atomically_without_plot_progress(self):
        release=self.publish()
        room=self.rooms.create_from_release(self.owner,self.request())
        self.assertEqual(room.state_version,0)
        self.assertEqual(self.db.data["members"][(room.session_id,"owner")].role,"owner")
        binding=self.db.data["session_bindings"][room.session_id]
        self.assertEqual(binding.release_id,release.release_id)
        self.assertEqual(binding.bundle_hash,self.bundle.bundle_hash)
        for name in ("states","events","checks","turns","jobs","outbox"):
            self.assertFalse(self.db.data[name])

    def test_two_rooms_share_definition_but_never_state_or_completion(self):
        self.publish()
        first=self.rooms.create_from_release(self.owner,self.request())
        second=self.rooms.create_from_release(self.owner,self.request("request-2"))
        self.assertNotEqual(first.session_id,second.session_id)
        self.assertEqual(self.rooms.scenario(self.owner,first.session_id),self.rooms.scenario(self.owner,second.session_id))
        with self.db.work() as work:
            work.states.put(first.session_id,"world","test",{"test_only_observation":True})
            work.sessions.advance_version(first.session_id,0)
            work.commit()
        replay=self.rooms.create_from_release(self.owner,self.request())
        self.assertEqual(replay.session_id,first.session_id)
        self.assertEqual(replay.state_version,1)
        self.assertIsNone(self.db.data["states"].get((second.session_id,"world","test")))
        self.assertEqual(self.rooms.room(self.owner,second.session_id).state_version,0)

    def test_new_version_never_upgrades_existing_room_and_request_id_cannot_switch_it(self):
        first=self.publish()
        room=self.rooms.create_from_release(self.owner,self.request())
        newer=self.publish(confirmed_bundle("test-2"))
        self.assertNotEqual(first.release_id,newer.release_id)
        self.assertEqual(self.rooms.scenario(self.owner,room.session_id).version,"test-1")
        with self.assertRaises(ScenarioConflict):
            self.rooms.create_from_release(self.owner,self.request(version="test-2"))
        new_room=self.rooms.create_from_release(self.owner,self.request("request-2","test-2"))
        self.assertEqual(self.rooms.scenario(self.owner,new_room.session_id).version,"test-2")

    def test_failed_binding_rolls_back_room_and_membership(self):
        self.publish()
        before=deepcopy(self.db.data)
        class FailBinding(MemoryWork):
            def __enter__(inner):
                super().__enter__()
                def fail(*args):raise RuntimeError("test-binding-failure")
                inner.session_bindings.add=fail
                return inner
        with self.assertRaises(RuntimeError):
            SessionService(lambda:FailBinding(self.db)).create_from_release(self.owner,self.request())
        self.assertEqual(before,self.db.data)

    def test_revoked_account_cannot_import_or_create_or_replay(self):
        self.publish()
        self.rooms.create_from_release(self.owner,self.request())
        self.db.data["accounts"]["owner"]=self.db.data["accounts"]["owner"].model_copy(update={"active":False})
        for call in (lambda:self.publish(),lambda:self.rooms.create_from_release(self.owner,self.request()),
                     lambda:self.scenarios.list(self.owner)):
            with self.assertRaises(AccessDenied):call()

    def test_bound_release_provides_saved_original_and_decomposition_to_internal_reader(self):
        self.publish()
        room=self.rooms.create_from_release(self.owner,self.request())
        with patch.object(Path,"read_text",side_effect=FileNotFoundError("test-source-removed")):
            with self.db.work() as work:
                SessionService.require_member(work,self.owner,room.session_id)
                release=ScenarioService.bound_release(work,work.sessions.get(room.session_id))
                self.assertEqual(release.bundle.sources[0].text,self.bundle.sources[0].text)
                self.assertEqual(release.bundle.definition,self.bundle.definition)

    def test_existing_room_replay_never_acquires_the_room_row_lock(self):
        self.publish()
        first=self.rooms.create_from_release(self.owner,self.request())
        class RejectRoomLock(MemoryWork):
            def __enter__(inner):
                super().__enter__()
                def fail(*args):raise AssertionError("replay must not invert room/account lock order")
                inner.sessions.lock=fail
                return inner
        self.assertEqual(SessionService(lambda:RejectRoomLock(self.db)).create_from_release(self.owner,self.request()),first)

    def test_member_can_see_bound_summary_but_not_create_from_owners_private_release(self):
        self.publish()
        room=self.rooms.create_from_release(self.owner,self.request())
        self.rooms.add_member(self.owner,room.session_id,self.other.user_id)
        self.assertEqual(self.rooms.scenario(self.other,room.session_id).version,"test-1")
        with self.assertRaises(AccessDenied):
            self.rooms.create_from_release(self.other,self.request())

    def test_modified_source_file_invalidates_confirmation_and_bundle_export_never_overwrites(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            package=root/"scenario.json"
            package.write_text(json.dumps(self.bundle.definition.model_dump(mode="json"),ensure_ascii=False,indent=2),encoding="utf-8",newline="\n")
            (root/"source.txt").write_text(self.bundle.sources[0].text,encoding="utf-8")
            confirmation=root/"confirmation.json"
            confirmation.write_text(self.bundle.confirmation.model_dump_json(),encoding="utf-8")
            review={"package_path":"scenario.json","scenario_id":self.bundle.definition.scenario_id,
                "version":self.bundle.definition.version,"package_content_sha256":self.bundle.confirmation.package_content_sha256,
                "package_file_sha256":self.bundle.confirmation.package_file_sha256,
                "source_files":[s.model_dump() for s in self.bundle.confirmation.source_files]}
            manifest=root/"review.json"
            manifest.write_text(json.dumps(review),encoding="utf-8")
            loaded=load_confirmed_scenario(manifest,confirmation,source_root=root)
            self.assertEqual(loaded,self.bundle)
            output=root/"bundle.json"
            save_confirmed_bundle(loaded,output)
            with self.assertRaises(FileExistsError):save_confirmed_bundle(loaded,output)
            (root/"source.txt").write_text("modified",encoding="utf-8")
            with self.assertRaises(ValueError):load_confirmed_scenario(manifest,confirmation,source_root=root)


if __name__=="__main__":unittest.main()
