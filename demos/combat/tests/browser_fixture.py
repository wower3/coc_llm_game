"""Test-only loopback UI fixture. Real catalogue/state/flow, deterministic model."""
import argparse
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from demos.combat.tests.text_input import read_messages
import uvicorn
from demos.combat.src.app import create_app
from demos.combat.src.runtime import Agent
from demos.combat.src import weapons
from demos.combat.tests.test_questions import QuestionModel
from demos.combat.tests.test_squad import EquipmentModel
from demos.combat.tests.test_tactics import note,check
import json

class BrowserEquipmentModel(EquipmentModel):
    def respond(self,messages,tools):
        context=read_messages(messages)
        if context['request_kind']=='action' and context['pending_decision']['kind']=='action' and context['pending_decision']['controller']=='player':
            text=context['player_request']['message']
            command=context['player_request']['command_id']
            if getattr(self,'handled_command',None)==command:return super().respond(messages,tools)
            self.handled_command=command
            own=context['actors']['0']['equipment']
            if text=='拾取小刀' and '小刀' not in [own['current'],*own['held']]:
                self.actions=[{'action_type':'acquire_item','actor_ref':'0','name':'小刀','weapon_type':'weapon_014','reason':'test-only adjacent pickup'}]
            if text=='换回原武器' and own['held']:
                self.actions=[{'action_type':'equip_weapon','actor_ref':'0','weapon_name':own['held'][0],'reason':'test-only held weapon switch'}]
            if text=='测试掩护' and not context['player_action_used']:
                self.actions=[{'action_type':'narrative_action','actor_ref':'0','description':'周衡接住正面威胁，林岚退到身后。',
                    'uses_action':False,'situation':note()}]
            if text=='测试跳跃' and not context['player_action_used']:
                self.actions=[check()]
        return super().respond(messages,tools)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,required=True);parser.add_argument('--database',type=Path,required=True)
    args=parser.parse_args();catalogue=weapons.mysql_catalogue()
    app=create_app(args.database,catalogue=catalogue,agent_factory=lambda store:Agent(store,model=BrowserEquipmentModel(),catalogue=catalogue))
    uvicorn.run(app,host='127.0.0.1',port=args.port)
