"""Owned real HTTP server with an explicit post-commit ACK response failure."""

from contextlib import contextmanager
from hashlib import sha256
import socket
import threading
import time

import uvicorn

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.feed_service import FeedService
from src_test.service.session_service import SessionService
from tests.test_feed_service import prepared


class LostAckResponse:
    def __init__(self, app):
        self.app, self.lost, self.requests = app, False, []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":return await self.app(scope,receive,send)
        status, replace = None, False
        async def observed(message):
            nonlocal status, replace
            if message["type"] == "http.response.start":
                status=message["status"]
                if scope["path"].endswith("/ack") and status==200 and not self.lost:
                    self.lost,replace,status=True,True,503
                    message={**message,"status":503,"headers":[(b"content-type",b"application/json"),(b"cache-control",b"no-store")]}
                self.requests.append([scope["method"],scope["path"],status])
            elif message["type"] == "http.response.body" and replace:
                message={"type":"http.response.body","body":b'{"error":"controlled_lost_ack_response"}',"more_body":False}
            await send(message)
        await self.app(scope,receive,observed)


@contextmanager
def live_client_fixture():
    db,owner,player,other,receipt=prepared()
    passwords=ScryptPasswords();encoded=passwords.hash("client-loopback-password")
    for key,account in db.data["accounts"].items():db.data["accounts"][key]=account.model_copy(update={"password_hash":encoded})
    auth=AuthService(db.work,passwords)
    app=LostAckResponse(create_app(create_runtime_app(auth,SessionService(db.work),feed_service=FeedService(db.work))))
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM);listener.bind(("127.0.0.1",0));listener.listen(32)
    server=uvicorn.Server(uvicorn.Config(app,log_level="critical",access_log=False,lifespan="off"))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    try:
        deadline=time.monotonic()+5
        while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(0.01)
        if not server.started:raise RuntimeError("owned client test server did not start")
        yield {"db":db,"auth":auth,"player":player,"receipt":receipt,"observer":app,
            "server":"http://127.0.0.1:"+str(listener.getsockname()[1]),
            "text_sha256":sha256(receipt.proposal.disclosures[0].text.encode()).hexdigest()}
    finally:
        server.should_exit=True;thread.join(5)
        if thread.is_alive():server.force_exit=True;thread.join(5)
        listener.close()
        if thread.is_alive():raise RuntimeError("owned client test server did not stop")
