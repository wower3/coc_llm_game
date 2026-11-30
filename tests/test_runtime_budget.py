import unittest

from src_test.domain.game.runtime_budget import RuntimeBudgetConflict, RuntimeBudgetExceeded, RuntimeLimits, RuntimeUsage
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.runtime_budget import RuntimeBudget, policy_id
from tests.narration_fixtures import memory_context


class RuntimeBudgetTests(unittest.TestCase):
    def setUp(self):
        self.db,_,_,_,self.execution,_=memory_context()
        self.turn=self.execution.claim.turn_id
        self.key="narration-work-"+digest(self.turn)

    def candidate(self,calls=1,tools=0,chars=100):
        from types import SimpleNamespace
        return SimpleNamespace(model_dump=lambda:{"session_id":"room-a","turn_id":self.turn,
            "reserved_calls":calls,"tool_calls":tools,"total_input_chars":chars})

    def test_continuation_grants_exact_full_runtime_caps_without_carrying_old_balance(self):
        from src_test.domain.game.runtime_budget import BudgetSegment, RuntimePolicy
        limits=RuntimeLimits(max_model_calls=3,max_tool_calls=4,max_total_input_chars=1000,max_elapsed_seconds=10)
        budget=RuntimeBudget(limits)
        with self.db.work() as work:
            now=work.jobs.now()
            segment=BudgetSegment(segment_id='continued',actor_id='owner',kind='narration',expected_revision=1,
                expected_job_revision=1,job_attempts=1,started_at=now,usage_start=RuntimeUsage(reserved_calls=2,tool_calls=2,total_input_chars=500),
                role_starts={},profile_hashes={})
            policy=RuntimePolicy(session_id='room-a',turn_id=self.turn,started_at=now-100,
                expires_at=now+10,limits=limits,segment=segment)
            work.states.put('room-a','director',policy_id(self.turn),policy.model_dump(mode='json'))
            self.assertTrue(budget.allow_in(work,'room-a',self.turn,candidate_key=self.key,candidate=self.candidate(5,6,1500)))
            for candidate in (self.candidate(6,6,1500),self.candidate(5,7,1500),self.candidate(5,6,1501)):
                self.assertFalse(budget.allow_in(work,'room-a',self.turn,candidate_key=self.key,candidate=candidate))
            work.commit()
        self.db.clock=lambda:now+10
        with self.db.work() as work:
            self.assertFalse(budget.allow_in(work,'room-a',self.turn,candidate_key=self.key,candidate=self.candidate(2,2,500)))

    def test_confirmation_wait_extends_only_the_current_continuation_deadline(self):
        from src_test.domain.game.runtime_budget import BudgetSegment, RuntimePolicy
        limits=RuntimeLimits(max_elapsed_seconds=10)
        with self.db.work() as work:
            now=work.jobs.now()
            segment=BudgetSegment(segment_id='continued',actor_id='owner',kind='narration',expected_revision=1,
                expected_job_revision=1,job_attempts=1,started_at=now,paused_seconds_start=20,
                usage_start=RuntimeUsage(),role_starts={},profile_hashes={})
            policy=RuntimePolicy(session_id='room-a',turn_id=self.turn,started_at=now-100,
                expires_at=now+10,limits=limits,paused_seconds=20,segment=segment)
            work.states.put('room-a','director',policy_id(self.turn),policy.model_dump(mode='json'))
            RuntimeBudget.pause_in(work,'room-a',self.turn);work.commit()
        self.db.clock=lambda:now+100
        with self.db.work() as work:
            RuntimeBudget.resume_in(work,'room-a',self.turn);work.commit()
            saved=RuntimePolicy.model_validate(work.states.get('room-a','director',policy_id(self.turn)).payload)
        self.assertEqual((saved.paused_seconds,saved.expires_at),(120,now+110))

    def test_existing_all_role_usage_is_summed_once_with_candidate_override(self):
        budget=RuntimeBudget(RuntimeLimits(max_model_calls=3))
        with self.db.work() as work:
            work.sessions.lock("room-a")
            for prefix in ("director-","semantic-review-"):
                work.states.put("room-a","director",prefix+digest(self.turn),self.candidate().model_dump())
            self.assertTrue(budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True))
            self.assertFalse(budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(2),create=True))
            work.commit()

    def test_tool_and_total_input_limits_are_independent(self):
        budget=RuntimeBudget(RuntimeLimits(max_tool_calls=1,max_total_input_chars=1000))
        with self.db.work() as work:
            work.sessions.lock("room-a")
            self.assertFalse(budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(tools=2),create=True))
            self.assertFalse(budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(chars=1001),create=True))

    def test_fixed_deadline_and_policy_survive_reconstruction(self):
        budget=RuntimeBudget(RuntimeLimits(max_elapsed_seconds=10))
        with self.db.work() as work:
            work.sessions.lock("room-a")
            budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True)
            work.commit()
        policy=self.db.data["states"][("room-a","director",policy_id(self.turn))].payload
        self.db.clock=lambda:policy["expires_at"]
        with self.db.work() as work:
            work.sessions.lock("room-a")
            self.assertFalse(budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True))
            with self.assertRaises(RuntimeBudgetExceeded):RuntimeBudget.require_saved_in(work,"room-a",self.turn)

    def test_changed_policy_cannot_reset_budget_or_deadline(self):
        with self.db.work() as work:
            work.sessions.lock("room-a")
            RuntimeBudget().allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True)
            work.commit()
        with self.db.work() as work:
            work.sessions.lock("room-a")
            with self.assertRaises(RuntimeBudgetConflict):RuntimeBudget(RuntimeLimits(max_model_calls=25)).allow_in(work,"room-a",self.turn,create=True)

    def test_unknown_owner_does_not_skip_pending_usage(self):
        with self.db.work() as work:
            work.sessions.lock("room-a")
            with self.assertRaises(RuntimeBudgetConflict):RuntimeBudget().allow_in(work,"room-a",self.turn,
                candidate_key="typo",candidate=self.candidate(),create=True)

    def test_other_turn_and_other_room_usage_do_not_share_budget(self):
        with self.db.work() as work:
            work.sessions.lock("room-a")
            work.states.put("room-b","director","director-"+digest(self.turn),{"reserved_calls":1000})
            work.states.put("room-a","director","director-"+digest("other-turn"),{"reserved_calls":1000})
            self.assertTrue(RuntimeBudget().allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True))

    def test_legacy_no_model_budget_does_not_create_policy_during_settlement_read(self):
        before=dict(self.db.data["states"])
        with self.db.work() as work:
            work.sessions.lock("room-a")
            RuntimeBudget.require_saved_in(work,"room-a",self.turn)
        self.assertEqual(self.db.data["states"],before)

    def test_expiry_during_decision_review_prevents_a_new_world_commit(self):
        from src_test.service.harness.director_runner import DirectorRunner
        from src_test.service.settlement_service import SettlementService
        from tests.director_fixtures import ScriptedDirectorModel, draft_data, seed_director
        from tests.fakes_runtime import MemoryDatabase
        from tests.settlement_fixtures import TestReviewer, occurrence, proposal
        import json
        db=MemoryDatabase();_,player,_,execution=seed_director(db)
        budget=RuntimeBudget(RuntimeLimits(max_elapsed_seconds=1))
        DirectorRunner(db.work,ScriptedDirectorModel([{"content":json.dumps(draft_data())}]),runtime_budget=budget).run(execution)
        policy=db.data["states"][("room-a","director",policy_id(execution.claim.turn_id))].payload
        def expire(*args):db.clock=lambda:policy["expires_at"]
        with db.work() as work:turn=work.turns.get("room-a",execution.claim.turn_id)
        with self.assertRaises(RuntimeBudgetExceeded):
            SettlementService(db.work,reviewer=TestReviewer(db,hook=expire)).settle(player,"room-a",turn.turn_id,
                execution_id=turn.execution_id,expected_revision=turn.revision,proposal=proposal(occurrence()))
        self.assertNotIn(("room-a","actual-a"),db.data["events"])
        self.assertEqual(db.data["sessions"]["room-a"].state_version,2)

    def test_explicit_human_wait_excludes_wait_time_without_resetting_usage(self):
        budget=RuntimeBudget(RuntimeLimits(max_elapsed_seconds=10,max_model_calls=1))
        with self.db.work() as work:
            work.sessions.lock("room-a")
            budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True)
            work.states.put("room-a","director",self.key,self.candidate().model_dump())
            RuntimeBudget.pause_in(work,"room-a",self.turn)
            work.commit()
        old=self.db.data["states"][("room-a","director",policy_id(self.turn))].payload
        self.db.clock=lambda:old["paused_at"]+86400
        with self.db.work() as work:
            work.sessions.lock("room-a")
            self.assertFalse(budget.allow_in(work,"room-a",self.turn))
            RuntimeBudget.resume_in(work,"room-a",self.turn)
            self.assertTrue(budget.allow_in(work,"room-a",self.turn))
            self.assertFalse(budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(2),create=True))
            work.commit()
        saved=self.db.data["states"][("room-a","director",policy_id(self.turn))].payload
        self.assertEqual(saved["paused_seconds"],86400)
        self.assertEqual(saved["expires_at"],old["expires_at"]+86400)

    def test_wait_does_not_resurrect_an_already_expired_runtime(self):
        budget=RuntimeBudget(RuntimeLimits(max_elapsed_seconds=1))
        with self.db.work() as work:
            work.sessions.lock("room-a")
            budget.allow_in(work,"room-a",self.turn,candidate_key=self.key,candidate=self.candidate(),create=True)
            work.commit()
        old=self.db.data["states"][("room-a","director",policy_id(self.turn))].payload
        self.db.clock=lambda:old["expires_at"]
        with self.db.work() as work:
            work.sessions.lock("room-a")
            RuntimeBudget.pause_in(work,"room-a",self.turn);work.commit()
        self.db.clock=lambda:old["expires_at"]+100
        with self.db.work() as work:
            work.sessions.lock("room-a")
            RuntimeBudget.resume_in(work,"room-a",self.turn)
            self.assertFalse(budget.allow_in(work,"room-a",self.turn))
