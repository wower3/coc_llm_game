"""Real button-equivalent HTTP cancellation of saved, real-model plans."""
from pathlib import Path
from copy import deepcopy
import argparse
import json
import sqlite3
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from demos.combat.tests.live_native_api import Suite,require

SOURCES=(
    ('C01_cancel_jump','CHG367_api_20261211T023845Z_e6d99a','C01_cancel_jump','general_check',False),
    ('C02_cancel_attack','CHG367_api_20261211T023954Z_88fcdc','C02_cancel_attack','exchange_check',False),
    ('C03_cancel_fightback','CHG367_api_20261211T023954Z_88fcdc','C03_cancel_fightback_choose_dodge','exchange_check',True),
)


class ButtonCancellationSuite(Suite):
    def saved_fixture(self,folder,case_name,kind):
        folder=ROOT/'demos/combat/results/local'/folder
        report=json.loads((folder/'summary.json').read_text(encoding='utf-8'))
        case=next(c for c in report['cases'] if c['name']==case_name)
        with sqlite3.connect((folder/'api.sqlite3').resolve().as_uri()+'?mode=ro',uri=True) as db:
            row=db.execute('SELECT payload FROM sessions WHERE id=?',(case['sessions'][0],)).fetchone()
        state=json.loads(row[0])
        require(state['work'] is None,'Saved fixture still has unfinished model work')
        require(state['profile']==self.combat.agent.profile,'Saved fixture profile differs from current code')
        require(not state['rolls'],'Saved fixture already rolled')
        client,sid,public=self.new()
        version,_=self.combat.store.state(sid)
        self.combat.store.save(sid,version,state)
        public=client.get('/api/state').json()
        require(public['confirmation'] and public['confirmation']['kind']==kind and public['confirmation']['modifiable'],
                'Saved fixture does not have the expected cancellable confirmation')
        self.case['source']={'folder':str(folder.relative_to(ROOT)),'case':case_name,
                             'original_player_input':case['steps'][0]['request']['message'],
                             'source_model_requests':case['provider_requests']}
        self.case['original_card']=deepcopy(public['confirmation'])
        return client,sid,public

    def expected_rejection(self,client,sid,public,action,**fields):
        before=deepcopy(self.state(sid));calls=self.count()
        body={'command_id':'guard_'+uuid4().hex,'expected_version':public['version'],'action':action,**fields}
        response=client.post('/api/'+action,json=body)
        self.case.setdefault('steps',[]).append({'route':'/api/'+action,'request':body,
                                                'status':response.status_code,'response':response.json()})
        require(response.status_code==409,'Old/duplicate operation was not rejected')
        require(self.state(sid)==before and self.count()==calls,'Rejected operation changed game state or called model')

    def button_case(self,folder,case_name,kind,preserve_attack):
        client,sid,public=self.saved_fixture(folder,case_name,kind)
        before=deepcopy(self.state(sid));calls=self.count();old_card=public['confirmation']['ref']
        # page.mjs click handler calls send({action:'modify'}). send supplies
        # message='', request_kind='action', command_id and expected_version.
        public,request=self.send(client,public,action='modify',message='',request_kind='action')
        self.ready(public);after=self.state(sid)
        require(public['confirmation'] is None and not after['steps'],'Cancel did not remove confirmation/plan')
        require(after['rolls']==before['rolls']==[],'Cancel generated or altered dice')
        require(after['actors']==before['actors'] and after['weapons']==before['weapons'] and after['objects']==before['objects'],
                'Cancel changed character values, equipment or objects')
        require(after['flow']['G']['round']==before['flow']['G']['round'],'Cancel advanced combat round')
        for field in ('turn','currentPlayer'):
            require(after['flow']['ctx'][field]==before['flow']['ctx'][field],'Cancel advanced turn/current player')
        if preserve_attack:
            require(before['exchange']['attacker']!='0' and after['exchange']['id']==before['exchange']['id'],
                    'Cancelling response erased/replaced NPC incoming attack')
            require(after['exchange']['response'] is None and after['exchange']['defense_weapon'] is None,
                    'Old response/weapon plan is still active')
            require(public['allowed']==['dodge','fight_back'],'Response cancellation did not restore response choices')
        else:
            require(after['exchange'] is None,'Cancelled own attack remains active')
            require(public['allowed']==['attack','pass'],'Cancel did not restore player main action')
        require(self.count()==calls==0 and public['model_calls']==0,'Button cancellation unexpectedly called a model')
        self.case['cancellation_observations']={'confirmation_removed':True,'roll_count':0,
            'character_and_equipment_unchanged':True,'round_turn_current_player_unchanged':True,
            'original_NPC_attack_preserved':preserve_attack,'available_after':public['allowed'],
            'provider_requests_during_cancel':0,'reply':after['history'][-1]['text']}
        self.replay(client,'/api/modify',request,public,sid)
        self.case['exact_cancel_replay_unchanged']=True
        self.expected_rejection(client,sid,public,'modify',message='')
        self.case['new_duplicate_cancel_rejected']=True
        self.expected_rejection(client,sid,public,'confirm',confirmation_ref=old_card)
        self.case['old_confirmation_rejected']=True


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=15831)
    args=parser.parse_args()
    # Every source plan was made by the actual model in CHG367. Button cancel
    # is deterministic and must not invoke the model, so no new request budget.
    suite=ButtonCancellationSuite(args.port,0,task='CHG368')
    try:
        for name,folder,case,kind,preserve in SOURCES:
            suite.run_case(name,lambda f=folder,c=case,k=kind,p=preserve:suite.button_case(f,c,k,p))
    finally:suite.close()
    print(json.dumps({'folder':str(suite.folder),**suite.report['summary'],
                      'tool_counts':suite.report['tool_counts'],'usage':suite.report['usage']},ensure_ascii=False),flush=True)
    return 0 if len(suite.report['cases'])==3 and suite.report['summary']['failed']==0 else 1


if __name__=='__main__':raise SystemExit(main())
