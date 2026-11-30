"""Opt-in real model call chain, separate from unit tests and narrative approval."""

import os
from pathlib import Path
import time
import unittest

from src_test.config.settings import load_settings
from src_test.domain.game.access import Account, Principal
from src_test.domain.scenario.preparation import PreparationRequest
from src_test.infrastructure.llm.preparation_model import PreparationModel
from src_test.service.content_service import ContentService, PreparationExecutor
from tests.fakes_runtime import MemoryDatabase


@unittest.skipUnless(os.getenv("COC_RUN_MODEL_TESTS") == "1", "explicit real model opt-in required")
class PreparationModelSmokeTests(unittest.TestCase):
    def test_original_source_to_unconfirmed_draft_with_real_model(self):
        settings = load_settings()
        model_settings = settings.preparation or settings.director
        model_settings.require_connection()
        model = PreparationModel(model_settings, max_calls=6)
        database = MemoryDatabase()
        actor = Principal(user_id="model-smoke-owner")
        with database.work() as work:
            work.accounts.add(Account(user_id=actor.user_id, login=actor.user_id, password_hash="test-only"))
            work.commit()
        root = Path(__file__).resolve().parents[1]
        source = "scenes/开始-连接-结尾.txt"
        request = PreparationRequest(request_id="model-smoke-1", scenario_id="preparation_smoke",
            version="0.0.0-smoke", title="守墓人原文局部准备烟雾检查（未确认）", sources=({
                "id":"original_intro", "path":source, "kind":"original", "text":(root/source).read_text(encoding="utf-8-sig")},))
        service = ContentService(database.work, model.profile)
        view = service.create(actor, request)
        executor = PreparationExecutor(service, model, ttl_seconds=3600)
        for _ in range(12):
            executor.run_once(task_id=view.task_id)
            current = service.get(actor, view.task_id)
            if current.status in ("awaiting_review", "failed"):
                break
            if current.error_code:
                time.sleep(1.1)
        self.assertEqual(current.status, "awaiting_review", current.model_dump_json())
        draft = service.draft(actor, view.task_id)
        self.assertFalse(draft.human_confirmed)
        self.assertEqual(draft.package.status, "draft")
        self.assertTrue(draft.package.excerpts)
        print({"real_model":model.profile.model, "model_calls":current.model_calls,
            "chunks":current.total_chunks, "excerpts":len(draft.package.excerpts),
            "phases":len(draft.package.phases), "review_issues":len(draft.review_issues),
            "human_confirmed":False}, flush=True)


if __name__ == "__main__":
    unittest.main()
