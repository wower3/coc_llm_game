"""Real read-only Director smoke, distinct from module approval and broad evals."""

import os
import unittest

from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorLimits
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.director_runner import DirectorRunner
from tests.director_fixtures import seed_director
from tests.fakes_runtime import MemoryDatabase


@unittest.skipUnless(os.getenv("COC_RUN_DIRECTOR_MODEL_TESTS")=="1","explicit real Director model opt-in required")
class DirectorModelSmokeTests(unittest.TestCase):
    def test_real_model_reads_original_and_proposes_new_method_without_progress_write(self):
        settings=load_settings()
        settings.director.require_connection()
        database=MemoryDatabase()
        owner,player,other,execution=seed_director(database,actual=True,message=(
            "请先使用只读工具核对守墓人原文，再提出下一步候选：我不送酒，先说明我想帮忙整理墓地，"
            "问他现在最需要什么；听到影子传闻也不等于已经到了后面的结局。尚未执行交谈或任何检定。"))
        model=CompatibleDirectorModel(settings.director)
        runner=DirectorRunner(database.work,model,limits=DirectorLimits(max_model_calls=4,max_tool_calls=8,max_revisions=1))
        result=runner.run(execution)
        print({"model":model.model,"status":result.status,"reserved_model_calls":result.reserved_calls,
            "read_tool_calls":result.tool_calls,"revisions":result.revisions,"error_code":result.error_code,
            "validation_paths":result.validation_paths,"world_writes":0},flush=True)
        self.assertEqual(result.status,"draft_ready")
        self.assertGreaterEqual(result.tool_calls,1)
        self.assertEqual(result.draft.assessment.confirmed_phase_id,"phase_cemetery_visit")
        self.assertIn(result.draft.assessment.assessment,("continue_current","need_more_evidence"))
        self.assertFalse(result.draft.proposal.facts)
        with database.work() as work:
            self.assertEqual(work.sessions.get("room-a").state_version,2)
            self.assertEqual(work.states.get("room-a","progress","current").payload["confirmed_phase_id"],"phase_cemetery_visit")
            self.assertEqual(len(work.events.list("room-a")),1)
        print({"confirmed_phase":result.draft.assessment.confirmed_phase_id,
            "assessment":result.draft.assessment.assessment,"candidate_action_kind":result.draft.proposal.action.kind,
            "raw_model_output_logged":False,"semantic_generalization_proven":False},flush=True)
