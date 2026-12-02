"""Acknowledge the newest narration message so its publication job can finish."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Client, ROOM

port, turn = int(sys.argv[1]), sys.argv[2]
client = Client(port)
client.login()
items, after = [], None
for _ in range(20):
    path = f"/runtime/sessions/{ROOM}/feed?limit=20" + (f"&after_id={after}" if after else "")
    code, page = client.call("GET", path)
    if code != 200:
        print("feed", code, page)
        break
    if not page["items"]:
        break
    items.extend(page["items"])
    after = page["items"][-1]["message_id"]
print("collected", len(items))
for item in items:
    if item["payload"]["turn_id"] != turn:
        continue
    message = item["message_id"]
    print("target", message, "reception", item["reception"])
    token = item.get("receipt_token")
    if not token:
        code, offered = client.call("POST", f"/runtime/sessions/{ROOM}/feed/{message}/offer", {})
        print("offer", code, str(offered)[:100])
        token = (offered or {}).get("receipt_token")
    code, done = client.call("POST", f"/runtime/sessions/{ROOM}/feed/{message}/ack", {"receipt_token": token})
    print("ack", code, str(done)[:200])
