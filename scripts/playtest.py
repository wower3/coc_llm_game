"""Start a loopback CoC playtest or turn a downloaded JSON into a standalone replay."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import sys
from threading import Event, Thread
from time import time
from typing import Annotated, Literal
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from scripts.playtest_records import (
    TURN_SCHEMA, RecordingModel, TurnRecords, flow_data, recovery_generation, render_turn_html, replay_viewer, track_handler, turn_details,
)
from scripts.playtest_pdf import TRIAL_NAMESPACE, import_pdf_trial, load_pdf_trial, load_room_trial, pdf_work
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.adapter.runtime_services import assemble_harness, review_transport
from src_test.service.harness import versions
from src_test.config.settings import DatabaseSettings, load_settings
from src_test.domain.game.access import Principal, Unauthenticated
from src_test.domain.game.contracts import Contract, PlayerCommand, RecordID, Version
from src_test.domain.game.opening import InitializeOpeningRequest, OpeningSpec
from src_test.domain.game.storage import VersionConflict
from src_test.domain.game.turns import RoomBusy, TurnConflict
from src_test.domain.scenario.releases import CreateSessionRequest
from src_test.domain.scenario.releases import ScenarioConflict
from src_test.infrastructure.database.connection_pool import ConnectionPool
from src_test.infrastructure.database.migrations import MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.read_snapshot import MySQLReadUnitOfWork
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.llm.preparation_model import PreparationModel
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.authoring_service import AuthoringService
from src_test.service.auth_service import AuthService
from src_test.service.content_service import ContentService
from src_test.service.dossier_service import DossierService
from src_test.service.entry_service import EntryService
from src_test.service.feed_service import FeedService
from src_test.service.game_service import GameService
from src_test.service.opening_service import OpeningService
from src_test.service.presentation_service import PresentationService
from src_test.service.room_state_service import RoomStateService
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService


LOG = logging.getLogger("uvicorn.error")
FRONT = ROOT / "src_test/front"
PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                   "X-Content-Type-Options": "nosniff"}
OPENING_COMMAND = "playtest-opening-turn"
OPENING_ACTION = (
    "我已准备好开始调查。首包的开场材料 [m01] 与已确认的地点和在场人物已足够。"
    "请直接提交一小段守密人开场白，交代来此受托的缘由，再问我想先做什么。"
    "请略过未写明的时长、天气、陈设、人物动作和一切尚未发现的线索，省去为开场另查资料。"
    "此刻我尚未采取调查行动，请保留当前地点、阶段和检定状态。"
)
ROOM_OPENING_ACTION = OPENING_ACTION.replace(" [m01] ", "")
SCENE_OPENING_ACTION = ROOM_OPENING_ACTION.replace("地点、阶段和检定状态", "地点和检定状态")


def opening_action(args):
    if args.harness_version >= versions.SCENE_PACKAGE_FROM:
        return SCENE_OPENING_ACTION
    return ROOM_OPENING_ACTION if args.room_materials else OPENING_ACTION


class Feedback(Contract):
    rating: Literal["pass", "issue", "blocked"]
    category: Literal["experience", "progress", "spoiler", "check", "state", "latency", "other"]
    note: Annotated[str, Field(max_length=4000)] = ""


class StopTurn(Contract):
    revision: Version


def provision(directory, work, auth, rooms, opening, bundle):
    path = directory / "account.json"
    if not path.exists():
        with path.open("x", encoding="utf-8") as stream:
            json.dump({"login": "tester-" + uuid4().hex[:8], "password": secrets.token_urlsafe(18)}, stream, indent=2)
    credentials = json.loads(path.read_text(encoding="utf-8"))
    login, password = credentials["login"], credentials["password"]
    with work() as db:
        exists = db.accounts.by_login(login) is not None
    if exists:
        grant = auth.login(login, password)
        owner = Principal(user_id=grant.user_id)
        auth.logout(grant.access_token)
    else:
        owner = auth.provision(login, password)

    release = import_pdf_trial(work, owner, bundle)
    session = rooms.create_from_release(owner, CreateSessionRequest(
        request_id="playtest-kimball", scenario_id=release.scenario_id, scenario_version=release.version))
    room_id = session.session_id
    controls = rooms.my_characters(owner, room_id)
    character = controls[0] if controls else rooms.create_character(owner, room_id, owner.user_id)
    if not opening.status(owner, room_id).initialized:
        entities = bundle.definition.entities
        spec = OpeningSpec(
            title=bundle.definition.title, scenario_id=release.scenario_id, scenario_version=release.version,
            schema_version="opening-spec-scene-1" if bundle.kind=="scene_playtest" else "opening-spec-1",
            bundle_hash=bundle.bundle_hash, phase_id=None if bundle.kind=="scene_playtest" else "free", source_refs=bundle.scenes["location_house"].first_refs[:1],
            rationale="调查员已到金博尔宅落脚，开场实际交代托马斯的委托。",
            world={"location_ids": [item.id for item in entities if item.kind == "location"]},
            characters=({"character_id": character.character_id, "controller_user_id": owner.user_id,
                       "location_id": "location_house",
                       "source_id": "playtest-investigator", "sheet": {
                           "name": "林远", "attributes": {"strength": 55, "dexterity": 60, "constitution": 60,
                               "intelligence": 65, "power": 55, "education": 65, "size": 55, "appearance": 55},
                           "skills": {"spot_hidden": 60, "listen": 55, "library_use": 60, "psychology": 50,
                               "charm": 50, "persuade": 55, "credit_rating": 30, "stealth": 40,
                               "brawl": 45, "dodge": 40, "mythos": 0},
                           "vitals": {"hit_points": 11, "magic_points": 11, "sanity": 55, "luck": 55}}},),
            npcs=tuple({"instance_id": item.id, "source_refs": item.source_refs,
                        "value": {"definition_id": item.id, "name": item.name,
                                  "location_id": "location_house" if item.id == "npc_thomas" else None}}
                       for item in entities if item.kind in ("character", "creature")),
        )
        plan = opening.prepare(owner, room_id, spec)
        opening.initialize(owner, room_id, InitializeOpeningRequest(request_id="playtest-opening",
            plan_id=plan.plan_id, confirmed_plan_hash=plan.content_hash, expected_state_version=0))
    return owner, room_id, release, credentials


def build_app(args, directory, settings, pool, namespace, bundle):
    work = partial(pdf_work, MySQLUnitOfWork, pool, namespace)
    read = partial(pdf_work, MySQLReadUnitOfWork, pool, namespace)
    auth, rooms = AuthService(work, ScryptPasswords()), SessionService(work, read_work_factory=read)
    scenarios, opening = ScenarioService(work), OpeningService(work)
    game = GameService(work, read_work_factory=read, command_labels={OPENING_COMMAND: "开始调查"})
    owner, room_id, release, credentials = provision(directory, work, auth, rooms, opening, bundle)
    if args.harness_version >= versions.SCENE_CONNECTIONS_FROM and bundle.kind != "scene_playtest":
        from scripts.playtest_scene_connections import load_connections, install_connections
        topology = load_connections(ROOT, bundle)
        with work() as db:
            install_connections(db, owner, room_id, bundle, topology)
            db.commit()
    model_settings = {"director": settings.director, "semantic_review": review_transport(settings),
                      "narrator": settings.narration or settings.director, "output_review": settings.review or settings.director}
    if args.harness_version >= versions.SCENE_PACKAGE_FROM:
        model_settings["scene_conditions"] = settings.director
    records = TurnRecords(directory / "turns.sqlite3", (credentials["password"], settings.database.password,
        *(model.api_key for model in model_settings.values())))
    models = {name: RecordingModel(model, name, records) for name, model in model_settings.items()}
    harness = assemble_harness(work, settings, director_model=models["director"], review_model=models["semantic_review"],
        narration_model=models["narrator"], output_model=models["output_review"],
        condition_model=models.get("scene_conditions"),
        director_semantic_version=args.harness_version, budget_multiplier=args.budget_multiplier,
        relaxed_execution_budget=args.relaxed_budget, review_tools=args.review_tools,
        single_review_feedback=not args.structured_review, mount_runtime_knowledge=args.director_runtime_knowledge,
        mount_memory=args.director_memory, mount_knowledge_sharing=args.director_knowledge_sharing,
        direct_investigator_value=args.public_room_directory)
    executor = harness.executor(worker_id="playtest-" + uuid4().hex)
    executor.handlers = {kind: track_handler(handler, read, records) for kind, handler in executor.handlers.items()}
    instance = {"name": args.instance, "thinking_mode": args.thinking_mode, "model": models["director"].model,
                "director_semantic_version": args.harness_version, "budget_multiplier": args.budget_multiplier,
                "director_runtime_knowledge_mounted": args.director_runtime_knowledge,
                "director_memory_mounted": args.director_memory,
                "director_knowledge_sharing_mounted": harness.reviewed_director.director.mount_knowledge_sharing,
                "director_investigator_value_tool": harness.reviewed_director.director.direct_investigator_value,
                "review_semantic_version": harness.reviewed_director.reviewer.semantic_version,
                "review_tools_mounted": bool(harness.reviewed_director.reviewer.tools),
                "relaxed_budget": args.relaxed_budget,
                "execution_budget": {
                    "director_calls": harness.reviewed_director.director.limits.max_model_calls,
                    "review_calls": harness.reviewed_director.reviewer.limits.max_model_calls,
                    "turn_calls": harness.reviewed_director.director.runtime_budget.limits.max_model_calls,
                    "max_output_tokens": settings.director.max_output_tokens,
                    "role_max_output_tokens": {role:model.max_output_tokens for role,model in models.items()},
                    "role_timeout_seconds": {role:model.timeout_seconds for role,model in models.items()},
                },
                "scenario_version": release.version, "scenario_scope": release.scope,
                "pdf_sha256": bundle.pdf_sha256, "decomposition_sha256": bundle.decomposition_sha256,
                "session_id": room_id}
    page = (FRONT / "index.html").read_text(encoding="utf-8")
    page = page.replace("<body>", f'<body data-playtest-room="{room_id}">', 1)
    page = page.replace('<form id="login-form">', '<form id="login-form" hidden>', 1)
    page = page.replace('src="./runtime/', 'src="./test-runtime/', 1)
    page = page.replace("</head>", '<link rel="stylesheet" href="./runtime/playtest.css"></head>', 1)

    from src_test.service.combat_service import CombatService
    combat = CombatService(work, settings=settings.director)
    stop, healthy = Event(), Event()

    def poll():
        while not stop.is_set():
            try:
                processed = executor.run_once()
                healthy.set()
                if not processed:
                    stop.wait(1)
            except Exception as error:
                if healthy.is_set():
                    LOG.warning("Playtest worker interrupted (%s); retrying", type(error).__name__)
                healthy.clear()
                stop.wait(3)

    @asynccontextmanager
    async def lifespan(app):
        worker = Thread(target=poll, name="playtest-worker", daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(worker.join)
            executor.close()
            pool.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    bearer = HTTPBearer(auto_error=False)

    @app.middleware("http")
    async def fresh_play_assets(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/play/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def require_test_owner(value: HTTPAuthorizationCredentials | None = Depends(bearer)):
        try:
            if value is None:
                raise Unauthenticated("bearer required")
            actor = auth.authenticate(value.credentials)
        except Unauthenticated:
            raise HTTPException(401, "登录后查看实测记录", headers=PRIVATE_HEADERS) from None
        if actor.user_id != owner.user_id:
            raise HTTPException(403, "该账号无法查看实测记录", headers=PRIVATE_HEADERS)
        return actor

    def owned_turn(db, actor, turn_id):
        SessionService.require_member(db, actor, room_id, owner_only=True)
        turn = db.turns.get(room_id, turn_id)
        if turn is None or turn.user_id != actor.user_id:
            raise HTTPException(404, "本房间没有这条回合", headers=PRIVATE_HEADERS)
        return turn

    @app.get("/healthz")
    def health():
        ready = healthy.is_set()
        return JSONResponse({"mode": "playtest", "worker_ready": ready}, status_code=200 if ready else 503)

    @app.get("/")
    def index():
        return RedirectResponse("/play/index.html")

    @app.get("/play/index.html")
    def play():
        return HTMLResponse(page, headers=PRIVATE_HEADERS)

    @app.get("/playtest/entry")
    def entry(actor: Principal = Depends(require_test_owner)):
        with read() as db:
            SessionService.require_member(db, actor, room_id, owner_only=True)
            started = db.turns.has_history(room_id)
        generation = recovery_generation(directory / "recovery.json", room_id)
        metadata = {"recovery_generation": generation} if generation else {}
        return JSONResponse({"title": release.title, "started": started, **metadata}, headers=PRIVATE_HEADERS)

    @app.post("/playtest/start", status_code=202)
    def start_investigation(actor: Principal = Depends(require_test_owner)):
        with read() as db:
            SessionService.require_member(db, actor, room_id, owner_only=True)
            controls = db.controls.for_user(room_id, actor.user_id)
            if len(controls) != 1:
                raise HTTPException(409, "当前房间需要一名受控调查员", headers=PRIVATE_HEADERS)
            character = controls[0].character_id
            existing = db.turns.by_command(room_id, OPENING_COMMAND)
            message = opening_action(args)
            command = existing.command if existing else PlayerCommand(command_id=OPENING_COMMAND,
                expected_state_version=db.sessions.get(room_id).state_version, message=message)
        try:
            view = game.turns.submit(actor, room_id, character, command, first_only=True)
        except (RoomBusy, TurnConflict, VersionConflict):
            raise HTTPException(409, "调查已开始，请重新读取档案", headers=PRIVATE_HEADERS) from None
        return JSONResponse(view.model_dump(mode="json"), status_code=202, headers=PRIVATE_HEADERS)

    @app.get("/playtest/turns")
    def list_turns(actor: Principal = Depends(require_test_owner),
                   offset: Annotated[int, Query(ge=0, le=10000)] = 0):
        limit = 20
        with read() as db:
            SessionService.require_member(db, actor, room_id, owner_only=True)
            turns = db.turns.recent_for_user(room_id, actor.user_id, limit=limit + 1, offset=offset)
        return JSONResponse({"instance": instance, "more": len(turns) > limit, "turns": records.sanitized([
            {"turn_id": turn.turn_id, "message": turn.command.message, "status": turn.status}
            for turn in turns[:limit]])}, headers=PRIVATE_HEADERS)

    def report(actor, turn_id):
        with read() as db:
            details = turn_details(db, game, owned_turn(db, actor, turn_id))
        calls, checkpoints, feedback = records.read(room_id, turn_id, actor.user_id)
        return {"schema": TURN_SCHEMA, "instance": instance, **records.sanitized(details),
                "model_calls": calls, "checkpoints": checkpoints, "feedback": feedback}

    @app.get("/playtest/turns/{turn_id}.json")
    def turn_json(turn_id: RecordID, actor: Principal = Depends(require_test_owner)):
        return JSONResponse(report(actor, turn_id), headers=PRIVATE_HEADERS)

    @app.get("/playtest/turns/{turn_id}.html")
    def turn_html(turn_id: RecordID, actor: Principal = Depends(require_test_owner)):
        return HTMLResponse(render_turn_html(report(actor, turn_id)), headers=PRIVATE_HEADERS)

    @app.get("/playtest/turns/{turn_id}/flow")
    def turn_flow(turn_id: RecordID, actor: Principal = Depends(require_test_owner)):
        return JSONResponse(flow_data(report(actor, turn_id)), headers=PRIVATE_HEADERS)

    @app.get("/playtest/viewer")
    def view_flow():
        return HTMLResponse(replay_viewer(), headers={**PRIVATE_HEADERS, "Content-Security-Policy":
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "frame-ancestors 'self'; sandbox allow-scripts allow-downloads"})

    @app.put("/playtest/turns/{turn_id}/feedback")
    def rate(turn_id: RecordID, value: Feedback, actor: Principal = Depends(require_test_owner)):
        with read() as db:
            owned_turn(db, actor, turn_id)
        return JSONResponse(records.rate(room_id, turn_id, actor.user_id, value.model_dump(mode="json")),
                            headers=PRIVATE_HEADERS)

    @app.post("/playtest/turns/{turn_id}/stop")
    def stop_turn(turn_id: RecordID, value: StopTurn, actor: Principal = Depends(require_test_owner)):
        with read() as db:
            turn = owned_turn(db, actor, turn_id)
            view = game._view(db, turn)
        expired = view.pending is not None and not view.pending.required and view.pending.expires_at <= time()
        if (turn.revision != value.revision or turn.status in ("completed", "cancelled")
                or not (view.processing.director == "failed" or expired)):
            raise HTTPException(409, "回合状态已变化，请刷新后查看", headers=PRIVATE_HEADERS)
        try:
            game.turns.abandon(room_id, turn_id, expected_revision=value.revision)
        except TurnConflict:
            raise HTTPException(409, "回合状态已变化，请刷新后查看", headers=PRIVATE_HEADERS) from None
        return JSONResponse({"status": "cancelled"}, headers=PRIVATE_HEADERS)

    preparation = PreparationModel(settings.preparation or settings.director, max_calls=settings.preparation_max_calls, scene_mode=True)
    runtime = create_runtime_app(auth, rooms, RoomStateService(work), game,
        ContentService(work, preparation.profile), scenarios, opening, FeedService(work, read_work_factory=read),
        DossierService(read), PresentationService(read), EntryService(read), AuthoringService(work), combat_service=combat)

    @runtime.post("/auth/playtest")
    def login_playtest(request: Request):
        origin = f"http://{request.headers.get('host', '')}"
        if (request.client is None or request.client.host != "127.0.0.1"
                or request.headers.get("origin") != origin):
            raise HTTPException(403, "该入口仅供本机测试页使用")
        grant = auth.login(credentials["login"], credentials["password"])
        return {"access_token": grant.access_token, "token_type": "bearer",
                "user_id": grant.user_id, "expires_at": grant.expires_at}

    app.mount("/runtime", runtime)
    app.mount("/play/test-runtime", StaticFiles(directory=FRONT / "runtime"))
    app.mount("/play", StaticFiles(directory=FRONT))
    return app


def configure_playtest_models(settings, *, thinking_mode, relaxed_budget):
    """Apply the same model settings to the launcher and its offline inspection."""
    settings = replace(settings, director=replace(settings.director, thinking_mode=thinking_mode),
        review=replace(settings.review or settings.director, thinking_mode=thinking_mode),
        narration=replace(settings.narration or settings.director, thinking_mode=thinking_mode))
    if relaxed_budget:
        settings = replace(settings,
            director=replace(settings.director, max_output_tokens=max(16384, settings.director.max_output_tokens)),
            review=replace(settings.review, max_output_tokens=max(16384, settings.review.max_output_tokens)),
            narration=replace(settings.narration, max_output_tokens=max(16384, settings.narration.max_output_tokens)))
    return settings


def resume_room_bundle(work_factory, directory, room_id):
    """Reuse only an existing owned binding; a restart never republishes new drafts."""
    path = Path(directory) / 'account.json'
    if not path.is_file():
        raise ScenarioConflict('resuming requires the original instance account')
    credentials = json.loads(path.read_text(encoding='utf-8'))
    with work_factory() as work:
        account = work.accounts.by_login(credentials['login'])
        if account is None or not account.active:
            raise ScenarioConflict('original instance account unavailable')
        owner = Principal(user_id=account.user_id)
        SessionService.require_member(work, owner, room_id, owner_only=True)
        binding = work.session_bindings.by_request(owner.user_id, 'playtest-kimball')
        if binding is None or binding.session_id != room_id:
            raise ScenarioConflict('room does not match this instance creation request')
        session = work.sessions.get(room_id)
        return ScenarioService.bound_release(work, session).bundle


def serve(args, listener):
    key = "def" if args.thinking_mode == "provider_default" else "off"
    # Storage lines, not versions: 17-30 share the v17 rooms, 31+ share v31.
    storage_version = versions.storage_version_for(args.harness_version)
    edition = "rd" if args.public_room_directory else "r" if args.room_materials else ""
    namespace = RuntimeNamespace(f"{TRIAL_NAMESPACE}{args.instance}_{edition}{storage_version}{key}{args.budget_multiplier}_")
    loader = (partial(load_room_trial, public_room_directory=args.public_room_directory)
              if args.room_materials else load_pdf_trial)
    if args.harness_version >= versions.SCENE_PACKAGE_FROM:
        from scripts.playtest_scene_mode import load_scene_trial
        loader=load_scene_trial
    bundle = None if args.savepoint_clone or args.resume_room else loader(ROOT, args.pdf_source_dir)
    settings = load_settings()
    database = DatabaseSettings("127.0.0.1", args.mysql_port,
        os.environ.get("COC_PLAYTEST_DB_USER", ""), os.environ.get("COC_PLAYTEST_DB_PASSWORD", ""), args.database)
    database.require_connection()
    settings = configure_playtest_models(replace(settings, database=database),
        thinking_mode=args.thinking_mode, relaxed_budget=args.relaxed_budget)
    settings.director.require_connection()
    settings.review.require_connection()
    if settings.narration_render_mode == "model_rewrite":
        settings.narration.require_connection()
    directory = ROOT / ".local/test_results/playtest" / (args.database + "-" + namespace.prefix)
    directory.mkdir(parents=True, exist_ok=True)
    connect = mysql_connection_factory(database)
    if args.resume_room:
        bundle = resume_room_bundle(partial(pdf_work, MySQLReadUnitOfWork, connect, namespace), directory, args.resume_room)
    elif args.savepoint_clone:
        from scripts.savepoint_storage import clone_bundle
        bundle = clone_bundle(directory, connect, namespace)
    MigrationRunner(connect, namespace=namespace).apply()
    pool = ConnectionPool(connect)
    try:
        app = build_app(args, directory, settings, pool, namespace, bundle)
        print(f"Playtest http://127.0.0.1:{args.port}/play/index.html", flush=True)
        print(f"Private login file: {directory / 'account.json'}", flush=True)
        uvicorn.Server(uvicorn.Config(app, access_log=False, proxy_headers=False)).run(sockets=[listener])
    finally:
        pool.close()


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    launch = commands.add_parser("serve")
    launch.add_argument("--instance", default="manual")
    launch.add_argument("--port", type=int, default=5791)
    launch.add_argument("--mysql-port", type=int, default=3306)
    source = launch.add_mutually_exclusive_group()
    source.add_argument("--savepoint-clone", action="store_true",
                        help="resume a verified clone's restored release instead of loading current draft files")
    source.add_argument('--resume-room', help='reuse the original owned room binding instead of importing current draft files')
    launch.add_argument("--database", default="coc_db")
    launch.add_argument("--pdf-source-dir", type=Path, default=Path.home() / "Downloads")
    launch.add_argument("--room-materials", action="store_true", help="test the room-based PDF draft in a separate room")
    launch.add_argument("--public-room-directory", action="store_true", help="test linked public destination materials")
    launch.add_argument("--director-runtime-knowledge", action=argparse.BooleanOptionalAction, default=None,
                        help="mount the Director's knowledge lookup tool for comparison")
    launch.add_argument("--director-memory", action=argparse.BooleanOptionalAction, default=None,
                        help="mount the Director's memory Skill and script tool for comparison")
    launch.add_argument("--director-knowledge-sharing", action=argparse.BooleanOptionalAction, default=None,
                        help="mount the Director's targeted disclosure Skill for comparison")
    launch.add_argument("--thinking-mode", choices=("provider_default", "disabled"), default="provider_default")
    launch.add_argument("--harness-version", type=int, choices=versions.SUPPORTED_DIRECTOR_VERSIONS,
                        default=versions.CURRENT_DIRECTOR_VERSION)
    launch.set_defaults(review_tools=False, structured_review=False)
    launch.add_argument("--budget-multiplier", type=int, choices=versions.BUDGET_MULTIPLIERS,
                        default=versions.DEFAULT_BUDGET_MULTIPLIER)
    launch.add_argument("--relaxed-budget", action=argparse.BooleanOptionalAction, default=True)
    export = commands.add_parser("render")
    export.add_argument("input", type=Path)
    export.add_argument("output", type=Path)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "render":
        with args.output.open("x", encoding="utf-8") as out:
            out.write(render_turn_html(json.loads(args.input.read_text(encoding="utf-8-sig"))))
        return 0
    if not re.fullmatch(r"[a-z][a-z0-9]{0,11}", args.instance) or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", args.database):
        parser.error("invalid test instance or local database name")
    if args.resume_room is not None and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', args.resume_room):
        parser.error('invalid resume room id')
    if not 1024 <= args.port <= 65535 or not 1 <= args.mysql_port <= 65535:
        parser.error("invalid local port")
    if args.public_room_directory and not args.room_materials:
        parser.error("--public-room-directory requires --room-materials")
    if args.director_runtime_knowledge is None:
        args.director_runtime_knowledge = not args.public_room_directory
    if args.director_memory is None:
        args.director_memory = not args.public_room_directory
    if args.director_knowledge_sharing is None:
        args.director_knowledge_sharing = not args.public_room_directory
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", args.port))
            serve(args, listener)
    except Exception as error:
        print(f"Playtest startup failed ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
