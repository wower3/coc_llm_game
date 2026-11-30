"""AI-assisted draft preparation in a separate, owner-scoped workspace."""

from uuid import uuid4
from hashlib import sha256

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.scenario.models import ScenarioPackage, SourceDocument, SceneScenarioPackage
from src_test.domain.scenario.preparation import (
    AnalysisReviewRecord, ChunkAnalysis, InvalidPreparationOutput, PreparationConflict, PreparationRequest,
    PreparationResult, PreparationTask, PreparationView, PreparedDraft, ScenarioStructureWithHiddenChecks,
    analysis_excerpts, digest, split_sources, validation_paths, SceneChunkAnalysis, SceneStructure, assemble_scene_materials,
)


def updated(task, **values):
    return PreparationTask.model_validate({**task.model_dump(), **values, "revision": task.revision + 1})


def released(task, status, **values):
    return updated(task, status=status, lease_id=None, worker_id=None, lease_until=None, **values)


class ContentService:
    def __init__(self, work_factory, profile):
        self.work_factory, self.profile = work_factory, profile

    @staticmethod
    def _account(work, user_id):
        # Consistent account -> preparation lock order also serializes request keys.
        account = work.accounts.get(user_id, for_update=True)
        if account is None or not account.active:
            raise AccessDenied("access denied")

    @classmethod
    def _owned(cls, work, actor, task_id):
        cls._account(work, actor.user_id)
        task = work.preparations.get(task_id)
        if task is None or task.owner_user_id != actor.user_id:
            raise AccessDenied("access denied")
        return task

    @classmethod
    def _internal(cls, work, task_id):
        owner = work.preparations.owner(task_id)
        if owner is None:
            raise PreparationConflict("preparation is missing")
        # Even an inactive owner is locked, so the worker can record a safe failure.
        account = work.accounts.get(owner, for_update=True)
        task = work.preparations.get(task_id)
        return task, account

    @staticmethod
    def _view(task):
        return PreparationView(task_id=task.task_id, scenario_id=task.request.scenario_id,
            version=task.request.version, status=task.status, revision=task.revision,
            completed_chunks=task.next_chunk, total_chunks=task.chunk_count, model_calls=task.model_calls,
            max_calls=task.profile.max_calls, draft_hash=task.draft_hash, error_code=task.error_code,
            validation_paths=task.validation_paths)

    def create(self, actor, request: PreparationRequest):
        request = PreparationRequest.model_validate(request.model_dump())
        chunks = split_sources(request, self.profile)
        if len(chunks) + 1 > self.profile.max_calls:
            raise PreparationConflict("source needs more calls than the configured budget")
        request_hash = digest({"request": request.model_dump(), "profile": self.profile.model_dump()})
        with self.work_factory() as work:
            self._account(work, actor.user_id)
            existing = work.preparations.by_request(actor.user_id, request.request_id)
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise PreparationConflict("request id was used for different input or profile")
                return self._view(existing)
            task = PreparationTask(task_id="prep-" + uuid4().hex, owner_user_id=actor.user_id,
                request=request, request_hash=request_hash, profile=self.profile,
                chunk_count=len(chunks), available_at=work.preparations.now())
            work.preparations.add(task)
            work.commit()
            return self._view(task)

    def get(self, actor, task_id):
        with self.work_factory() as work:
            return self._view(self._owned(work, actor, task_id))

    def list(self,actor,*,after_id='',limit=50):
        from src_test.domain.scenario.preparation import PreparationCatalogView
        with self.work_factory() as work:
            self._account(work,actor.user_id)
            return tuple(PreparationCatalogView(**self._view(t).model_dump(),title=t.request.title)
                for t in work.preparations.list(actor.user_id,after_id=after_id,limit=limit))

    def draft(self, actor, task_id):
        with self.work_factory() as work:
            task = self._owned(work, actor, task_id)
            result = work.preparations.result(task_id, "draft")
            if task.status != "awaiting_review" or result is None or result.content_hash != task.draft_hash:
                raise PreparationConflict("draft is not ready for review")
            if digest(result.payload) != result.content_hash:
                raise PreparationConflict("saved draft integrity check failed")
            return PreparedDraft.model_validate(result.payload)

    def sources(self, actor, task_id):
        with self.work_factory() as work:
            return self._owned(work, actor, task_id).request.sources

    def cancel(self, actor, task_id, *, expected_revision):
        with self.work_factory() as work:
            task = self._owned(work, actor, task_id)
            if type(expected_revision) is not int or task.revision != expected_revision:
                raise PreparationConflict("preparation revision changed")
            if task.status == "cancelled":
                return self._view(task)
            if task.status == "awaiting_review":
                raise PreparationConflict("completed draft is immutable")
            result = released(task, "cancelled")
            work.preparations.save(result, expected_revision=task.revision)
            work.commit()
            return self._view(result)

    def retry_failed(self, actor, task_id, *, expected_revision):
        with self.work_factory() as work:
            task = self._owned(work, actor, task_id)
            if (type(expected_revision) is not int or task.revision != expected_revision
                    or task.status != "failed" or task.model_calls >= task.profile.max_calls):
                raise PreparationConflict("failed task cannot be retried with this revision or budget")
            result = released(task, "queued", attempts=0, available_at=work.preparations.now(), error_code=None)
            work.preparations.save(result, expected_revision=task.revision)
            work.commit()
            return self._view(result)

    def due(self, *, limit=20):
        with self.work_factory() as work:
            return work.preparations.due(limit=limit)

    def claim(self, task_id, *, worker_id, ttl_seconds=300, profile=None, legacy_profile=None, legacy_profiles=()):
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise ValueError("invalid preparation lease lifetime")
        with self.work_factory() as work:
            task, account = self._internal(work, task_id)
            now = work.preparations.now()
            if not (task.status == "queued" and task.available_at <= now
                    or task.status == "processing" and task.lease_until <= now):
                return None
            code = None
            if account is None or not account.active:
                code = "owner_inactive"
            elif profile is not None and not any(
                    candidate is not None and all(getattr(task.profile, key) == getattr(candidate, key)
                        for key in ("model", "configuration_hash", "prompt_hash"))
                    for candidate in (profile, legacy_profile, *legacy_profiles)):
                code = "profile_changed"
            elif task.model_calls >= task.profile.max_calls:
                code = "budget_exhausted"
            elif task.attempts >= task.profile.max_attempts:
                code = "attempts_exhausted"
            if code is not None:
                result = released(task, "failed", error_code=code)
                work.preparations.save(result, expected_revision=task.revision)
                work.commit()
                return None
            # Reserve budget BEFORE network work. Crashes do not refund unknown calls.
            result = updated(task, status="processing", attempts=task.attempts + 1,
                model_calls=task.model_calls + 1, lease_id="prep-run-" + uuid4().hex,
                worker_id=worker_id, lease_until=now + ttl_seconds, error_code=None)
            work.preparations.save(result, expected_revision=task.revision)
            work.commit()
            return result

    @staticmethod
    def _current(work, task, claim):
        if (task.status != "processing" or task.revision != claim.revision or task.lease_id != claim.lease_id
                or task.worker_id != claim.worker_id or task.request_hash != claim.request_hash or task.step_key != claim.step_key
                or task.lease_until <= work.preparations.now()):
            raise PreparationConflict("preparation lease expired or was replaced")

    @staticmethod
    def _analyses(work, task):
        chunks = split_sources(task.request, task.profile)
        records = []
        for chunk in chunks[:task.next_chunk]:
            result = work.preparations.result(task.task_id, f"chunk-{chunk.index:04d}")
            if result is None or digest(result.payload) != result.content_hash:
                raise PreparationConflict("saved analysis is missing or changed")
            analysis = ChunkAnalysis.model_validate(result.payload)
            records.append((chunk, analysis, analysis_excerpts(chunk, analysis)))
        return records

    def context(self, claim):
        with self.work_factory() as work:
            task, account = self._internal(work, claim.task_id)
            if account is None or not account.active:
                raise AccessDenied("access denied")
            self._current(work, task, claim)
            if task.next_chunk < task.chunk_count:
                return split_sources(task.request, task.profile)[task.next_chunk]
            records = self._analyses(work, task)
            result = {"sources": [SourceDocument.model_validate(s.model_dump(exclude={"text"})).model_dump()
                                  for s in task.request.sources],
                "analyses": [{"chunk_index": c.index, "document_id": c.document_id, "summary": a.summary,
                    "findings": [{"excerpt_id": e.id, **f.model_dump(exclude={"quote"})}
                                 for f, e in zip(a.findings, excerpts)],
                    "open_questions": a.open_questions} for c, a, excerpts in records],
                "excerpts": [e.model_dump() for _, _, excerpts in records for e in excerpts]}
            if claim.profile.scene_mode:
                result["source_lines"] = [{"document_id":s.id,"lines":[{"number":n,"text":line}
                    for n,line in enumerate(s.text.splitlines(keepends=True),1)]} for s in claim.request.sources]
            if len(str(result)) > 200000:
                raise InvalidPreparationOutput("invalid_output", ("assembly_context_limit",))
            return result

    def record(self, claim, output):
        try:
            model = ((SceneChunkAnalysis if claim.profile.scene_mode else ChunkAnalysis) if claim.next_chunk < claim.chunk_count
                     else SceneStructure if claim.profile.scene_mode else ScenarioStructureWithHiddenChecks)
            value = model.model_validate(output.model_dump() if hasattr(output, "model_dump") else output)
        except ValidationError as error:
            raise InvalidPreparationOutput(paths=validation_paths(error)) from None
        with self.work_factory() as work:
            task, account = self._internal(work, claim.task_id)
            if account is None or not account.active:
                raise AccessDenied("access denied")
            if task.request_hash != claim.request_hash:
                raise PreparationConflict("preparation input changed")
            if isinstance(value, ChunkAnalysis):
                chunk = split_sources(task.request, task.profile)[claim.next_chunk]
                analysis_excerpts(chunk, value)
                payload = value.model_dump(mode="json")
            else:
                # Server-owned metadata and exact saved quotations cannot be replaced by the model.
                records = self._analyses(work, claim)
                excerpts = tuple(e for _, _, es in records for e in es)
                try:
                    body = value.model_dump(exclude={"review_issues"})
                    if claim.profile.scene_mode:
                        excerpts, material_values = assemble_scene_materials(value, task.request.sources, excerpts)
                        body.update(materials=material_values, schema_version="2.0")
                    package = (SceneScenarioPackage if claim.profile.scene_mode else ScenarioPackage).model_validate({"scenario_id": task.request.scenario_id,
                        "version": task.request.version, "title": task.request.title,
                        "package_kind": "scenario" if any(s.kind == "original" for s in task.request.sources) else "synthetic_fixture",
                        "sources": [s.model_dump(exclude={"text"}) for s in task.request.sources],
                        "excerpts": [e.model_dump() for e in excerpts], **body})
                    known = {e.id for e in excerpts}
                    if any(not set(issue.source_refs) <= known for issue in value.review_issues):
                        raise InvalidPreparationOutput(paths=("review_issues.source_refs",))
                    draft = PreparedDraft(package=package, review_issues=value.review_issues,
                        analysis_notes=tuple(AnalysisReviewRecord(chunk_index=c.index, document_id=c.document_id,
                            analysis=a, excerpt_ids=tuple(e.id for e in es)) for c, a, es in records),
                        source_hashes={s.id: sha256(s.text.encode()).hexdigest() for s in task.request.sources})
                    payload = draft.model_dump(mode="json")
                except ValidationError as error:
                    raise InvalidPreparationOutput(paths=validation_paths(error)) from None
            content_hash = digest(payload)
            existing = work.preparations.result(task.task_id, claim.step_key)
            if existing is not None:
                if existing.lease_id != claim.lease_id or existing.content_hash != content_hash:
                    raise PreparationConflict("step was committed by another execution or with different output")
                return self._view(task)
            self._current(work, task, claim)
            work.preparations.add_result(PreparationResult(task_id=task.task_id, step_key=claim.step_key,
                lease_id=claim.lease_id, content_hash=content_hash, payload=payload))
            if isinstance(value, ChunkAnalysis):
                result = released(task, "queued", next_chunk=task.next_chunk + 1, attempts=0,
                    available_at=work.preparations.now(), error_code=None, validation_paths=())
            else:
                result = released(task, "awaiting_review", draft_hash=content_hash, error_code=None, validation_paths=())
            # Check the same execution after validation and writes, before commit.
            self._current(work, task, claim)
            work.preparations.save(result, expected_revision=task.revision)
            work.commit()
            return self._view(result)

    def fail(self, claim, *, error_code="model_failure", paths=(), delay_seconds=1):
        if type(delay_seconds) is not int or not 1 <= delay_seconds <= 3600:
            raise ValueError("invalid preparation retry delay")
        with self.work_factory() as work:
            task, _ = self._internal(work, claim.task_id)
            self._current(work, task, claim)
            exhausted = (error_code == "model_unavailable" or task.model_calls >= task.profile.max_calls
                         or task.attempts >= task.profile.max_attempts)
            code = "budget_exhausted" if task.model_calls >= task.profile.max_calls else (
                "attempts_exhausted" if task.attempts >= task.profile.max_attempts else error_code)
            result = released(task, "failed" if exhausted else "queued", available_at=work.preparations.now() + delay_seconds,
                error_code=code, validation_paths=tuple(paths)[:20])
            work.preparations.save(result, expected_revision=task.revision)
            work.commit()
            return self._view(result)


class PreparationExecutor:
    """Each tick performs at most ONE model call outside a transaction."""
    def __init__(self, service, model, *, worker_id="preparation-worker", ttl_seconds=300):
        self.service, self.model, self.worker_id = service, model, worker_id
        self.ttl_seconds, self.closed = ttl_seconds, False

    def close(self):
        self.closed = True

    def run_once(self, *, task_id=None):
        if self.closed:
            return False
        for key in (task_id,) if task_id else self.service.due():
            claim = self.service.claim(key, worker_id=self.worker_id, ttl_seconds=self.ttl_seconds,
                profile=self.model.profile, legacy_profile=getattr(self.model, "legacy_profile", None),
                legacy_profiles=getattr(self.model,"legacy_profiles",()))
            if claim is None:
                continue
            try:
                context = self.service.context(claim)
                output = self.model.extract(claim, context) if claim.next_chunk < claim.chunk_count else self.model.assemble(claim, context)
                self.service.record(claim, output)
            except (PreparationConflict, AccessDenied):
                pass  # Cancelled, replaced or expired. It must not change newer work.
            except Exception as error:
                code = error.code if isinstance(error, InvalidPreparationOutput) else "model_failure"
                paths = error.paths if isinstance(error, InvalidPreparationOutput) else ()
                try:
                    self.service.fail(claim, error_code=code, paths=paths)
                except (PreparationConflict, AccessDenied):
                    pass
            return True
        return False
