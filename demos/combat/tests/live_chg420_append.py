"""One opt-in, uncompressed, append-only director trial, in an isolated process.
From repo root: python -m demos.combat.tests.live_chg420_append --live
No default service, HTTP session, prompt files or production databases are modified.
"""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import argparse
import json
import socket
import time

from demos.combat.src import app, runtime, effects
from demos.combat.src.contracts import Reminder, DemoError
from demos.combat.src.context_view import context_update, render_context
from demos.combat.src.storage import fingerprint, packed
from demos.combat.tests.live_chg402 import sources, comparable
from demos.combat.tests.live_native_api import Suite, require

OPENING = ('旧仓库里雨声震耳，中央木箱上只有一面红旗，货箱与木箱之间有条湿滑的排水沟。'
           '林岚、沈宁、周衡与另外三名参赛者进行三轮夺旗友谊赛，全员空手，争旗、接应与阻拦，点到为止。'
           '第3轮末铜钟响即终场，按那时实际持旗者所在一方判胜，无人持旗则平局。'
           '旗子交接时须由持有人放下，接手人再取起。哨音刚落，轮到林岚。')
START = '周衡，帮我看住高个子！沈宁，我喊“灯亮了”你就来接应。趁大家还没挤过来，我跳过那道湿滑的排水沟，抢到木箱边，这一轮先跳过去。'
HIDDEN = {'situations', 'situation_updates', 'success_situation', 'failure_situation'}


def schemas():
    tools = deepcopy(runtime.TOOL_SETS['action'])
    for tool in tools:
        params = tool['function']['parameters']
        for key in HIDDEN:
            params['properties'].pop(key, None)
        assert not HIDDEN.intersection(params.get('required', ()))
    return tools


def setup(state):
    state.update(title='雨夜 · 一声钟响', location='旧仓库', opening=OPENING,
                 history=[dict(role='keeper', text=OPENING)])
    for key, actor in state['actors'].items():
        actor['name'] = actor['name'].replace('拦路者', '参赛者')
        actor['weapon_ref'] = 'unarmed_' + key
        del state['weapons']['weapon_' + key]
    state['objects']['flag'] = dict(name='红旗', holder=None, revision=0)
    effects.manage(state, 'add', 'bell', Reminder(
        kind='reminder', after_rounds=3, description='第三轮已经结束，铜钟响。按当前红旗持有记录宣布结果、结束比赛。'),
        '开赛约定', 'opening')
    return state


class AppendCombat(runtime.Combat):
    """Only the model's conversation changes. Keep ordinary per-command authorization."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        original = self.engine.initial
        self.engine.initial = lambda *a, **kw: setup(original(*a, **kw))
        self.agent.profile = fingerprint([self.agent.profile, Path(__file__).read_text(encoding='utf8')])

    def context(self, state, work, *, sid=None):
        view = super().context(state, work, sid=sid)
        # Keep rules-engine effects, but never resend a separate scene ledger.
        for field in ('active_situations', 'history', 'previous_results'):
            view.pop(field, None)
        view["active_situations"] = []  # internal comparator input, never rendered
        return view

    def _work(self, state, command, *, result_event_start=None, sid=None):
        require(command.request_kind == 'action', 'trial is action-only')
        d = self.engine.decision(state)
        request = command.model_dump()
        request['message'] = command.message or {'confirm': '玩家已点击确认掷骰。'}.get(command.action, command.action)
        allowed = (d['controller']=='player' and d['kind'] in ('action','response','waiting')
                   and command.action not in ('confirm','continue','wait_round'))
        w = dict(id=uuid4().hex, receipt_ids=[command.command_id], segment=0, iteration=0, status='running',
                 request_kind='action', profile=self.agent.profile, player_request=request,
                 player_action_used=False, result_event_start=result_event_start,
                 allowed_pc_ref=d['ref'] if allowed else None)
        require(result_event_start is not None, 'result boundary')
        current = self._present_context(state,w,sid=sid)
        old = state.pop('append_session',None)
        if old is None:
            current.pop('player_request')
            current.pop('active_situations')
            fixed = {k:current.pop(k) for k in ('protocol','request_kind','rules','rule_explanations',
                                                 'weapon_types','check_names','missing_check_data')}
            text = render_context(fixed) + '\n## 场景及赛制\n' + state['opening'] + '\n'
            text += render_context(current).split('\n\n',2)[-1]
            w['messages'] = [dict(role='system',content=self.agent.prompt)]
        else:
            w['messages'] = old['messages']
            before = old['view']
            before['current_command_results'] = []
            delta = context_update(before,current)
            text = render_context(delta,update=True)
        text += '\n## 本次玩家输入\n' + request['message']
        w['messages'].append(dict(role='user',content=text))
        return w

    def _complete(self,sid,version,s,ids,*,cancel_ref=None):
        w=s.get('work')
        if w:
            # The terminal tool result is persisted too, before the next user input.
            s['append_session']=dict(messages=w['messages'],view=self.context(s,w,sid=sid))
        return super()._complete(sid,version,s,ids,cancel_ref=cancel_ref)

    def _apply_reply(self,sid,state,assistant):
        # Match Store's canonical key order before the first transmission as well.
        return super()._apply_reply(sid,state,json.loads(packed(assistant)))


def choose(state,n):
    r=state['flow']['G']['round']
    owner=state['objects']['flag']['holder']
    if state['exchange'] and not state['exchange']['response']:
        return '我选闪避，顺势让开，尽量不和对方撞在一起。'
    if n:
        return '我守在原地给队友接应，这一轮就这么做，等其他人行动。'
    if r==1:
        return START
    if r==2:
        if owner is None:
            return '我去木箱旁找那面红旗，够得着就把它拿起来。这轮就去拿旗。'
        if owner=='0':
            return '我带着旗往周衡那边靠，守住这轮。'
        return '我赶到持旗人跟前，试着用战技卡住他的去路，给队友留个接应的机会。'
    require(r==3,'do not play a fourth round')
    return '灯亮了！我留在木箱这一侧，给队友腾出地方，在这边等到钟响。'


def play(s):
    c,sid,p=s.new(scenario='squad',opening='attack',loadout='club')
    s.case.update(start=p, checkpoints=[])
    counts={}
    pauses=0
    while not p['ended']:
        state=s.state(sid)
        d=s.combat.engine.decision(state)
        r=p['round']
        require(s.count()<s.budget,'trial request budget')
        before=s.count()
        if p['paused']:
            require(pauses<2,'consecutive pauses')
            pauses+=1
            time.sleep(2)
            q,req=s.send(c,p,action='continue',work_ref=p['work_ref'])
        elif p['confirmation']:
            pauses=0
            q,req=s.confirm(c,p)
        else:
            pauses=0
            require(d['controller']=='player' and d['kind'] in ('action','response'),'unexpected decision')
            n=counts.get(r,0)
            require(n<4,'player decision repeated')
            msg=choose(state,n)
            if d['kind']=='action':
                counts[r]=n+1
            q,req=s.send(c,p,message=msg)
        now=s.state(sid)
        snap=dict(r=r,after=q['round'],start=before+1,end=s.count(),kind=d['kind'],action=req['action'],
                  rolls=len(q['rolls']),owner=now['objects']['flag']['holder'],bell=now['effects']['bell']['triggered'],
                  paused=bool(q['paused']),ended=q['ended'])
        s.case['checkpoints'].append(snap)
        s.flush()
        print('STEP',snap,flush=True)
        require(comparable(c.get('/api/state').json())==comparable(q),'receipt differs')
        p=q
    require(p['conflict_ended'] and not p['allowed'] and not p['confirmation'],'invalid end')
    s.replay(c,s.case['steps'][-1]['route'],req,p,sid)
    after=c.post('/api/action',json={'command_id':'post_end','expected_version':p['version'],'action':'pass'})
    require(after.status_code==409,'expected post-end conflict')
    s.case['post_end']=after.status_code
    s.case['final_message_count']=len(now['append_session']['messages'])
    require(snap['bell']==1 and snap['after']==4,'early finish')


def run(budget):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    with patch.object(app,'Combat',AppendCombat),patch.dict(runtime.TOOL_SETS,action=schemas()):
        for i in range(4):
            try:
                s=Suite(port,budget,task='CHG420',require_active_match=False)
                break
            except DemoError as e:
                if i==3 or e.status!=503:raise
                time.sleep(3)
        print(s.folder.name,flush=True)
        s.before=sources()
        try:
            s.run_case('append_3v3',lambda:play(s))
        finally:
            s.close()
        if not s.case['passed']:
            print(s.case['traceback'][-900:])
            raise SystemExit(1)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--budget',type=int,default=90)
    run(parser.parse_args().budget)
