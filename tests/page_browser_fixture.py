"""Owned local browser fixture, never mounted by the production application.

Synthetic approvals, opening status and confirmation worker are explicit test ports.
Real auth, room authority, command deduplication, confirmation and feed/ACK services
run against transactional memory. No supplier, game SQL or private .env is used.
"""
import json
from pathlib import Path
import socket
import sys
import threading
import time

from fastapi.staticfiles import StaticFiles
import uvicorn

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.opening import OpeningStatus
from src_test.domain.game.turns import TurnConflict
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.feed_service import FeedService
from src_test.service.dossier_service import DossierService
from src_test.service.entry_service import EntryService
from src_test.service.game_service import GameService
from src_test.service.job_service import without_lease
from src_test.service.session_service import SessionService
from tests.test_feed_service import prepared


class Observed:
    def __init__(self, app):
        self.app = app
        self.requests = []
        self.lose_command = True
        self.lose_confirmation = True
        self.replaced = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        replace = False
        async def observed(message):
            nonlocal replace
            if message["type"] == "http.response.start":
                path, method, status = scope["path"], scope["method"], message["status"]
                flag = "lose_command" if path.endswith("/commands") else "lose_confirmation" if path.endswith("/confirmations") else None
                if flag and method == "POST" and status in (200, 202) and getattr(self, flag):
                    setattr(self, flag, False)
                    replace = True
                    self.replaced.append(path)
                    status = 503
                    message = {**message, "status": 503, "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]}
                self.requests.append([method, path, status])
            elif message["type"] == "http.response.body" and replace:
                message = {"type": "http.response.body", "body": b'{"error":"service_unavailable"}', "more_body": False}
            await send(message)
        await self.app(scope, receive, observed)


def main(*, required=False):
    text = "【页面验收用虚构记录】\n\n夜雨刚停，墓园的铁门半掩。门房里亮着一盏煤油灯，灯影在玻璃上轻轻晃动。\n\n门边的人抬起头：\n“你来得有些晚了。是来找人的，还是来问一桩旧事？”\n\n笔记中的字样 <b>待核对</b> 仍按普通文字记录。"
    db, owner, player, other, receipt = prepared([
        {"text": text, "character_ids": ["actor-a"], "source_event_ids": ["current-private-event-id"]}])
    passwords = ScryptPasswords()
    encoded = passwords.hash("page-browser-test-only")
    for key, account in db.data["accounts"].items():
        db.data["accounts"][key] = account.model_copy(update={"password_hash": encoded})
    rooms = SessionService(db.work)

    class FixtureGame(GameService):
        def ask(self, room, view):
            running = self.turns.start(room, view.turn_id, expected_revision=view.revision)
            self.turns.request_confirmation(room, view.turn_id, execution_id=running.execution_id,
                expected_revision=running.revision,
                public_prompt="【程序确认验收】必需判定已触发，请掷骰。" if required else "靠近门房，进行一次聆听检定？",
                private_payload={"test_private": "NEVER_SEND_TO_BROWSER"}, required=required, ttl_seconds=1 if required else 900)

        def ask_after_previous_delivery(self, room, view):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    self.ask(room, view)
                    return
                except TurnConflict:
                    time.sleep(0.05)

        def submit(self, actor, room, character, command):
            view = super().submit(actor, room, character, command)
            if view.status == "accepted":
                if required:
                    threading.Thread(target=self.ask_after_previous_delivery, args=(room, view), daemon=True).start()
                else:
                    self.ask(room, view)
            return self.get(actor, room, view.turn_id)

    class FixtureOpening:
        @staticmethod
        def status_from_locked(work,record):
            return OpeningStatus(session_id=record.session_id,initialized=True,current_state_version=record.state_version,initial_state_version=1)
        def status(self, actor, room):
            record = rooms.room(actor, room)
            return OpeningStatus(session_id=room, initialized=True,
                current_state_version=record.state_version, initial_state_version=1)

    game = FixtureGame(db.work)
    runtime = create_runtime_app(AuthService(db.work, passwords), rooms, turn_service=game,
        opening_service=FixtureOpening(), feed_service=FeedService(db.work), dossier_service=DossierService(db.work),
        entry_service=EntryService(db.work,opening_status_in=FixtureOpening.status_from_locked))
    app = create_app(runtime)
    app.mount("/play", StaticFiles(directory=Path(__file__).resolve().parents[1]/"src_test/front", html=True))
    observer = Observed(app)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 0)); listener.listen(32)
    server = uvicorn.Server(uvicorn.Config(observer, log_level="critical", access_log=False, lifespan="off"))
    thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
    thread.start()
    def summary():
        return {"http_requests": len(observer.requests), "command_posts": sum(m == "POST" and p.endswith("/commands") for m,p,_ in observer.requests),
            "confirmation_posts": sum(m == "POST" and p.endswith("/confirmations") for m,p,_ in observer.requests),
            "ack_posts": sum(m == "POST" and p.endswith("/ack") for m,p,_ in observer.requests),
            "controlled_response_losses": len(observer.replaced), "turns": len(db.data["turns"]),
            "provider_calls": 0, "game_sql_calls": 0, "storage": "transactional_memory_fixture"}
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        if not server.started:
            raise RuntimeError("owned page fixture did not start")
        print(json.dumps({"url": "http://127.0.0.1:"+str(listener.getsockname()[1])+"/play/", "login": player.user_id,
            "other_login": other.user_id, "password": "page-browser-test-only", "room": "room-a", "fixture_only": True}), flush=True)
        for line in sys.stdin:
            action = line.strip()
            if action == "stop": break
            if action == "pause":
                with db.work() as work:
                    turn = work.turns.active("room-a")
                    job = work.jobs.for_turn("room-a", turn.turn_id, "director")
                    work.jobs.save(without_lease(job, "failed", error_code="worker_failure"), expected_revision=job.revision)
                    work.commit()
            elif action == "revoke": rooms.assign_character(owner, "room-a", "actor-a", None)
            elif action == "trace": print(json.dumps({"requests": observer.requests[-30:]}), flush=True)
            print(json.dumps(summary()), flush=True)
    finally:
        server.should_exit = True; thread.join(5)
        if thread.is_alive(): server.force_exit = True; thread.join(5)
        listener.close()
        print(json.dumps({**summary(), "server_stopped": not thread.is_alive()}), flush=True)


if __name__ == "__main__":
    main()
