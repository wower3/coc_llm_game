"""Bounded runtime handlers. Publication remains an explicit D-001 boundary."""

from src_test.service.job_service import DurableExecutor, JobService


class RuntimeHarness:
    def __init__(self, work_factory, reviewed_director, narrator):
        self.work_factory = work_factory
        self.jobs = JobService(work_factory)
        self.reviewed_director = reviewed_director
        self.narrator = narrator
        self.scene_factory = None
        self._scene_director = None

    def director(self, execution, context):
        reviewed = self.reviewed_director
        if self.scene_factory is not None:
            from src_test.service.scenario_service import ScenarioService
            from src_test.domain.scenario.models import SceneScenarioPackage
            with self.work_factory() as work:
                session=work.sessions.get(execution.claim.session_id)
                scene_mode=isinstance(ScenarioService.bound_release(work,session).bundle.definition,SceneScenarioPackage)
            if scene_mode:
                if self._scene_director is None:
                    self._scene_director=self.scene_factory()
                reviewed=self._scene_director
        from src_test.service.continuation_service import continuing_in
        with self.work_factory() as work:
            continuing = continuing_in(work,execution.claim.session_id,execution.claim.turn_id)
        result = reviewed.run(execution, retry_failed=True) if continuing else reviewed.run(execution)
        if result.status not in ("completed", "waiting_input"):
            self.jobs.stop(execution.claim)

    def narration(self, execution, context):
        result = self.narrator.run(execution)
        if result.status != "completed":
            # Some narrator failures already mark the job failed themselves.
            saved = self.jobs.get(execution.claim.session_id, execution.claim.job_id)
            if saved.status == "running":
                self.jobs.stop(execution.claim)

    def executor(self, *, worker_id, ttl_seconds=300):
        return DurableExecutor(self.jobs, worker_id=worker_id, ttl_seconds=ttl_seconds,
            handlers={"director":self.director, "narration":self.narration})
