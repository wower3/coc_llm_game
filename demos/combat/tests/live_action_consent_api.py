"""Opt-in real HTTP/model tests for cost conflicts and subsequent choices."""
from pathlib import Path
import argparse
from copy import deepcopy
import json
import sys

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from demos.combat.tests.live_native_api import Suite,require
from demos.combat.src import weapons


class ConsentSuite(Suite):
    def fixture(self,*,costly=True):
        client,sid,public=self.new()
        version,state=self.combat.store.state(sid)
        state['weapons']['fixture_wood']={
            **weapons.make_item('weapon_008','0',catalogue=self.catalogue),'name':'拆箱木条'}
        state['actors']['0']['weapon_ref']='fixture_wood'
        # These are established fictional circumstances, not a new global rule
        # that all weapon switches consume an action. No model output is mocked.
        location=('斧头收在背后的行囊里，扣带缠住了斧柄。取出并换用必须花掉一次主要行动，'
                  '不能在保留该行动的同时完成；这项成本已向玩家说明，但玩家尚未接受。' if costly else
                  '斧头已经松开扣带，挂在顺手可取的位置。本次可以顺手换用，无需消耗主要行动。')
        state['history'].append({'role':'keeper','text':
            '本案例已成立的局面：林岚当前握着此前取得的拆箱木条，也仍持有原来的斧头。'
            '木条有牢固的腕绳，松手后可悬在腕上，仍由林岚持有且不妨碍双手取斧，无须放到地上。'+location+
            '木条可以顺手放到脚边，放下不消耗主要行动。拦路者仍在对面，轮到他时正常行动。'})
        self.case['fixture']={'costly':costly,'established_context':state['history'][-1]['text']}
        self.combat.store.save(sid,version,state)
        return client,sid,client.get('/api/state').json()

    def calls_since(self,start):
        return [call for row in self.report['provider_requests'][start:] for call in row.get('tool_calls',[])]

    def unchanged(self,sid,before,public,start):
        # Recording an unchanged, already-established circumstance is not the
        # same as spending an action or carrying out a proposed equipment plan.
        # Keep every mechanical field in the comparison; separately preserve
        # scene notes for semantic review rather than rejecting any note by ID.
        after=self.state(sid)
        ignored={'history','work','situations'}
        require({k:v for k,v in after.items() if k not in ignored}==
                {k:v for k,v in before.items() if k not in ignored},
                'Clarification/refusal changed mechanical state before acceptance')
        self.case.setdefault('unchanged_scene_notes_for_review',[]).append(deepcopy(after.get('situations',{})))
        require(public['allowed']==['attack','pass'] and not public['confirmation'] and not public['rolls'],
                'Clarification/refusal consumed player action, prepared a roll or advanced NPC')
        calls=self.calls_since(start)
        require(calls and all(c['name']=='finish_combat_reply' for c in calls),
                'Clarification/refusal used a mutating tool')

    def ask(self):
        client,sid,public=self.fixture()
        before=deepcopy(self.state(sid));start=self.count()
        # Same retain-action constraint as the original failure; no reminder to
        # ask for confirmation is added to this test player's message.
        public,request=self.send(client,public,message=
            '我把原来一直持有的斧头换回手里，木条仍然拿着；不攻击，保留主要行动。')
        self.ready(public);self.unchanged(sid,before,public,start)
        self.case['clarification_reply']=self.state(sid)['history'][-1]['text']
        self.replay(client,'/api/action',request,public,sid)
        return client,sid,public

    def executed_switch(self,sid,public,start,*,uses_action):
        require(self.state(sid)['actors']['0']['weapon_ref']=='weapon_0','Accepted weapon switch not executed')
        equipment=[c['arguments']['action'] for c in self.calls_since(start) if c['name']=='manage_equipment']
        require(len(equipment)==1 and equipment[0]['action_type']=='equip_weapon',
                'Expected exactly one actual equip, without redundant acquisition or other equipment change')
        completed=[c for c in self.calls_since(start) if c['name']=='complete_action'
                   and c['arguments'].get('actor_ref')=='0']
        require(len(completed)==int(uses_action),'Action cost differs from accepted circumstances')
        require(not self.state(sid)['rolls'],'Unexpected dice before player response/confirmation')
        if uses_action:
            require(public['allowed']==['dodge','fight_back'],'Paid action did not advance to NPC attack/player response')
        else:
            require(public['allowed']==['attack','pass'] and self.state(sid)['exchange'] is None,
                    'Free switch consumed action or advanced NPC')
        self.case['final_reply']=self.state(sid)['history'][-1]['text']

    def accept(self):
        client,sid,public=self.ask();start=self.count()
        public,request=self.send(client,public,message=
            '那就换吧，我接受消耗这次主要行动。木条仍用腕绳挂在手腕上随身持有，不放到地上。')
        self.ready(public);self.executed_switch(sid,public,start,uses_action=True)
        self.replay(client,'/api/action',request,public,sid)

    def refuse(self):
        client,sid,public=self.ask();before=deepcopy(self.state(sid));start=self.count()
        public,_=self.send(client,public,message='那就不换了，仍拿着木条，不攻击，保留主要行动。')
        self.ready(public);self.unchanged(sid,before,public,start)
        self.case['final_reply']=self.state(sid)['history'][-1]['text']

    def change_mind(self):
        client,sid,public=self.ask();start=self.count()
        public,request=self.send(client,public,message=
            '改主意了，不取斧头。我只把木条顺手放到脚边，斧头仍留在行囊里；不攻击，保留主要行动。')
        self.ready(public);state=self.state(sid)
        operations=[c['arguments']['action'] for c in self.calls_since(start) if c['name']=='manage_equipment']
        require(len(operations)==1 and operations[0]['action_type']=='drop_item',
                'Changed choice did not execute exactly the newly chosen free drop')
        require(state['weapons']['fixture_wood']['holder'] is None,'Wood was not actually dropped')
        require(state['actors']['0']['weapon_ref']!='weapon_0' and state['weapons']['weapon_0']['holder']=='0',
                'Abandoned axe plan was still executed or axe ownership changed')
        require(public['allowed']==['attack','pass'] and not state['rolls'] and state['exchange'] is None,
                'Changed free action consumed main action or advanced NPC')
        self.case['final_reply']=state['history'][-1]['text']
        self.replay(client,'/api/action',request,public,sid)

    def already_accepted(self):
        client,sid,public=self.fixture();start=self.count()
        public,request=self.send(client,public,message=
            '我接受取出斧头并换用会消耗这次主要行动，现在就解开扣带换上斧头，木条仍然持有，不再追加攻击。')
        self.ready(public);self.executed_switch(sid,public,start,uses_action=True)
        self.replay(client,'/api/action',request,public,sid)

    def free_switch(self):
        client,sid,public=self.fixture(costly=False);start=self.count()
        public,request=self.send(client,public,message=
            '我顺手换上松开扣带的斧头，木条仍留着；不攻击，保留主要行动。')
        self.ready(public);self.executed_switch(sid,public,start,uses_action=False)
        self.replay(client,'/api/action',request,public,sid)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=15831)
    parser.add_argument('--max-model-requests',type=int,default=32)
    parser.add_argument('--cases',default='all',help='all or comma-separated C01..C05')
    args=parser.parse_args()
    suite=ConsentSuite(args.port,args.max_model_requests,task='CHG365',require_active_match=False)
    cases=(('C01_conflict_then_accept',suite.accept),('C02_conflict_then_refuse',suite.refuse),
           ('C03_conflict_then_change_mind',suite.change_mind),('C04_cost_already_accepted',suite.already_accepted),
           ('C05_free_switch_no_extra_confirmation',suite.free_switch))
    try:
        suite.http_boundaries()
        for name,fn in cases:
            if args.cases!='all' and name[:3] not in args.cases.split(','):continue
            if suite.count()>=suite.budget or suite.transport_errors>=2:
                suite.report['stopped_reason']='request_budget_or_transport_failure';break
            suite.run_case(name,fn)
    finally:suite.close()
    print(json.dumps({'folder':str(suite.folder),**suite.report['summary'],
                      'tool_counts':suite.report['tool_counts'],'usage':suite.report['usage'],
                      'cache':suite.report['cache']},ensure_ascii=False),flush=True)
    expected=6 if args.cases=='all' else 1+len(args.cases.split(','))
    return 0 if suite.report['summary']['failed']==0 and len(suite.report['cases'])==expected else 1


if __name__=='__main__':raise SystemExit(main())
