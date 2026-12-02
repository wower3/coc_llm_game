"""Minimal HTTP client for the local playtest servers (read + one command)."""

import json
import os
import sys
import urllib.error
import urllib.request

ROOM = "room-8b38b2c7980049089862e98d70151f06"
CHAR = "char-4c1e389aabbe4d7b8f9787ff5973f6ac"
# Fallback for the room this fixture was built on. A cloned room gets a fresh account in its own
# instance directory, so these go stale whenever the room is recreated — override with
# COC_REPLAY_LOGIN / COC_REPLAY_PASSWORD, or copy them from
# .local/test_results/playtest/<instance>/account.json. A 401 here means stale, not broken.
LOGIN, PASSWORD = "tester-e22556aa", "zdlYDqAjOI6k3PIngAnzlLGZ"


def credentials():
    return (os.environ.get("COC_REPLAY_LOGIN") or LOGIN,
            os.environ.get("COC_REPLAY_PASSWORD") or PASSWORD)


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.token = None

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Origin", self.base)
        request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", "Bearer " + self.token)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read().decode()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as error:
            raw = error.read().decode()
            try:
                return error.code, json.loads(raw)
            except ValueError:
                return error.code, raw

    def login(self, login=None, password=None):
        if login is None or password is None:
            login, password = credentials()
        status, body = self.call("POST", "/runtime/auth/login", {"login": login, "password": password})
        if status != 200:
            raise SystemExit(f"login failed {status}: {body}（401 多为账号过期：见 client.py 顶部说明）")
        self.token = body["access_token"]
        return body


if __name__ == "__main__":
    port = int(sys.argv[1])
    client = Client(port)
    print(client.login())
    print(client.call("GET", f"/runtime/sessions/{ROOM}")[0])
    print(json.dumps(client.call("GET", f"/runtime/sessions/{ROOM}/play-view")[1], ensure_ascii=False)[:1200])
