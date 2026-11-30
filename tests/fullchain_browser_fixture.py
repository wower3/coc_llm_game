"""Owned interactive UI fixture. Response faults and synthetic executor are test-only."""
import json
from pathlib import Path
import sys
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from src_test.infrastructure.security.passwords import ScryptPasswords
from tests.dossier_fixtures import dossier_fixture
from tests.fullchain_support import fullchain_app,live_app
from tests.presentation_fixtures import scene_bindings


def main():
    root=Path(__file__).resolve().parents[1]
    account=json.loads((root/'.local/frontend_preview/account.json').read_text(encoding='utf-8'))
    db,_,player,_,receipt=dossier_fixture(include_other=False,render=True,narrative='【恢复验收演示】固定执行器、内存事务与响应故障，非真实 AI 跑团。')
    row=db.data['accounts'][player.user_id]
    db.data['accounts'][player.user_id]=row.model_copy(update={'login':account['login'],'password_hash':account['password_hash']})
    observer=fullchain_app(db.work,ScryptPasswords(),scene_bindings=scene_bindings(receipt))
    origin=''
    @observer.app.get('/play/')
    def page():
        source=(root/'src_test/front/index.html').read_text(encoding='utf-8')
        source=source.replace('<body>','<body data-preview="true">').replace('value="http://127.0.0.1:5780"','value="'+origin+'"')
        source=source.replace('COC · 一份属于你的调查记录','恢复验收演示 · 内存 / 合成执行器 / 响应故障')
        source=source.replace('<div class="scene-kicker"><span>调查记录</span>','<div class="scene-kicker"><span>恢复验收演示 · 调查记录</span>')
        return HTMLResponse(source,headers={'Cache-Control':'no-store'})
    observer.app.mount('/play',StaticFiles(directory=root/'src_test/front',html=True))
    with live_app(observer) as address:
        origin=address
        print(json.dumps({'url':origin+'/play/','fixture_only':True}),flush=True)
        for line in sys.stdin:
            action=line.strip()
            if action=='stop':break
            if action=='trace':
                print(json.dumps({'response_faults':observer.replaced,
                    'command_posts':sum(m=='POST' and p.endswith('/commands') for m,p,_ in observer.requests),
                    'confirmation_posts':sum(m=='POST' and p.endswith('/confirmations') for m,p,_ in observer.requests),
                    'checks':len(db.data['checks']),'messages':len(db.data['outbox']),
                    'sanity':db.data['states'][('room-a','character','actor-a')].payload['current']['sheet']['vitals']['sanity'],
                    'provider_calls':0,'game_sql_calls':0}),flush=True)
    print(json.dumps({'owned_server_stopped':True}),flush=True)


if __name__=='__main__':main()
