"""Authenticated CLI uses the same HTTP contracts as every formal client."""

import argparse
import getpass
import json
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import quote, urlsplit

import httpx
from pydantic import ValidationError

from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.gameplay import GameTurnView
from src_test.domain.game.opening import InitializeOpeningRequest, OpeningPlan, OpeningResult, OpeningStatus
from src_test.domain.game.turns import ConfirmationReply
from src_test.adapter.client.sse import ClientFeedError


def server_url(value):
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError:
        raise argparse.ArgumentTypeError("server 地址无效") from None
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise argparse.ArgumentTypeError("server 必须为不含凭据或路径的 HTTP(S) 服务地址")
    return value.rstrip("/") + "/runtime/"


def parser():
    result = argparse.ArgumentParser(description="正式房间命令、状态与消息接收客户端")
    result.add_argument("--server", type=server_url, default="http://127.0.0.1:5780")
    result.add_argument("--login", required=True, help="正式账号；密码随后隐藏输入")
    commands = result.add_subparsers(dest="action", required=True)
    for action in ("submit", "status", "confirm", "cancel", "room", "characters", "opening", "opening-plans", "opening-review", "initialize", "feed", "watch"):
        command = commands.add_parser(action)
        command.add_argument("--session", required=True)
        if action in ("feed", "watch"):
            command.add_argument("--feed-state", type=Path, help="本地接收元数据日志；不保存密码、令牌或剧情正文")
            command.add_argument("--max-batches", type=int, default=50 if action == "feed" else 120)
            command.add_argument("--max-retries", type=int, default=3)
            command.add_argument("--poll-seconds", type=float, default=1)
            command.add_argument("--limit", type=int, default=6)
        if action == "submit":
            command.add_argument("--character", required=True)
            command.add_argument("--command-id", required=True, help="重试必须复用同一命令 ID")
            command.add_argument("--message", help="省略时交互输入行动")
        if action in ("submit", "confirm", "cancel", "initialize"):
            command.add_argument("--version", required=True, type=int)
        if action in ("status", "confirm", "cancel"):
            command.add_argument("--turn", required=True)
        if action in ("confirm", "cancel", "initialize"):
            command.add_argument("--request-id", required=True)
        if action in ("opening-review", "initialize"):
            command.add_argument("--plan-id", required=True)
        if action == "initialize":
            command.add_argument("--plan-hash", required=True, help="查看具体开局版本后确认的内容哈希")
    return result


def request_for(args):
    room = "sessions/"+quote(args.session, safe="")
    if args.action == "room":
        return "GET", room, None
    if args.action == "characters":
        return "GET", room+"/characters", None
    if args.action == "opening":
        return "GET", room+"/opening", None
    if args.action == "opening-plans":
        return "GET", room+"/opening/plans", None
    if args.action == "opening-review":
        return "GET", room+"/opening/plans/"+quote(args.plan_id, safe=""), None
    if args.action == "initialize":
        body = InitializeOpeningRequest(request_id=args.request_id, plan_id=args.plan_id,
            confirmed_plan_hash=args.plan_hash, expected_state_version=args.version)
        return "POST", room+"/opening", body.model_dump()
    if args.action == "submit":
        body = PlayerCommand(command_id=args.command_id, expected_state_version=args.version,
            message=args.message if args.message is not None else input("行动："))
        return "POST", room+"/characters/"+quote(args.character, safe="")+"/commands", body.model_dump()
    turn = room+"/turns/"+quote(args.turn, safe="")
    if args.action == "status":
        return "GET", turn, None
    body = ConfirmationReply(request_id=args.request_id, expected_state_version=args.version, decision=args.action)
    return "POST", turn+"/confirmations", body.model_dump()


def main(argv=None, *, client_factory=httpx.Client):
    args = parser().parse_args(argv)
    try:
        feed_action = args.action in ("feed", "watch")
        if feed_action:
            from src_test.adapter.client.feed_client import record_id
            record_id(args.session)
            if (not 1 <= args.max_batches <= 1000 or not 0 <= args.max_retries <= 10
                    or not 0 <= args.poll_seconds <= 60 or not 1 <= args.limit <= 20):
                raise ValueError("invalid finite feed policy")
        else:
            method, path, body = request_for(args)
        password = getpass.getpass("密码：")
        token = None
        with client_factory(base_url=args.server, timeout=15, follow_redirects=False) as client:
            try:
                response = client.post("auth/login", json={"login":args.login, "password":password})
                password = None
                if response.status_code != 200:
                    print(json.dumps({"error":"authentication_failed"}))
                    return 1
                token = response.json()["access_token"]
                if not isinstance(token, str) or not token:
                    raise ValueError("invalid authentication response")
                if feed_action:
                    from src_test.adapter.client.feed_client import FeedClient
                    from src_test.adapter.client.feed_journal import SQLiteJournal
                    root = Path(os.getenv("LOCALAPPDATA") or Path.home()/".cache")/"coc_structure"
                    journal = SQLiteJournal(args.feed_state or root/"feed_client.sqlite3")
                    def consume(value):
                        print(json.dumps(value,ensure_ascii=False),flush=True)
                    result = FeedClient(client,token=token,session_id=args.session,journal=journal,consume=consume,sleeper=time.sleep).run(
                        watch=args.action == "watch",max_batches=args.max_batches,max_retries=args.max_retries,
                        poll_seconds=args.poll_seconds,limit=args.limit)
                    print(json.dumps({"feed":result},ensure_ascii=False))
                    return 0
                response = client.request(method, path, json=body, headers={"Authorization":"Bearer "+token})
                if response.status_code not in (200, 202):
                    print(json.dumps({"error":"request_rejected", "status":response.status_code}))
                    return 1
                data = response.json()
                if args.action == "opening":
                    data = OpeningStatus.model_validate(data).model_dump(mode="json")
                elif args.action == "initialize":
                    data = OpeningResult.model_validate(data).model_dump(mode="json")
                elif args.action == "opening-review":
                    plan = OpeningPlan.model_validate(data["plan"])
                    if data["content_hash"] != plan.content_hash:
                        raise ValueError("opening review hash mismatch")
                    data = {"plan":plan.model_dump(mode="json"), "content_hash":plan.content_hash}
                elif args.action not in ("room", "characters", "opening-plans"):
                    data = GameTurnView.model_validate(data).model_dump(mode="json")
                print(json.dumps(data, ensure_ascii=False))
                return 0
            finally:
                if token:
                    try:
                        client.post("auth/logout", headers={"Authorization":"Bearer "+token})
                    except httpx.HTTPError:
                        pass
    except (httpx.HTTPError, ValidationError, ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        print(json.dumps({"error":"client_request_failed"}))
        return 1
    except (EOFError, KeyboardInterrupt):
        return 130
    except ClientFeedError as error:
        print(json.dumps({"error":error.code}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
