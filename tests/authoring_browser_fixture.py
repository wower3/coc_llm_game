"""Owned temporary authoring app. All scenario material and approvals are synthetic."""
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
from src_test.domain.scenario.authoring import EditDraftRequest
from src_test.domain.scenario.preparation import PreparationRequest
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.authoring_service import AuthoringService
from src_test.service.content_service import ContentService, PreparationExecutor
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.authoring_fixtures import mutation
from tests.fakes_runtime import MemoryDatabase
from tests.preparation_fixtures import FakePreparationModel, profile
from tests.release_fixtures import confirmed_bundle

LOGIN='author-browser-test'
PASSWORD='authoring-browser-test-only'


class Fixture:
    def __init__(self,*,losses=False):
        self.db=MemoryDatabase();self.posts=[];self.losses={'PUT':losses,'confirm':losses,'publish':losses};self.lost=0
        auth=AuthService(self.db.work,ScryptPasswords());owner=auth.provision(LOGIN,PASSWORD)
        auth.provision('author-browser-other',PASSWORD)
        content=ContentService(self.db.work,profile());authoring=AuthoringService(self.db.work)
        text='【页面验证用虚构材料，不是已确认剧本】\n\n调查员抵达雾港，收到一封没有署名的来信。码头仍在营业，值班员知道近日的船只动向。\n\n询问值班员可以了解渡船时刻。调查员也可先去旅店或沿岸走访，不必取得全部信息。\n\n纸条上的 <b>原样记录</b> 是文字，不是网页指令。'
        for index in (1,2):
            request=PreparationRequest(request_id='prep-'+str(index),scenario_id='harbor_ui',version='test-'+str(index),
                title='雾港来信 · 页面验证样例'+('（待导入）' if index==2 else ''),
                sources=[{'id':'source','path':'雾港来信_页面验证.txt','kind':'synthetic','text':text}])
            task=content.create(owner,request);executor=PreparationExecutor(content,FakePreparationModel(content.profile))
            executor.run_once(task_id=task.task_id);executor.run_once(task_id=task.task_id)
            if index==1:
                from src_test.domain.scenario.authoring import PreparationDraftRequest
                draft=authoring.create(owner,PreparationDraftRequest(source_kind='preparation',request_id='copy',
                    preparation_task_id=task.task_id,preparation_draft_hash=content.get(owner,task.task_id).draft_hash))
                package=authoring.get(owner,draft.draft_id).material.draft.package.model_dump(mode='json');ref=package['excerpts'][0]['id']
                package['background']='一封没有署名的来信，将调查员带到雾港。这里的人各有顾虑，事实需要从观察与交谈中逐步确认。'
                package['keeper_notes']=['页面测试材料，无真实模组确认。','调查顺序自由，NPC 说法与世界真相分开记录。']
                package['entities']=[{'id':'clerk','kind':'character','name':'码头值班员','description':'熟悉船只时刻；交谈方式由主持结合背景判断。','source_refs':[ref]}]
                package['events']=[{'id':'timetable','title':'了解渡船时刻','phase_id':'investigation','entity_ids':['clerk'],
                    'description':'根据调查员的实际行动记录所获信息，不自动视作取得全部线索。','critical':False,'occurrence':'repeatable','source_refs':[ref]}]
                self.initial=authoring.edit(owner,draft.draft_id,EditDraftRequest(**mutation(draft,'seed-edit',package=package)))
        ScenarioService(self.db.work).import_confirmed(owner,confirmed_bundle(title='档案范例 · 已发布协议材料'))
        runtime=create_runtime_app(auth_service=auth,content_service=content,authoring_service=authoring,
            scenario_service=ScenarioService(self.db.work),session_service=SessionService(self.db.work))
        app=create_app(runtime);app.mount('/play',StaticFiles(directory=Path(__file__).resolve().parents[1]/'src_test/front',html=True))
        self.app=app

    async def __call__(self,scope,receive,send):
        replace=False
        async def observed(message):
            nonlocal replace
            if message['type']=='http.response.start':
                method,path=scope['method'],scope['path'];status=message['status']
                if method in ('POST','PUT') and '/scenario-drafts' in path:
                    self.posts.append((method,path,status))
                    key='PUT' if method=='PUT' else 'confirm' if path.endswith('/confirm') else 'publish' if path.endswith('/publish') else None
                    if key and status in (200,201) and self.losses[key]:
                        self.losses[key]=False;self.lost+=1;replace=True
                        message={**message,'status':503,'headers':[(b'content-type',b'application/json'),(b'cache-control',b'no-store')]}
            elif message['type']=='http.response.body' and replace:
                message={'type':'http.response.body','body':b'{"error":"service_unavailable"}','more_body':False}
            await send(message)
        await self.app(scope,receive,observed)

    def counts(self):
        return {k:len(self.db.data[k]) for k in ('scenario_draft_revisions','scenario_draft_confirmations','releases','scenario_authoring_receipts')}


def serve(fixture,port=0):
    listener=socket.socket();listener.bind(('127.0.0.1',port));listener.listen(32)
    server=uvicorn.Server(uvicorn.Config(fixture,log_level='critical',access_log=False,lifespan='off'))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    deadline=time.monotonic()+5
    while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.01)
    if not server.started:raise RuntimeError('temporary author fixture failed to start')
    return server,thread,listener,'http://127.0.0.1:'+str(listener.getsockname()[1])


def main():
    fixture=Fixture();server,thread,listener,url=serve(fixture)
    print(json.dumps({'url':url+'/play/authoring.html','login':LOGIN,'password':PASSWORD,'synthetic_fixture_only':True}),flush=True)
    try:
        for command in sys.stdin:
            if command.strip()=='stop':break
            print(json.dumps({'counts':fixture.counts(),'model_calls':0,'sql_calls':0}),flush=True)
    finally:
        server.should_exit=True;thread.join(5);listener.close()
        print(json.dumps({'server_stopped':not thread.is_alive(),'model_calls':0,'sql_calls':0}),flush=True)


if __name__=='__main__':main()
