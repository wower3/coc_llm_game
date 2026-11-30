"""Synthetic executor behind real HTTP application services; never production routing."""
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, RLock
from types import SimpleNamespace
import socket
import threading
import time
import uvicorn
from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.opening import OpeningStatus
from src_test.service.auth_service import AuthService
from src_test.service.check_service import confirmation_binding
from src_test.service.dossier_service import DossierService
from src_test.service.entry_service import EntryService
from src_test.service.feed_service import FeedService
from src_test.service.game_service import GameService
from src_test.service.presentation_service import PresentationService
from src_test.service.session_service import SessionService
from tests.presentation_fixtures import finish_demo_turn


class FaultResponses:
    """Response loss after an operation succeeded, not TCP loss or database failure."""
    def __init__(self, app, enabled=True):
        self.app=app;self.remaining=set(("commands","confirmations","ack")) if enabled else set()
        self.requests=[];self.replaced=[]
        self.worker=None
    def close(self):
        if self.worker is not None:self.worker.close()
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        replace=False
        async def observed(message):
            nonlocal replace
            if message['type']=='http.response.start':
                method,path,status=scope['method'],scope['path'],message['status'];suffix=path.rsplit('/',1)[-1]
                if method=='POST' and status in (200,202) and suffix in self.remaining:
                    self.remaining.remove(suffix);self.replaced.append(suffix);replace=True;status=503
                    message={**message,'status':503,'headers':[(b'content-type',b'application/json'),(b'cache-control',b'no-store')]}
                self.requests.append((method,path,status))
            elif message['type']=='http.response.body' and replace:
                message={'type':'http.response.body','body':b'{"error":"service_unavailable"}','more_body':False}
            await send(message)
        await self.app(scope,receive,observed)


class SyntheticWorker:
    """Test-only bounded scheduling, separate from formal HTTP acceptance."""
    def __init__(self, game, work_factory, observe=None):
        self.game,self.work_factory=game,work_factory
        self.observe=observe or (lambda _name: nullcontext())
        self.executor=ThreadPoolExecutor(max_workers=1)
        self.lock=RLock();self.capacity=BoundedSemaphore(16);self.pending=set();self.errors=[]
    def enqueue(self, stage, actor, room, turn_id, revision, request_id=None):
        key=(stage,room,turn_id)
        with self.lock:
            if key in self.pending:return
            if not self.capacity.acquire(blocking=False):raise RuntimeError('fixture worker capacity exceeded')
            self.pending.add(key)
            try:future=self.executor.submit(self.run,stage,actor,room,turn_id,revision,request_id)
            except Exception:
                self.pending.remove(key);self.capacity.release();raise
        def completed(result):
            with self.lock:
                self.pending.discard(key);self.capacity.release()
                if result.exception() is not None and len(self.errors)<8:self.errors.append(type(result.exception()).__name__)
        future.add_done_callback(completed)
    def run(self,stage,actor,room,turn_id,revision,request_id):
        with self.observe('worker_start'):
            run=self.game.turns.start(room,turn_id,expected_revision=revision)
        if stage=='accepted':
            request=CheckRequest(action_id='demo-sanity',plan={'kind':'sanity','success_loss':'0','failure_loss':'2'})
            with self.observe('worker_request_confirmation'):
                self.game.turns.request_confirmation(room,turn_id,execution_id=run.execution_id,expected_revision=run.revision,
                    public_prompt='【恢复验收演示】确认进行理智检定？',private_payload=confirmation_binding(request),ttl_seconds=86400)
        else:
            finish_demo_turn(SimpleNamespace(work=self.work_factory),actor,run,confirmation_request_id=request_id,
                clue='【恢复验收演示】调查记录已确认，理智只扣除一次。',observe=self.observe)
    def close(self):
        # Finish the owned worker before the test drops its isolated SQL namespace.
        self.executor.shutdown(wait=True)


def fullchain_app(work_factory, passwords, *, scene_bindings=None, faults=True, asynchronous=False, observe=None, read_work_factory=None):
    read_work_factory=read_work_factory or work_factory
    rooms=SessionService(work_factory,read_work_factory=read_work_factory)
    class Executor(GameService):
        # All inputs receive the same explicit test protocol. No scenario inference.
        def submit(self,actor,room,char,command):
            view=super().submit(actor,room,char,command)
            if view.status=='accepted':
                if asynchronous:
                    worker.enqueue('accepted',actor,room,view.turn_id,view.revision)
                    return view
                run=self.turns.start(room,view.turn_id,expected_revision=view.revision)
                request=CheckRequest(action_id='demo-sanity',plan={'kind':'sanity','success_loss':'0','failure_loss':'2'})
                self.turns.request_confirmation(room,view.turn_id,execution_id=run.execution_id,expected_revision=run.revision,
                    public_prompt='【恢复验收演示】确认进行理智检定？',private_payload=confirmation_binding(request),ttl_seconds=86400)
            return self.get(actor,room,view.turn_id)
        def respond(self,actor,room,turn_id,reply):
            view=super().respond(actor,room,turn_id,reply)
            if view.status=='ready':
                if asynchronous:
                    worker.enqueue('ready',actor,room,turn_id,view.revision,reply.request_id)
                    return view
                run=self.turns.start(room,turn_id,expected_revision=view.revision)
                finish_demo_turn(SimpleNamespace(work=work_factory),actor,run,
                    confirmation_request_id=reply.request_id,clue='【恢复验收演示】调查记录已确认，理智只扣除一次。')
            return self.get(actor,room,turn_id)
    class Opening:
        @staticmethod
        def status_from_locked(work,record):
            return OpeningStatus(session_id=record.session_id,initialized=True,current_state_version=record.state_version,initial_state_version=1)
        def status(self,actor,room):
            record=rooms.room(actor,room)
            return OpeningStatus(session_id=room,initialized=True,current_state_version=record.state_version,initial_state_version=1)
    game=Executor(work_factory,read_work_factory=read_work_factory)
    opening=Opening()
    worker=SyntheticWorker(game,work_factory,observe) if asynchronous else None
    runtime=create_runtime_app(AuthService(work_factory,passwords),rooms,turn_service=game,
        opening_service=opening,feed_service=FeedService(work_factory,read_work_factory=read_work_factory),dossier_service=DossierService(read_work_factory),
        entry_service=EntryService(read_work_factory,opening_status_in=opening.status_from_locked),
        presentation_service=PresentationService(read_work_factory,scene_bindings=scene_bindings))
    result=FaultResponses(create_app(runtime),faults);result.worker=worker
    return result


@contextmanager
def live_app(app, *, port=0):
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM);listener.bind(('127.0.0.1',port));listener.listen(32)
    origin='http://127.0.0.1:'+str(listener.getsockname()[1])
    server=uvicorn.Server(uvicorn.Config(app,log_level='critical',access_log=False,lifespan='off'))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    try:
        deadline=time.monotonic()+5
        while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.01)
        if not server.started:raise RuntimeError('owned fullchain listener failed')
        yield origin
    finally:
        server.should_exit=True;thread.join(5)
        if thread.is_alive():server.force_exit=True;thread.join(5)
        listener.close()
        close=getattr(app,'close',None)
        if close is not None:close()
        if thread.is_alive():raise RuntimeError('owned fullchain listener did not stop')
