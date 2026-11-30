"""Authenticated author workspace routes; never accepts arbitrary approval bundles."""

from fastapi import APIRouter, Depends, Path, Query

from src_test.domain.game.access import Principal
from src_test.domain.game.contracts import RecordID
from src_test.domain.scenario.authoring import (
    ConfirmDraftRequest, CreateDraftRequest, EditDraftRequest, ForkDraftRequest, PublishDraftRequest,
)


def mount_authoring_routes(app,principal,service_dependency):
    router=APIRouter(prefix='/scenario-drafts',tags=['scenario-authoring'])

    @router.post('',status_code=201)
    def create(body:CreateDraftRequest,actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.create(actor,body)

    @router.get('')
    def catalog(after_id:str=Query('',max_length=128),limit:int=Query(50,ge=1,le=100),
            actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.list(actor,after_id=after_id,limit=limit)

    @router.get('/{draft_id}')
    def detail(draft_id:RecordID,actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.get(actor,draft_id)

    @router.put('/{draft_id}')
    def edit(draft_id:RecordID,body:EditDraftRequest,actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.edit(actor,draft_id,body)

    @router.get('/{draft_id}/revisions')
    def revisions(draft_id:RecordID,after_revision:int=Query(-1,ge=-1),limit:int=Query(50,ge=1,le=100),
            actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.revisions(actor,draft_id,after_revision=after_revision,limit=limit)

    @router.get('/{draft_id}/revisions/{revision}')
    def revision(draft_id:RecordID,revision:int=Path(ge=0),actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.get(actor,draft_id,revision=revision)

    @router.get('/{draft_id}/confirmations')
    def confirmations(draft_id:RecordID,after_id:str=Query('',max_length=128),limit:int=Query(50,ge=1,le=100),
            actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.confirmations(actor,draft_id,after_id=after_id,limit=limit)

    @router.post('/{draft_id}/confirm')
    def confirm(draft_id:RecordID,body:ConfirmDraftRequest,actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.confirm(actor,draft_id,body)

    @router.post('/{draft_id}/publish')
    def publish(draft_id:RecordID,body:PublishDraftRequest,actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.publish(actor,draft_id,body)

    @router.post('/{draft_id}/fork',status_code=201)
    def fork(draft_id:RecordID,body:ForkDraftRequest,actor:Principal=Depends(principal),service=Depends(service_dependency)):
        return service.fork(actor,draft_id,body)

    app.include_router(router)
