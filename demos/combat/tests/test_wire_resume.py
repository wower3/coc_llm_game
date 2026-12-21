"""Real HTTP serialization after a persisted tool-free assistant response."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
import httpx
from src_test.config.settings import ModelSettings
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from demos.combat.src.contracts import Command
from demos.combat.src.runtime import Agent,Combat
from demos.combat.src.storage import Store
from demos.combat.src import weapons


class WireResumeTests(unittest.TestCase):
    def test_plain_assistant_then_failure_restart_continue_uses_valid_wire_and_preserves_state(self):
        for kind in ('action','question'):
            with self.subTest(kind=kind),tempfile.TemporaryDirectory() as folder:
                settings=ModelSettings(model='test-model',api_key='test-only-key',base_url='https://test.invalid/v1',temperature=0.2,timeout_seconds=360,json_mode=False,max_output_tokens=32768)
                packets=[]
                def receive(request):
                    packet=json.loads(request.content);packets.append(packet)
                    if any(m.get('role')=='assistant' and m.get('tool_calls')==[] for m in packet['messages']):
                        return httpx.Response(400,json={'error':{'message':'empty tool_calls is invalid'}})
                    if len(packets)==1:
                        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'I need to use the reply tool.'}}]})
                    if len(packets)==2:return httpx.Response(503,json={'error':{'message':'explicit test outage'}})
                    args={'reply':'已保留当前选择，请继续决定。'}
                    return httpx.Response(200,json={'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':'','tool_calls':[{'id':'finish','type':'function','function':{'name':'finish_combat_reply','arguments':json.dumps(args,ensure_ascii=False)}}]}}]})
                with httpx.Client(transport=httpx.MockTransport(receive)) as client:
                    store=Store(Path(folder)/'resume.sqlite3');catalogue=weapons._catalogue()
                    def game():return Combat(Store(store.path),agent=Agent(store,model=CompatibleDirectorModel(settings,client=client),catalogue=catalogue))
                    combat=game();sid,_=combat.new('model','attack','squad');before=store.state(sid)[1]
                    original=Command(command_id='start',expected_version=0,action='message',request_kind=kind,message='只解释当前待办，不采取行动。')
                    paused=combat.submit(sid,original);self.assertTrue(paused['paused']);saved=store.state(sid)[1]
                    empty=next(m for m in saved['work']['messages'] if m['role']=='assistant')
                    self.assertEqual(empty['tool_calls'],[])
                    restored=game();self.assertEqual(restored.agent.profile,combat.agent.profile)
                    command=Command(command_id='resume',expected_version=paused['version'],action='continue',work_ref=saved['work']['id'])
                    public=restored.submit(sid,command);after=store.state(sid)[1]
                    self.assertFalse(public['paused']);self.assertEqual(public['model_calls'],3)
                    self.assertEqual(restored._combat_fingerprint(before),restored._combat_fingerprint(after))
                    self.assertEqual(public['rolls'],[]);self.assertEqual(restored.submit(sid,command),public)
                    self.assertEqual(restored.submit(sid,original),public)
                    self.assertEqual(len(packets),3)
                    self.assertEqual([t['function']['name'] for t in packets[-1]['tools']],['finish_combat_reply'] if kind=='question' else list(__import__('demos.combat.src.contracts',fromlist=['MODELS']).MODELS))
                    self.assertNotIn('tool_calls',next(m for m in packets[-1]['messages'] if m['role']=='assistant'))
                    self.assertEqual(empty['tool_calls'],[])
