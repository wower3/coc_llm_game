from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from src_test.config.settings import ModelSettings
from src_test.domain.game.access import AccessDenied, Account, Principal
from src_test.domain.scenario.preparation import ChunkAnalysis, InvalidPreparationOutput, PreparationConflict, digest, split_sources
from src_test.infrastructure.content.preparation_files import export_prepared_draft, load_preparation_request
from src_test.infrastructure.content.scenario_loader import load_scenario_draft
from src_test.infrastructure.llm.preparation_model import PreparationModel
from src_test.service.content_service import ContentService, PreparationExecutor
from tests.fakes_runtime import MemoryDatabase
from tests.preparation_fixtures import FakePreparationModel, profile, request


class ContentServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.now = 1000000
        self.db.clock = lambda: self.now
        self.owner, self.other = Principal(user_id="owner"), Principal(user_id="other")
        with self.db.work() as work:
            for actor in (self.owner, self.other):
                work.accounts.add(Account(user_id=actor.user_id, login=actor.user_id, password_hash="test-only"))
            work.commit()
        self.profile = profile()
        self.service = ContentService(self.db.work, self.profile)
        self.view = self.service.create(self.owner, request())

    def claim(self, worker="worker", ttl=30):
        return self.service.claim(self.view.task_id, worker_id=worker, ttl_seconds=ttl)

    def complete(self):
        model = FakePreparationModel(self.profile)
        executor = PreparationExecutor(self.service, model)
        while executor.run_once(task_id=self.view.task_id):
            pass
        return self.service.draft(self.owner, self.view.task_id)

    def test_request_deduplication_and_immutable_input(self):
        self.assertEqual(self.service.create(self.owner, request()), self.view)
        with self.assertRaises(PreparationConflict):
            self.service.create(self.owner, request(text="changed"))
        second = self.service.create(self.other, request())
        self.assertNotEqual(second.task_id, self.view.task_id)
        task = self.db.data["preparations"][self.view.task_id]
        with self.assertRaises(ValidationError):
            type(task).model_validate({**task.model_dump(), "request": request(text="changed").model_dump()})

    def test_owner_only_status_sources_draft_cancel_and_retry(self):
        for call in (self.service.get, self.service.sources, self.service.draft):
            with self.assertRaises(AccessDenied):
                call(self.other, self.view.task_id)
        for call in (self.service.cancel, self.service.retry_failed):
            with self.assertRaises(AccessDenied):
                call(self.other, self.view.task_id, expected_revision=0)
        status = self.service.get(self.owner, self.view.task_id).model_dump_json()
        for private in ("村民", "lease_id", "source_hash", "request_hash", "worker_id"):
            self.assertNotIn(private, status)

    def test_text_snapshot_and_overlapping_offsets_are_exact(self):
        text = "  " + "资料与线索。" * 80 + "\n"
        value = request("large", text)
        self.assertEqual(value.sources[0].text, text)
        chunks = split_sources(value, self.profile)
        self.assertEqual(chunks[0].start, 0)
        self.assertEqual(chunks[-1].end, len(text))
        for previous, current in zip(chunks, chunks[1:]):
            self.assertEqual(previous.end-current.start, 20)
            self.assertEqual(current.text, text[current.start:current.end])
        with self.assertRaises(PreparationConflict):
            self.service.create(self.owner, request("too-large", "a" * 2000))

    def test_expired_claim_reserves_budget_and_fences_old_output(self):
        first = self.claim()
        self.assertIsNone(self.claim("other-worker"))
        self.now = first.lease_until
        second = self.claim("replacement")
        self.assertEqual(second.model_calls, 2)
        model = FakePreparationModel(self.profile)
        with self.assertRaises(PreparationConflict):
            self.service.record(first, model.extract(first, split_sources(first.request, first.profile)[0]))
        self.service.record(second, model.extract(second, self.service.context(second)))
        self.assertEqual(self.service.get(self.owner, self.view.task_id).completed_chunks, 1)

    def test_saved_analysis_survives_restart_and_is_not_called_again(self):
        first = self.claim()
        model = FakePreparationModel(self.profile)
        analysis = model.extract(first, self.service.context(first))
        result = self.service.record(first, analysis)
        self.assertEqual(self.service.record(first, analysis), result)
        restarted = ContentService(self.db.work, self.profile)
        executor = PreparationExecutor(restarted, model)
        self.assertTrue(executor.run_once(task_id=self.view.task_id))
        self.assertEqual(model.calls, [(self.view.task_id, 0), (self.view.task_id, "draft")])
        self.assertEqual(restarted.get(self.owner, self.view.task_id).status, "awaiting_review")

    def test_false_quote_is_rejected_and_only_validated_paths_are_recorded(self):
        claim = self.claim()
        invalid = ChunkAnalysis(summary="test", findings=({"kind": "phase", "statement": "test",
            "quote": "This never occurred in the source.", "basis": "explicit"},))
        with self.assertRaises(InvalidPreparationOutput) as caught:
            self.service.record(claim, invalid)
        self.service.fail(claim, error_code=caught.exception.code, paths=caught.exception.paths)
        view = self.service.get(self.owner, self.view.task_id)
        self.assertEqual(view.error_code, "invalid_source")
        self.assertEqual(view.completed_chunks, 0)
        self.assertNotIn("This never", view.model_dump_json())

    def test_assembly_cannot_publish_fake_sources_or_missing_references(self):
        claim = self.claim()
        model = FakePreparationModel(self.profile)
        self.service.record(claim, model.extract(claim, self.service.context(claim)))
        claim = self.claim()
        output = model.assemble(claim, self.service.context(claim)).model_dump()
        output["status"] = "published"
        with self.assertRaises(InvalidPreparationOutput):
            self.service.record(claim, output)
        del output["status"]
        output["phases"][0]["source_refs"] = ["fabricated"]
        with self.assertRaises(InvalidPreparationOutput):
            self.service.record(claim, output)
        self.assertIsNone(self.db.data["preparations"][self.view.task_id].draft_hash)

    def test_ready_draft_has_exact_provenance_questions_and_no_confirmation(self):
        draft = self.complete()
        self.assertEqual(draft.package.status, "draft")
        self.assertFalse(draft.human_confirmed)
        self.assertTrue(draft.review_issues)
        self.assertEqual(draft.analysis_notes[0].analysis.open_questions,("片段未给出完整结局，需要人检查范围。",))
        self.assertEqual(draft.analysis_notes[0].analysis.findings[0].basis,"inferred")
        self.assertEqual(draft.package.excerpts[0].document_id, "source_1")
        with self.assertRaises(PreparationConflict):
            self.service.cancel(self.owner, self.view.task_id,
                expected_revision=self.service.get(self.owner, self.view.task_id).revision)

    def test_budget_is_durable_across_crashes_and_cannot_be_refunded(self):
        for _ in range(3):
            claim = self.claim()
            self.now = claim.lease_until
        self.assertIsNone(self.claim())
        failed = self.service.get(self.owner, self.view.task_id)
        self.assertEqual(failed.error_code, "attempts_exhausted")
        self.service.retry_failed(self.owner, self.view.task_id, expected_revision=failed.revision)
        for _ in range(3):
            claim = self.claim()
            self.now = claim.lease_until
        self.assertIsNone(self.claim())
        failed = self.service.get(self.owner, self.view.task_id)
        self.assertEqual(failed.model_calls, 6)
        with self.assertRaises(PreparationConflict):
            self.service.retry_failed(self.owner, self.view.task_id, expected_revision=failed.revision)

    def test_cancel_or_owner_revocation_during_model_call_prevents_writes(self):
        claim = self.claim()
        self.service.cancel(self.owner, self.view.task_id, expected_revision=claim.revision)
        with self.assertRaises(PreparationConflict):
            self.service.record(claim, {"summary": "ignored"})
        second = self.service.create(self.owner, request("second"))
        claim = self.service.claim(second.task_id, worker_id="worker")
        account = self.db.data["accounts"]["owner"]
        self.db.data["accounts"]["owner"] = account.model_copy(update={"active": False})
        with self.assertRaises(AccessDenied):
            self.service.record(claim, {"summary": "ignored"})
        self.now = claim.lease_until
        self.assertIsNone(self.service.claim(second.task_id, worker_id="other"))
        self.assertEqual(self.db.data["preparations"][second.task_id].error_code, "owner_inactive")

    def test_models_run_outside_transaction_and_preparation_never_touches_live_state(self):
        original = deepcopy({k: v for k, v in self.db.data.items() if k not in ("preparations", "preparation_results")})
        def check():
            self.assertEqual(self.db.active_works, 0)
        model = FakePreparationModel(self.profile, before_call=check)
        executor = PreparationExecutor(self.service, model)
        self.assertTrue(executor.run_once(task_id=self.view.task_id))
        self.assertTrue(executor.run_once(task_id=self.view.task_id))
        self.assertEqual(original, {k: v for k, v in self.db.data.items() if k not in ("preparations", "preparation_results")})
        executor.close()
        self.assertFalse(executor.run_once())

    def test_model_profile_change_stops_old_task_and_model_errors_are_redacted(self):
        changed = self.profile.model_copy(update={"model": "new-model"})
        self.assertIsNone(self.service.claim(self.view.task_id, worker_id="worker", profile=changed))
        self.assertEqual(self.service.get(self.owner, self.view.task_id).error_code, "profile_changed")
        retried = self.service.retry_failed(self.owner, self.view.task_id,
            expected_revision=self.service.get(self.owner, self.view.task_id).revision)
        model = FakePreparationModel(self.profile)
        def fail(*args):
            raise RuntimeError("private-provider-secret")
        model.extract = fail
        self.assertTrue(PreparationExecutor(self.service, model).run_once(task_id=retried.task_id))
        self.assertNotIn("private-provider-secret", self.service.get(self.owner, retried.task_id).model_dump_json())

    def test_export_uses_snapshots_after_original_changes_and_never_overwrites(self):
        draft = self.complete()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exported = export_prepared_draft(draft, self.service.sources(self.owner, self.view.task_id), directory=root/"export")
            loaded = load_scenario_draft(exported/"scenario.json", source_root=exported)
            self.assertEqual(loaded, draft.package)
            with self.assertRaises(FileExistsError):
                export_prepared_draft(draft, self.service.sources(self.owner, self.view.task_id), directory=exported)

    def test_multi_chunk_resume_and_failure_between_result_and_cursor_are_atomic(self):
        initial = request("multi", "调查线索允许多种取证办法。" * 40)
        view = self.service.create(self.owner, initial)
        claim = self.service.claim(view.task_id, worker_id="worker")
        model = FakePreparationModel(self.profile)
        analysis = model.extract(claim, self.service.context(claim))
        original_work = self.db.work
        class FailSave(type(original_work())):
            def __enter__(inner):
                super().__enter__()
                def fail(*args, **kwargs):
                    raise RuntimeError("test-cursor-save-failure")
                inner.preparations.save = fail
                return inner
        with self.assertRaises(RuntimeError):
            ContentService(lambda: FailSave(self.db), self.profile).record(claim, analysis)
        self.assertNotIn((view.task_id,"chunk-0000"), self.db.data["preparation_results"])
        self.assertEqual(self.service.get(self.owner, view.task_id).completed_chunks, 0)
        self.service.record(claim, analysis)
        executor = PreparationExecutor(ContentService(self.db.work, self.profile), model)
        while executor.run_once(task_id=view.task_id):
            pass
        self.assertEqual(sum(key==0 for _, key in model.calls),1)
        self.assertEqual(self.service.get(self.owner, view.task_id).status,"awaiting_review")

    def test_manifest_import_confines_paths_and_preserves_text(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = request().model_dump()
            data["sources"][0].pop("text")
            path = root/"manifest.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            (root/"sources").mkdir()
            (root/"sources/protocol.txt").write_text("  original text\n", encoding="utf-8")
            imported = load_preparation_request(path, source_root=root)
            self.assertEqual(imported.sources[0].text, "  original text\n")
            data["sources"][0]["path"] = "../outside.md"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_preparation_request(path, source_root=root)

    def test_adapter_uses_separate_calls_strict_json_and_no_automatic_retries(self):
        class Client:
            def invoke(inner, messages):
                inner.messages = messages
                return SimpleNamespace(content='{"summary":"ok","findings":[],"open_questions":[]}')
        client = Client()
        model = PreparationModel(ModelSettings("test", "not-used", "https://example.invalid", 0.2, 30), client=client)
        self.service = ContentService(self.db.work, model.profile)
        self.view = self.service.create(self.owner, request("current-adapter"))
        claim = self.claim()
        value = model.extract(claim, self.service.context(claim))
        self.assertEqual(value.summary, "ok")
        self.assertEqual(len(client.messages), 2)
        self.assertNotIn("not-used", client.messages[0].content)
        client.invoke = lambda messages: SimpleNamespace(content='{"summary":"ok","secret_extra_key":"private"}')
        with self.assertRaises(InvalidPreparationOutput) as caught:
            model.extract(claim, self.service.context(claim))
        self.assertEqual(caught.exception.paths, ("unknown_field",))

    def test_permanent_provider_failure_stops_after_one_reserved_call(self):
        class Rejection(Exception):
            status_code = 400
        class Client:
            def invoke(inner, messages):
                raise Rejection("private-billing-response")
        model = PreparationModel(ModelSettings("test", "not-used", "https://example.invalid", 0.2, 30), client=Client())
        service = ContentService(self.db.work, model.profile)
        view = service.create(self.owner, request("permanent-failure"))
        executor = PreparationExecutor(service, model)
        executor.run_once(task_id=view.task_id)
        result = service.get(self.owner, view.task_id)
        self.assertEqual((result.status, result.error_code, result.model_calls),("failed","model_unavailable",1))
        self.assertFalse(executor.run_once(task_id=view.task_id))
        self.assertNotIn("private-billing",result.model_dump_json())

    def test_full_draft_round_trip_preserves_all_analysis_questions_without_model_filtering(self):
        draft = self.complete()
        self.assertTrue(draft.analysis_notes)
        self.assertEqual(type(draft).model_validate_json(draft.model_dump_json()),draft)

    def test_json_mode_and_disabled_sdk_retries_are_part_of_the_actual_client_config(self):
        settings=ModelSettings("test", "not-used", "https://example.invalid",0.2,30,json_mode=True)
        model=PreparationModel(settings)
        self.service = ContentService(self.db.work, model.profile)
        self.view = self.service.create(self.owner, request("current-adapter"))
        claim=self.claim()
        with patch("langchain_openai.ChatOpenAI") as client:
            client.return_value.invoke.return_value=SimpleNamespace(content='{"summary":"ok"}')
            model.extract(claim,self.service.context(claim))
            self.assertEqual(client.call_args.kwargs["max_retries"],0)
            self.assertEqual(client.call_args.kwargs["model_kwargs"]["response_format"],{"type":"json_object"})
        self.assertNotEqual(model.profile.configuration_hash,PreparationModel(replace(settings,json_mode=False)).profile.configuration_hash)


if __name__ == "__main__":
    unittest.main()
