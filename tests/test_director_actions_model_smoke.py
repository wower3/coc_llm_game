"""Actual model / rule-tool protocol; not broad narrative or semantic review."""

import os
import unittest

from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorLimits
from src_test.domain.game.settlement import ReviewRequired
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from tests.director_fixtures import seed_director
from tests.fakes_runtime import MemoryDatabase


@unittest.skipUnless(os.getenv("COC_RUN_DIRECTOR_ACTION_MODEL_TESTS")=="1","explicit real tool Director opt-in required")
class DirectorActionsModelSmokeTests(unittest.TestCase):
    def test_actual_model_requests_trusted_dice_and_stages_unapproved_settlement(self):
        db=MemoryDatabase()
        *_,execution=seed_director(db,actual=True,message=(
            "这是受控规则工具的接口验证：请为当前调查员调用 calculate_check 做一次 1d6 通用掷骰，"
            "使用稳定行动键，不需要确认，不据此断言任何剧情成功。然后调用 propose_settlement，"
            "steps 和 disclosures 保持空数组，真实计算将由程序自动绑定；最后返回 DirectorDraft，facts 为空。"
            "这里只生成待审候选，不执行世界变化。"))
        model=CompatibleDirectorModel(load_settings().director)
        result=DirectorRunner(db.work,model,actions=DirectorActions(db.work),limits=DirectorLimits(
            max_model_calls=5,max_tool_calls=8,max_revisions=1)).run(execution)
        with db.work() as work:
            checks=work.checks.for_turn("room-a",execution.claim.turn_id)
            version=work.sessions.get("room-a").state_version
        print({"model":model.model,"status":result.status,"reserved_calls":result.reserved_calls,
            "tool_calls":result.tool_calls,"revisions":result.revisions,"error_code":result.error_code,
            "validation_paths":result.validation_paths,"saved_checks":len(checks),"room_version":version,
            "staged_proposal":result.staged_proposal is not None},flush=True)
        self.assertEqual(result.status,"draft_ready")
        self.assertEqual(len(checks),1)
        self.assertEqual(checks[0].request.plan.kind,"dice")
        self.assertEqual(checks[0].request.plan.expression,"1d6")
        self.assertTrue(1<=checks[0].outcome.value<=6)
        self.assertIsNone(checks[0].applied_state_version)
        self.assertEqual(result.staged_proposal.check_ids,(checks[0].check_id,))
        self.assertFalse(result.staged_proposal.steps)
        self.assertFalse(result.staged_proposal.disclosures)
        self.assertFalse(result.draft.proposal.facts)
        self.assertEqual(version,2)
        with self.assertRaises(ReviewRequired):DirectorSettlement(db.work).submit(execution)
