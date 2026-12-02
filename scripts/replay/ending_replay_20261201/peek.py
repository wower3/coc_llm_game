import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Client, ROOM, CHAR

port = int(sys.argv[1])
client = Client(port)
client.login()
for path in (f"/runtime/sessions/{ROOM}",
             f"/runtime/sessions/{ROOM}/characters/{CHAR}/play-view",
             f"/runtime/sessions/{ROOM}/feed?limit=2"):
    status, body = client.call("GET", path)
    print(path, status)
    print(json.dumps(body, ensure_ascii=False)[:900])
    print("---")
