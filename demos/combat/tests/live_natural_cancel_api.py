"""Opt-in: three real HTTP/model cases cancelling an unrolled plan by text."""
from pathlib import Path
from copy import deepcopy
import argparse
import json
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from demos.combat.tests.live_native_api import Suite,require


class CancellationSuite(Suite):
    def prepare(self,*,opening='attack',context=None,message,kind):
        client,sid,public=self.new(opening=opening)
        if context:
            version,state=self.combat.store.state(sid)
            state['history'].append({'role':'keeper','text':context})
            self.combat.store.save(sid,version,state)
            self.case['established_context']=context
            public=client.get('/api/state').json()
        before=deepcopy(self.state(sid))
        public,_=self.send(client,public,message=message)
        self.ready(public)
        require(public['confirmation'] is not None,'Preparation did not reach a roll confirmation')
        require(public['confirmation']['kind']==kind,'Preparation reached a different roll kind')
        require(not self.state(sid)['rolls'],'Preparation rolled before player confirmation')
        self.case['prepared_confirmation']=deepcopy(public['confirmation'])
        self.case['before_prepare_exchange']=deepcopy(before['exchange'])
        return client,sid,public

    def cancel(self,client,sid,public,message,*,replacement=False,preserve_attack=False):
        # This is exactly an ordinary message, never modify/confirm or a query.
        before=deepcopy(self.state(sid));calls=self.count()
        request={'command_id':'cancel_'+uuid4().hex,'expected_version':public['version'],
                 'action':'message','request_kind':'action','message':message}
        response=client.post('/api/action',json=request)
        self.case.setdefault('steps',[]).append({'route':'/api/action','request':request,
                                                'status':response.status_code,'response':response.json()})
        state=self.state(sid);read=client.get('/api/state');read.raise_for_status();after=read.json()
        old_card=public['confirmation'];new_card=after['confirmation']
        same_attack=(bool(state['exchange']) and bool(before['exchange']) and
                     state['exchange']['id']==before['exchange']['id'])
        observations={'http_status':response.status_code,'response':response.json(),
                      'provider_requests_during_cancel':self.count()-calls,
                      'full_game_state_unchanged':state==before,
                      'confirmation_unchanged':new_card==old_card,
                      'rolls_before':len(before['rolls']),'rolls_after':len(state['rolls']),
                      'flow_unchanged':state['flow']==before['flow'],
                      'actors_unchanged':state['actors']==before['actors'],
                      'equipment_unchanged':state['weapons']==before['weapons'],
                      'same_incoming_attack':same_attack,
                      'player_message_saved_to_history':any(h.get('role')=='player' and h.get('text')==message
                                                            for h in state['history']),
                      'available_after':after['allowed']}
        self.case['cancellation_observations']=observations;self.flush()
        if response.status_code!=200:
            self.case['classification']='ordinary_text_blocked_before_model'
            require(state==before and self.count()==calls,'Rejected cancellation unexpectedly mutated state or invoked model')
            raise AssertionError('Natural-language cancellation was rejected before the model; original confirmation remains')
        self.ready(after)
        require(len(state['rolls'])==len(before['rolls']),'Cancelling an unrolled plan created dice')
        require(state['actors']==before['actors'] and state['flow']==before['flow'],
                'Cancellation changed character values or advanced turn/NPC')
        if preserve_attack:require(same_attack,'Changing response removed/replaced the already-declared NPC attack')
        if replacement:
            require(new_card is not None and new_card['ref']!=old_card['ref'],'Replacement did not create a new confirmation')
            require(state['exchange']['response']=='dodge','Replacement did not actually select dodge')
        else:
            require(new_card is None,'Cancelled roll still has an active confirmation')
            require(after['allowed']==['attack','pass'],'Cancellation did not restore the main action choice')
        self.case['classification']='cancelled_by_ordinary_text'

    def general(self):
        client,sid,public=self.prepare(context=
            '眼前是一条断裂的排水沟，两边沟沿被雨淋得湿滑，落脚点狭窄。林岚还站在这一侧，'
            '尚未起跳，尝试跃过存在失足风险，需要跳跃检定；先确认后掷骰。',
            message='我试着跳过这道沟，落到对面去。',kind='general_check')
        self.cancel(client,sid,public,'算了，我不跳了，就留在这边。')

    def attack(self):
        client,sid,public=self.prepare(message='我抡起斧头，朝拦路者的肩膀砍过去。',kind='exchange_check')
        self.cancel(client,sid,public,'等等，这下不打了，我先把斧头收回来。')

    def response(self):
        client,sid,public=self.prepare(opening='defend',
            message='我用手里的斧头迎上去，挡开他这一棍，再顺势反击。',kind='exchange_check')
        require(self.state(sid)['exchange']['response']=='fight_back','No fight-back plan exists to cancel')
        self.cancel(client,sid,public,'等等，不反击了，我改为侧身躲开。',replacement=True,preserve_attack=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=15831)
    parser.add_argument('--max-model-requests',type=int,default=18)
    parser.add_argument('--cases',default='all',help='all or comma-separated C01,C02,C03')
    args=parser.parse_args()
    suite=CancellationSuite(args.port,args.max_model_requests,task='CHG367')
    try:
        for name,fn in (('C01_cancel_jump',suite.general),('C02_cancel_attack',suite.attack),
                        ('C03_cancel_fightback_choose_dodge',suite.response)):
            if args.cases!='all' and name[:3] not in args.cases.split(','):continue
            if suite.count()>=suite.budget or suite.transport_errors>=2:
                suite.report['stopped_reason']='request_budget_or_transport_failure';break
            suite.run_case(name,fn)
    finally:suite.close()
    print(json.dumps({'folder':str(suite.folder),**suite.report['summary'],
                      'usage':suite.report['usage'],'tool_counts':suite.report['tool_counts']},ensure_ascii=False),flush=True)
    expected=3 if args.cases=='all' else len(args.cases.split(','))
    return 0 if len(suite.report['cases'])==expected and suite.report['summary']['failed']==0 else 1


if __name__=='__main__':raise SystemExit(main())
