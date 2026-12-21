"""New room API, isolated from legacy player-id authentication and routes."""

from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, Header, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, SecretStr
from src_test.domain.game.continuation import ContinueTurn

from src_test.adapter.runtime_services import runtime_services, opening_service as default_opening_service, feed_service as default_feed_service
from src_test.adapter.runtime_services import dossier_service as default_dossier_service
from src_test.adapter.runtime_services import presentation_service as default_presentation_service
from src_test.adapter.runtime_services import entry_service as default_entry_service
from src_test.adapter.runtime_services import authoring_service as default_authoring_service
from src_test.adapter.api.scenario_authoring import mount_authoring_routes
from src_test.domain.game.access import AccessConflict, AccessDenied, Principal, Unauthenticated
from src_test.domain.game.contracts import Contract, PlayerCommand, RecordID
from src_test.domain.game.feed import FeedAcknowledgement, FeedConflict
from src_test.domain.game.room_state import StateNotFound
from src_test.domain.game.opening import InitializeOpeningRequest, OpeningConflict
from src_test.domain.game.storage import VersionConflict
from src_test.domain.game.turns import CaseClosed, ConfirmationExpired, ConfirmationReply, RoomBusy, TurnConflict
from src_test.domain.scenario.preparation import PreparationConflict, PreparationRequest
from src_test.domain.scenario.releases import CreateSessionRequest, ScenarioConflict


class LoginRequest(Contract):
    login: Annotated[str, Field(min_length=1, max_length=128)]
    password: Annotated[SecretStr, Field(min_length=1, max_length=256)]


class MemberRequest(Contract):
    user_id: RecordID


class AssignmentRequest(Contract):
    controller_user_id: RecordID | None


class PreparationRevision(Contract):
    expected_revision: Annotated[int, Field(strict=True, ge=0)]


def create_runtime_app(auth_service=None, session_service=None, room_state_service=None, turn_service=None,
                       content_service=None,scenario_service=None,opening_service=None,feed_service=None,
                       dossier_service=None, presentation_service=None, entry_service=None,authoring_service=None,combat_service=None) -> FastAPI:
    app = FastAPI(title="CoC 房间与准备服务", description="正式命令、确认、受众消息补读与客户端接收确认；导演由显式持久任务执行器运行。")
    bearer = HTTPBearer(auto_error=False)

    def auth():
        return auth_service if auth_service is not None else runtime_services()[0]

    def sessions():
        return session_service if session_service is not None else runtime_services()[1]

    def states():
        return room_state_service if room_state_service is not None else runtime_services()[2]

    def turns():
        return turn_service if turn_service is not None else runtime_services()[3]

    def content():
        return content_service if content_service is not None else runtime_services()[6]

    def scenarios():
        return scenario_service if scenario_service is not None else runtime_services()[7]

    def openings():
        return opening_service if opening_service is not None else default_opening_service()

    def feeds():
        return feed_service if feed_service is not None else default_feed_service()

    def dossiers():
        return dossier_service if dossier_service is not None else default_dossier_service()

    def presentations():
        return presentation_service if presentation_service is not None else default_presentation_service()

    def entries():
        return entry_service if entry_service is not None else default_entry_service()

    def authoring():
        return authoring_service if authoring_service is not None else default_authoring_service()

    def credential(value: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
        if value is None:
            raise Unauthenticated("authentication required")
        return value.credentials

    def principal(token: str = Depends(credential), service=Depends(auth)) -> Principal:
        return service.authenticate(token)

    mount_authoring_routes(app,principal,authoring)

    from demos.combat.src.contracts import Command as CombatCommand, DemoError
    from src_test.service.combat_service import CombatService

    def combat():
        nonlocal combat_service
        if combat_service is None:
            combat_service = CombatService(turns().work_factory)
        return combat_service

    @app.exception_handler(DemoError)
    def combat_error(request, error):
        code = "service_unavailable" if error.status >= 500 else "access_conflict" if error.status == 409 else "invalid_request"
        return JSONResponse({"error":code}, status_code=error.status)

    path = "/sessions/{session_id}/characters/{character_id}/combat"

    @app.get(path)
    def battle_view(session_id: RecordID, character_id: RecordID, actor: Principal = Depends(principal)):
        return combat().view(actor, session_id, character_id)

    @app.post(path+"/{combat_id}/prepare")
    def prepare_battle(session_id: RecordID, character_id: RecordID, combat_id: RecordID,
                       actor: Principal = Depends(principal)):
        return combat().prepare(actor, session_id, character_id, combat_id)

    @app.post(path+"/{combat_id}/commands")
    def battle_command(session_id: RecordID, character_id: RecordID, combat_id: RecordID, body: CombatCommand,
                       actor: Principal = Depends(principal)):
        return combat().submit(actor, session_id, character_id, combat_id, body)

    @app.get("/sessions/{session_id}/characters/{character_id}/presentation/{message_id}")
    def presentation(session_id: RecordID, character_id: RecordID, message_id: RecordID,
            actor: Principal = Depends(principal), service=Depends(presentations)):
        return service.get(actor, session_id, character_id, message_id)

    @app.exception_handler(Unauthenticated)
    def unauthenticated(request, error):
        return JSONResponse({"error": "authentication_required"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(AccessDenied)
    def denied(request, error):
        # Missing room and unauthorized room have the same external response.
        return JSONResponse({"error": "access_denied"}, status_code=403)

    @app.exception_handler(AccessConflict)
    @app.exception_handler(VersionConflict)
    @app.exception_handler(TurnConflict)
    @app.exception_handler(PreparationConflict)
    @app.exception_handler(ScenarioConflict)
    @app.exception_handler(OpeningConflict)
    def conflict(request, error):
        return JSONResponse({"error": "access_conflict"}, status_code=409)

    @app.exception_handler(RoomBusy)
    def room_busy(request, error):
        return JSONResponse({"error": "room_busy"}, status_code=409)

    @app.exception_handler(CaseClosed)
    def case_closed(request, error):
        return JSONResponse({"error": "case_closed"}, status_code=409)

    @app.exception_handler(ConfirmationExpired)
    def confirmation_expired(request, error):
        return JSONResponse({"error": "confirmation_expired"}, status_code=409)

    @app.exception_handler(StateNotFound)
    def state_missing(request, error):
        return JSONResponse({"error": "state_not_initialized"}, status_code=404)

    @app.exception_handler(RequestValidationError)
    def validation(request, error):
        # FastAPI's default errors include submitted input, including secrets.
        return JSONResponse({"error": "invalid_request"}, status_code=422)

    @app.exception_handler(Exception)
    @app.exception_handler(FeedConflict)
    def unavailable(request, error):
        return JSONResponse({"error": "service_unavailable"}, status_code=503)

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/auth/login")
    def login(body: LoginRequest, service=Depends(auth)):
        grant = service.login(body.login, body.password.get_secret_value())
        return {"access_token": grant.access_token, "token_type": "bearer",
                "user_id": grant.user_id, "expires_at": grant.expires_at}

    @app.get("/auth/me")
    def me(actor: Principal = Depends(principal)):
        return actor

    @app.post("/auth/logout", status_code=204)
    def logout(actor: Principal = Depends(principal), token: str = Depends(credential), service=Depends(auth)):
        service.logout(token)
        return Response(status_code=204)

    @app.get("/sessions/{session_id}")
    def room(session_id: RecordID, actor: Principal = Depends(principal), service=Depends(sessions)):
        return service.room(actor, session_id)

    @app.get("/sessions/{session_id}/entry-view")
    def entry_view(session_id: RecordID, actor: Principal = Depends(principal),service=Depends(entries)):
        return service.get(actor,session_id)

    @app.get("/sessions/{session_id}/members")
    def members(session_id: RecordID, actor: Principal = Depends(principal), service=Depends(sessions)):
        return service.members(actor, session_id)

    @app.post("/sessions/{session_id}/members")
    def add_member(session_id: RecordID, body: MemberRequest, actor: Principal = Depends(principal),
                   service=Depends(sessions)):
        return service.add_member(actor, session_id, body.user_id)

    @app.delete("/sessions/{session_id}/members/{user_id}", status_code=204)
    def remove_member(session_id: RecordID, user_id: RecordID, actor: Principal = Depends(principal),
                      service=Depends(sessions)):
        service.remove_member(actor, session_id, user_id)
        return Response(status_code=204)

    @app.post("/sessions/{session_id}/characters", status_code=201)
    def create_character(session_id: RecordID, body: MemberRequest, actor: Principal = Depends(principal),
                         service=Depends(sessions)):
        return service.create_character(actor, session_id, body.user_id)

    @app.put("/sessions/{session_id}/characters/{character_id}/controller")
    def assign(session_id: RecordID, character_id: RecordID, body: AssignmentRequest,
               actor: Principal = Depends(principal), service=Depends(sessions)):
        return service.assign_character(actor, session_id, character_id, body.controller_user_id)

    @app.get("/sessions/{session_id}/characters")
    def my_characters(session_id: RecordID, actor: Principal = Depends(principal), service=Depends(sessions)):
        return service.my_characters(actor, session_id)

    @app.get("/sessions/{session_id}/actions")
    def own_action_history(session_id: RecordID,
            offset: Annotated[int, Query(ge=0, le=10000)] = 0,
            limit: Annotated[int, Query(ge=1, le=20)] = 20,
            actor: Principal = Depends(principal), service=Depends(turns)):
        return service.action_history(actor, session_id, offset=offset, limit=limit)

    @app.get("/sessions/{session_id}/characters/{character_id}/state")
    def character_state(session_id: RecordID, character_id: RecordID,
                        actor: Principal = Depends(principal), service=Depends(states)):
        return service.character_view(actor, session_id, character_id)

    @app.get("/sessions/{session_id}/characters/{character_id}/dossier")
    def character_dossier(session_id: RecordID, character_id: RecordID,
            inventory_after: Annotated[str, Query(max_length=128)] = "",
            knowledge_after: Annotated[str, Query(max_length=128)] = "",
            expected_state_version: Annotated[int | None, Query(ge=0, le=9007199254740991)] = None,
            limit: Annotated[int, Query(ge=1, le=20)] = 6,
            actor: Principal = Depends(principal), service=Depends(dossiers)):
        if (inventory_after or knowledge_after) and expected_state_version is None:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        return service.get(actor, session_id, character_id, inventory_after=inventory_after,
            knowledge_after=knowledge_after, expected_state_version=expected_state_version, limit=limit)

    @app.post("/sessions/{session_id}/characters/{character_id}/commands", status_code=202)
    def submit_command(session_id: RecordID, character_id: RecordID, body: PlayerCommand,
                       actor: Principal = Depends(principal), service=Depends(turns)):
        return service.submit(actor, session_id, character_id, body)

    @app.get("/sessions/{session_id}/characters/{character_id}/turn")
    def current_turn(session_id: RecordID, character_id: RecordID,
                     actor: Principal = Depends(principal), service=Depends(turns)):
        return service.current(actor, session_id, character_id)

    @app.get("/sessions/{session_id}/characters/{character_id}/play-view")
    def play_view(session_id: RecordID, character_id: RecordID,
                  actor: Principal = Depends(principal), service=Depends(turns)):
        return service.play_view(actor, session_id, character_id)

    @app.get("/sessions/{session_id}/characters/{character_id}/commands/{command_id}")
    def command_status(session_id: RecordID, character_id: RecordID, command_id: RecordID,
                       actor: Principal = Depends(principal), service=Depends(turns)):
        return service.by_command(actor, session_id, character_id, command_id)

    @app.get("/sessions/{session_id}/turns/{turn_id}")
    def turn_status(session_id: RecordID, turn_id: RecordID,
                    actor: Principal = Depends(principal), service=Depends(turns)):
        return service.get(actor, session_id, turn_id)

    @app.post("/sessions/{session_id}/turns/{turn_id}/continue", status_code=202)
    def continue_turn(session_id: RecordID, turn_id: RecordID, body: ContinueTurn,
                      actor: Principal = Depends(principal), service=Depends(turns)):
        return service.continue_turn(actor, session_id, turn_id, body)

    @app.post("/sessions/{session_id}/turns/{turn_id}/confirmations")
    def reply_confirmation(session_id: RecordID, turn_id: RecordID, body: ConfirmationReply,
                           actor: Principal = Depends(principal), service=Depends(turns)):
        return service.respond(actor, session_id, turn_id, body)

    @app.get("/sessions/{session_id}/feed")
    def feed_page(session_id: RecordID,
                  after_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
                  limit: Annotated[int, Query(ge=1, le=20)] = 6,
                  actor: Principal = Depends(principal), service=Depends(feeds)):
        return service.page(actor, session_id, after_id=after_id, limit=limit)

    @app.get("/sessions/{session_id}/history")
    def history_page(session_id: RecordID,
                     after_id: Annotated[str | None, Query(min_length=1,max_length=128)] = None,
                     limit: Annotated[int, Query(ge=1,le=20)] = 20,
                     actor: Principal = Depends(principal),service=Depends(feeds)):
        return service.history(actor,session_id,after_id=after_id,limit=limit)

    @app.post("/sessions/{session_id}/feed/{message_id}/offer")
    def offer_message(session_id: RecordID,message_id: RecordID,
                      actor: Principal = Depends(principal),service=Depends(feeds)):
        return service.offer(actor,session_id,message_id)

    @app.post("/sessions/{session_id}/feed/{message_id}/ack")
    def acknowledge_message(session_id: RecordID, message_id: RecordID, body: FeedAcknowledgement, background: BackgroundTasks,
                            actor: Principal = Depends(principal), service=Depends(feeds)):
        result = service.acknowledge(actor, session_id, message_id, body)
        if combat_service is not None:
            background.add_task(combat_service.start_published, session_id)
        return result

    @app.get("/sessions/{session_id}/events")
    def feed_events(session_id: RecordID,
                    after_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
                    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", min_length=1, max_length=128)] = None,
                    limit: Annotated[int, Query(ge=1, le=20)] = 6,
                    actor: Principal = Depends(principal), token: str = Depends(credential),
                    service=Depends(feeds), authentication=Depends(auth)):
        import json
        if after_id is not None and last_event_id is not None and after_id != last_event_id:
            return JSONResponse({"error":"invalid_request"}, status_code=422)
        cursor = after_id or last_event_id
        page = service.page(actor, session_id, after_id=cursor, limit=limit)
        def events():
            emitted_cursor = cursor
            for item in page.items:
                try:
                    current_actor = authentication.authenticate(token)
                    service.revalidate(current_actor, session_id, item.message_id)
                except (AccessDenied, Unauthenticated):
                    yield 'event: feed.closed\ndata: {"error":"access_denied"}\n\n'
                    return
                except Exception:
                    yield 'event: feed.error\ndata: {"error":"service_unavailable"}\n\n'
                    return
                yield f"id: {item.message_id}\nevent: narration\ndata: {item.model_dump_json()}\n\n"
                emitted_cursor = item.message_id
            yield "event: feed.end\ndata: " + json.dumps({"cursor":emitted_cursor,"has_more":page.has_more}, separators=(",", ":")) + "\n\n"
        return StreamingResponse(events(), media_type="text/event-stream", headers={"X-Accel-Buffering":"no"})

    @app.get("/scenarios")
    def scenario_catalog(actor:Principal=Depends(principal),service=Depends(scenarios)):
        return service.list(actor)

    @app.get("/scenarios/{scenario_id}/versions/{version}")
    def scenario_version(scenario_id:RecordID,version:RecordID,actor:Principal=Depends(principal),service=Depends(scenarios)):
        return service.get(actor,scenario_id,version)

    @app.post("/sessions",status_code=201)
    def create_session(body:CreateSessionRequest,actor:Principal=Depends(principal),service=Depends(sessions)):
        return service.create_from_release(actor,body)

    @app.get("/sessions/{session_id}/scenario")
    def bound_scenario(session_id:RecordID,actor:Principal=Depends(principal),service=Depends(sessions)):
        return service.scenario(actor,session_id)

    @app.post("/preparations", status_code=202)
    def prepare(body: PreparationRequest, actor: Principal = Depends(principal), service=Depends(content)):
        return service.create(actor, body)

    @app.get('/preparations')
    def preparation_catalog(after_id:str=Query('',max_length=128),limit:int=Query(50,ge=1,le=100),
            actor:Principal=Depends(principal),service=Depends(content)):
        return service.list(actor,after_id=after_id,limit=limit)

    @app.get("/preparations/{task_id}")
    def preparation_status(task_id: RecordID, actor: Principal = Depends(principal), service=Depends(content)):
        return service.get(actor, task_id)

    @app.get("/preparations/{task_id}/draft")
    def preparation_draft(task_id: RecordID, actor: Principal = Depends(principal), service=Depends(content)):
        return service.draft(actor, task_id)

    @app.get("/preparations/{task_id}/sources")
    def preparation_sources(task_id: RecordID, actor: Principal = Depends(principal), service=Depends(content)):
        return service.sources(actor, task_id)

    @app.post("/preparations/{task_id}/cancel")
    def cancel_preparation(task_id: RecordID, body: PreparationRevision, actor: Principal = Depends(principal), service=Depends(content)):
        return service.cancel(actor, task_id, expected_revision=body.expected_revision)

    @app.post("/preparations/{task_id}/retry")
    def retry_preparation(task_id: RecordID, body: PreparationRevision, actor: Principal = Depends(principal), service=Depends(content)):
        return service.retry_failed(actor, task_id, expected_revision=body.expected_revision)

    @app.get("/sessions/{session_id}/opening")
    def opening_status(session_id: RecordID, actor: Principal = Depends(principal), service=Depends(openings)):
        return service.status(actor, session_id)

    @app.get("/sessions/{session_id}/opening/plans")
    def opening_plans(session_id: RecordID, actor: Principal = Depends(principal), service=Depends(openings)):
        return service.plans(actor, session_id)

    @app.get("/sessions/{session_id}/opening/plans/{plan_id}")
    def opening_review(session_id: RecordID, plan_id: RecordID,
                       actor: Principal = Depends(principal), service=Depends(openings)):
        return service.review(actor, session_id, plan_id)

    @app.post("/sessions/{session_id}/opening")
    def initialize_opening(session_id: RecordID, body: InitializeOpeningRequest,
                           actor: Principal = Depends(principal), service=Depends(openings)):
        return service.initialize(actor, session_id, body)

    return app
