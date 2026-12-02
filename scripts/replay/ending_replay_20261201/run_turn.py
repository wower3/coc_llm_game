"""Send one player command to a cloned room and wait for the turn to finish."""

import json
import os
import sys
import time
from uuid import uuid4

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Client, ROOM, CHAR


def main():
    port, message, version = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    client = Client(port)
    client.login()
    command_id = "replay-" + uuid4().hex[:10]
    status, body = client.call("POST", f"/runtime/sessions/{ROOM}/characters/{CHAR}/commands",
                               {"command_id": command_id, "expected_state_version": version, "message": message})
    print("submit", status, json.dumps(body, ensure_ascii=False)[:400])
    if status not in (200, 201, 202):
        return
    turn_id = body.get("turn_id") or body.get("turn")
    deadline = time.time() + 420
    last = None
    while time.time() < deadline:
        code, view = client.call("GET", f"/runtime/sessions/{ROOM}/characters/{CHAR}/play-view")
        turn = (view or {}).get("current", {}).get("turn")
        state = json.dumps(turn, ensure_ascii=False) if turn else "idle"
        if state != last:
            print("poll", code, state[:200])
            last = state
        if turn and turn.get("status") in ("completed", "failed", "waiting_input"):
            print("final", json.dumps(turn, ensure_ascii=False)[:800])
            break
        time.sleep(5)
    else:
        print("TIMEOUT")
    code, view = client.call("GET", f"/runtime/sessions/{ROOM}")
    print("session", json.dumps(view, ensure_ascii=False))


if __name__ == "__main__":
    main()
