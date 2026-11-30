"""Synthetic authoring examples and explicit approval actions for protocol checks only."""

from src_test.domain.scenario.authoring import PreparationDraftRequest
from src_test.service.content_service import ContentService, PreparationExecutor
from tests.preparation_fixtures import FakePreparationModel, profile, request


def prepared_draft(work,owner,*,key='preparation-request'):
    service=ContentService(work,profile())
    task=service.create(owner,request(key))
    executor=PreparationExecutor(service,FakePreparationModel(service.profile))
    executor.run_once(task_id=task.task_id)
    executor.run_once(task_id=task.task_id)
    view=service.get(owner,task.task_id)
    return PreparationDraftRequest(source_kind='preparation',request_id='copy-'+key,
        preparation_task_id=task.task_id,preparation_draft_hash=view.draft_hash)


def mutation(view,key,**extra):
    return {'request_id':key,'expected_state_version':view.state_version,
        'expected_content_hash':view.content_hash,**extra}
