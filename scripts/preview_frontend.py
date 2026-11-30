"""Local UI preview only: explicit demo state, no SQL, model or fault injection."""
import argparse
import json
import os
from pathlib import Path
import socket
import time
from urllib.parse import urlsplit

from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.opening import OpeningStatus
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService, normalize_login
from src_test.service.feed_service import FeedService
from src_test.service.dossier_service import DossierService
from src_test.service.entry_service import EntryService
from src_test.service.presentation_service import PresentationService
from src_test.service.game_service import GameService
from src_test.service.room_state_service import RoomStateService
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / ".local/frontend_preview"
DEMO_TEXT = "【本地页面预览 · 演示记录】\n\n夜雨刚停，墓园的铁门半掩。门房里亮着一盏煤油灯，灯影在起雾的玻璃上轻轻晃动。\n\n门边的人抬起头，将视线停在你身上。\n\n“你来得有些晚了。是来找人的，还是来问一桩旧事？”\n\n你可以在下方填写行动，查看待确认卡的交互。这里使用演示数据，不运行 AI 主持。"


def account_config(value):
    if (not isinstance(value, dict) or set(value) != {"schema_version", "login", "password_hash"}
            or value["schema_version"] != "frontend-preview-account-1"
            or not isinstance(value["password_hash"], str) or not value["password_hash"]):
        raise ValueError("invalid preview account")
    login = normalize_login(value["login"])
    if login != value["login"]:
        raise ValueError("invalid preview login")
    return value


class ClosedPreviewTools:
    def __getattr__(self, name):
        def closed(*args, **kwargs):
            raise AccessDenied("unavailable in local preview")
        return closed


def create_preview_app(account, origin, *, interactive=False):
    account = account_config(account)
    address = urlsplit(origin)
    if (address.scheme != "http" or address.hostname != "127.0.0.1" or not address.port
            or address.username or address.password or address.path or address.query or address.fragment):
        raise ValueError("preview must use the local listener origin")
    db, _, player, _, initial_receipt = dossier_fixture(include_other=False, narrative=DEMO_TEXT, render=True)
    # Fresh, isolated preview identity; other fixture accounts keep unusable hashes.
    row = db.data["accounts"][player.user_id]
    db.data["accounts"][player.user_id] = row.model_copy(update={
        "login": account["login"], "password_hash": account["password_hash"]})
    rooms = SessionService(db.work)

    class PreviewGame(GameService):
        def submit(self, actor, room, character, command):
            view = super().submit(actor, room, character, command)
            if view.status == "accepted":
                running = self.turns.start(room, view.turn_id, expected_revision=view.revision)
                self.turns.request_confirmation(room, view.turn_id, execution_id=running.execution_id,
                    expected_revision=running.revision, ttl_seconds=86400,
                    public_prompt=("交互演示：查看一次理智检定、记录展开与场景过渡？\n固定演示掷骰与审阅替身，仅改变本地演示状态。" if interactive else
                        "页面交互演示：是否靠近门房，进行一次聆听检定？\n此预览只展示确认交互，不运行 AI 或进行真实结算。"))
            return self.get(actor, room, view.turn_id)

        def respond(self, actor, room, turn_id, reply):
            result = super().respond(actor, room, turn_id, reply)
            if interactive and result.status == "ready":
                from tests.presentation_fixtures import finish_demo_turn
                run = self.turns.start(room, turn_id, expected_revision=result.revision)
                finish_demo_turn(db, actor, run, clue="【交互演示】检定与理智损失已结算一次，门房的调查记录已加入笔记。")
            return self.get(actor, room, turn_id)

    class PreviewOpening(ClosedPreviewTools):
        def status_from_locked(self, work, session):
            return OpeningStatus(session_id=session.session_id,initialized=True,current_state_version=session.state_version,initial_state_version=1)
        def status(self, actor, room):
            session = rooms.room(actor, room)
            return OpeningStatus(session_id=room, initialized=True,
                current_state_version=session.state_version, initial_state_version=1)

    opening=PreviewOpening()
    runtime = create_runtime_app(AuthService(db.work, ScryptPasswords()), rooms,
        room_state_service=RoomStateService(db.work), turn_service=PreviewGame(db.work),
        content_service=ClosedPreviewTools(), scenario_service=ScenarioService(db.work),
        opening_service=opening, feed_service=FeedService(db.work), dossier_service=DossierService(db.work),
        entry_service=EntryService(db.work,opening_status_in=opening.status_from_locked),
        presentation_service=PresentationService(db.work, scene_bindings=(
            {(initial_receipt.release_id, initial_receipt.bundle_hash, "loc_y"): "archive-interior",
             (initial_receipt.release_id, initial_receipt.bundle_hash, "loc_x"): "archive-night"} if interactive else {})))
    app = create_app(runtime)
    template = (ROOT / "src_test/front/index.html").read_text(encoding="utf-8")
    replacements = {
        "<body>": '<body data-preview="true">',
        'value="http://127.0.0.1:5780"': 'value="' + origin + '"',
        "隐秘档案 · CoC 调查记录": "隐秘档案 · 本地前端预览",
        "COC · 一份属于你的调查记录": "本地前端预览 · 演示数据 · 不运行 AI 主持",
        '<div class="scene-kicker"><span>调查记录</span>': '<div class="scene-kicker"><span>本地前端预览 · 调查记录</span>',
        '<option value="memory">': '<option value="memory" selected>',
    }
    for source, target in replacements.items():
        if template.count(source) != 1:
            raise ValueError("preview template changed")
        template = template.replace(source, target)

    @app.get("/")
    def home():
        return RedirectResponse("/play/")

    @app.get("/play/")
    @app.get("/play/index.html")
    @app.get("/play/game.html")
    def page():
        return HTMLResponse(template, headers={"Cache-Control": "no-store"})

    @app.get("/preview-status")
    def status():
        return {"mode": "local_frontend_preview", "room": "room-a", "provider_calls": 0, "game_sql_calls": 0}

    app.mount("/play", StaticFiles(directory=ROOT / "src_test/front", html=True))
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--instance", default="default", choices=("default", "d004", "d005"))
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("invalid local port")
    listener = None
    try:
        account = account_config(json.loads((STATE_DIR / "account.json").read_text(encoding="utf-8")))
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", args.port)); listener.listen(32)
        origin = "http://127.0.0.1:" + str(listener.getsockname()[1])
        app = create_preview_app(account, origin, interactive=args.instance == "d005")
        state = {"schema_version": "frontend-preview-service-1", "pid": os.getpid(),
            "origin": origin, "page_url": origin + "/play/", "room": "room-a", "mode": "local_preview",
            "started_at": int(time.time())}
        state_path = STATE_DIR / ("service.json" if args.instance == "default" else "service-" + args.instance + ".json")
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")).run(sockets=[listener])
        return 0
    except Exception as error:
        print(json.dumps({"preview_started": False, "error_type": type(error).__name__}), flush=True)
        return 1
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
