"""Connection recovery, request-send boundary, budgets and both thinking modes."""
from contextvars import Context
from contextlib import ExitStack
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from evals.progress_alignment.runner import CallBudget
from evals.vertical_slice.runner import CapturedModel
from src_test.config.settings import ModelSettings
from src_test.domain.game.director import DirectorModelError
from src_test.infrastructure.llm import connection_retry
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from tests.model_transport_fixtures import wire_client,native_reply


def settings(mode='provider_default'):
    return ModelSettings(model='test-wire',api_key='test-secret',base_url='https://test.invalid/v1',
        temperature=0.2,timeout_seconds=10,thinking_mode=mode)


class ModelConnectionRetryTests(unittest.TestCase):
    def test_real_HTTP_stack_two_TLS_failures_send_only_one_request_in_both_modes(self):
        for mode in ('provider_default','disabled'):
            client,backend=wire_client(['tls_eof','tls_eof',native_reply({'content':'{}'})])
            with client,patch.object(connection_retry,'sleep') as sleep:
                model=CompatibleDirectorModel(settings(mode),client=client)
                result=model.respond([{'role':'user','content':'JSON'}],())
            self.assertEqual(result.content,'{}')
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[0.25,0.5])
            self.assertEqual(len(backend.connections),3)
            self.assertTrue(all(c['timeout']<=5 for c in backend.connections))
            self.assertTrue(all(not s.writes and s.closed for s in backend.streams[:2]))
            wire=b''.join(backend.streams[-1].writes)
            self.assertEqual(wire.count(b'POST /v1/chat/completions'),1)
            payload=json.loads(wire.split(b'\r\n\r\n',1)[1])
            self.assertEqual(payload['messages'],[{'role':'user','content':'JSON'}])
            self.assertEqual(payload.get('thinking'),{'type':'disabled'} if mode=='disabled' else None)
            self.assertEqual(model.last_transport_diagnostics['connection_retries'],2)

    def test_TCP_and_connect_timeout_are_recovered_before_any_send(self):
        for failure in ('tcp_error','connect_timeout'):
            client,backend=wire_client([failure,native_reply({'content':'{}'})])
            with client,patch.object(connection_retry,'sleep'):
                model=CompatibleDirectorModel(settings(),client=client)
                self.assertEqual(model.respond([],()).content,'{}')
            self.assertEqual(len(backend.connections),2)
            self.assertEqual(len(backend.streams),1)
            self.assertEqual(model.last_transport_diagnostics['transport_attempts'],2)

    def test_three_failed_connections_stop_with_private_diagnostics_only(self):
        client,backend=wire_client(['tls_eof']*3)
        with client,patch.object(connection_retry,'sleep'):
            model=CompatibleDirectorModel(settings(),client=client)
            with self.assertRaises(DirectorModelError) as caught:model.respond([],())
        error=caught.exception
        self.assertEqual(error.code,'provider_connection_failed')
        self.assertEqual(error.diagnostics['transport_attempts'],3)
        self.assertEqual(error.diagnostics['transport_cause'],'ssl_eof')
        self.assertEqual(error.diagnostics['retry_stop'],'attempt_limit')
        self.assertEqual(error.diagnostics['request_send_state'],'not_started')
        self.assertFalse(any(stream.writes for stream in backend.streams))
        self.assertNotIn('PRIVATE',json.dumps(error.diagnostics)+str(error))
        self.assertNotIn('test-secret',json.dumps(error.diagnostics))

    def test_certificate_protocol_and_permanent_DNS_errors_do_not_retry(self):
        for kind,cause in (('certificate','certificate'),('ssl_protocol','ssl_protocol'),('dns_permanent','dns_permanent')):
            client,backend=wire_client([kind])
            with client,patch.object(connection_retry,'sleep') as sleep:
                with self.assertRaises(DirectorModelError) as caught:
                    CompatibleDirectorModel(settings(),client=client).respond([],())
                sleep.assert_not_called()
            self.assertEqual(len(backend.connections),1)
            self.assertEqual(caught.exception.diagnostics['transport_cause'],cause)
            self.assertEqual(caught.exception.diagnostics['retry_stop'],'permanent_error')

    def test_read_and_write_failures_after_send_are_not_replayed(self):
        for kind,code in (('read_timeout','provider_timeout'),('write_error','provider_connection_failed')):
            client,backend=wire_client([kind])
            with client,patch.object(connection_retry,'sleep') as sleep:
                with self.assertRaises(DirectorModelError) as caught:
                    CompatibleDirectorModel(settings(),client=client).respond([],())
                sleep.assert_not_called()
            self.assertEqual(len(backend.connections),1)
            self.assertEqual(caught.exception.code,code)
            self.assertEqual(caught.exception.diagnostics['request_send_state'],'started')

    def test_unknown_transport_or_mislabeled_connect_after_send_is_not_replayed(self):
        for signal in (False,True):
            requests=[]
            def receive(request):
                requests.append(request)
                if signal:
                    request.extensions['trace']('http11.send_request_headers.started',{})
                    request.extensions['trace']('connection.start_tls.failed',{})
                raise httpx.ConnectError('PRIVATE',request=request)
            with httpx.Client(transport=httpx.MockTransport(receive)) as client:
                with self.assertRaises(DirectorModelError) as caught:
                    CompatibleDirectorModel(settings(),client=client).respond([],())
            self.assertEqual(len(requests),1)
            self.assertEqual(caught.exception.diagnostics['request_send_state'],'started' if signal else 'unknown')

    def test_shared_retry_window_reduces_timeout_and_stops_without_reset(self):
        now=[0.0]
        def elapsed(attempt):now[0]+=0.1 if attempt==1 else 0.2
        client,backend=wire_client(['tls_eof','tls_eof'],on_connect=elapsed)
        with client,patch.object(connection_retry,'monotonic',side_effect=lambda:now[0]),\
                patch.object(connection_retry,'sleep',side_effect=lambda delay:now.__setitem__(0,now[0]+delay)):
            with self.assertRaises(DirectorModelError) as caught:
                CompatibleDirectorModel(replace(settings(),timeout_seconds=1),client=client).respond([],())
        self.assertEqual(len(backend.connections),2)
        self.assertAlmostEqual(backend.connections[1]['timeout'],0.65)
        self.assertEqual(caught.exception.diagnostics['retry_stop'],'window_exhausted')

    def test_precharge_and_capture_count_one_logical_call_despite_handshake_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder);budget=CallBudget(1,directory/'reservations.jsonl')
            client,backend=wire_client(['tls_eof',native_reply({'content':'{}'})])
            actual=CompatibleDirectorModel(settings(),client=client)
            with client,patch('evals.vertical_slice.runner.CompatibleDirectorModel',return_value=actual),\
                    patch.object(connection_retry,'sleep'):
                model=CapturedModel(settings(),'director','sample',directory,budget)
                model.respond([],())
                with self.assertRaises(DirectorModelError):model.respond([],())
            record=json.loads((directory/'sample_director.json').read_text(encoding='utf-8'))
            self.assertEqual((budget.reserved,len(model.calls),len(backend.connections)),(1,1,2))
            self.assertEqual(record['calls'][0]['transport_diagnostics']['connection_retries'],1)
            self.assertNotIn('test-secret',json.dumps(record))

    def test_transport_diagnostics_are_context_local_and_cannot_export_arbitrary_values(self):
        with httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json=native_reply({'content':'{}'})))) as client:
            model=CompatibleDirectorModel(settings(),client=client)
            def call():
                model.respond([],());return model.last_transport_diagnostics
            self.assertEqual(Context().run(call)['transport_attempts'],1)
            self.assertEqual(model.last_transport_diagnostics,{})
        error=DirectorModelError(diagnostics={'transport_phase':'PRIVATE','transport_attempts':999,
            'request_send_state':'PRIVATE','Authorization':'PRIVATE','url':'PRIVATE'})
        self.assertEqual(error.diagnostics,{})

    def test_default_client_preserves_explicit_proxy_environment_selection(self):
        response=httpx.Response(200,json=native_reply({'content':'{}'}),
            request=httpx.Request('POST','https://test.invalid/v1/chat/completions'))
        with patch.dict(os.environ,{'HTTPS_PROXY':'http://127.0.0.1:12999','NO_PROXY':''}),\
                patch('src_test.infrastructure.llm.director_model.post_with_connection_retry',return_value=response):
            model=CompatibleDirectorModel(settings())
            try:
                model.respond([],())
                selected=model._client._transport_for_url(httpx.URL('https://test.invalid'))
                self.assertEqual(selected._pool._proxy_url.host,b'127.0.0.1')
                self.assertEqual(selected._pool._proxy_url.port,12999)
            finally:model._client.close()

    def test_three_turn_Harness_does_not_repeat_tools_settlements_or_messages_in_both_modes(self):
        from evals.investigation_orders.runner import registry,run_journey
        from tests.fakes_runtime import MemoryDatabase
        from tests.test_game_entry import settings as runtime_settings
        from tests.vertical_fixtures import models_for_journey
        for mode in ('provider_default','disabled'):
            database=MemoryDatabase();delegates=[];backends=[]
            selected=replace(runtime_settings(),narration_render_mode='approved_source')
            with ExitStack() as stack,patch.object(connection_retry,'sleep'):
                def build(fixture,case):
                    scripts=models_for_journey(fixture,{'steps':case['actions']},database=database)
                    models=[]
                    for script in scripts[:2]:
                        def response(packet,delegate=script):
                            return native_reply(delegate.respond(packet['messages'],packet.get('tools',())).model_dump(mode='json'))
                        outcomes=[item for _ in script.replies for item in ('tls_eof',response)]
                        client,backend=wire_client(outcomes);stack.enter_context(client)
                        backends.append(backend);delegates.append(script)
                        models.append(CompatibleDirectorModel(settings(mode),client=client))
                    return (*models,*scripts[2:])
                result=run_journey(database.work,selected,registry()['trajectories'][0],build,director_semantic_version=4)
            self.assertEqual(len(result['steps']),3)
            self.assertTrue(all(s['settlement_count']==1 and s['test_client_consumed']==1 and
                s['publication_status']=='succeeded' for s in result['steps']))
            self.assertEqual([d.calls for d in delegates],[6,3])
            self.assertEqual([len(b.connections) for b in backends],[12,6])
            self.assertEqual(len(database.data['outbox']),3)
            receipts=[e for e in database.data['events'].values() if e.payload.get('record_type')=='settlement_receipt']
            self.assertEqual(len(receipts),3)

    def test_confirmed_resource_cost_is_applied_once_despite_each_reply_reconnecting(self):
        from src_test.service.harness.director_actions import DirectorActions
        from src_test.service.harness.director_runner import DirectorRunner
        from src_test.service.harness.director_settlement import DirectorSettlement
        from src_test.service.job_service import JobExecution,JobService
        from src_test.service.turn_service import TurnService
        from src_test.domain.game.turns import ConfirmationReply
        from tests.director_fixtures import ScriptedDirectorModel,seed_director
        from tests.fakes_runtime import MemoryDatabase
        from tests.settlement_fixtures import TestReviewer
        from tests.test_director_actions import call,calculation,final
        for mode in ('provider_default','disabled'):
            database=MemoryDatabase()
            _,player,_,execution=seed_director(database)
            args=calculation('spend',{'kind':'magic_spend','points':2})
            script=ScriptedDirectorModel([call('request_check_confirmation',args),call('calculate_check',args,'calc'),
                call('propose_settlement',{},'stage'),final()],database=database)
            def response(packet):
                return native_reply(script.respond(packet['messages'],packet.get('tools',())).model_dump(mode='json'))
            client,backend=wire_client([item for _ in script.replies for item in ('tls_eof',response)])
            with client,patch.object(connection_retry,'sleep'):
                model=CompatibleDirectorModel(settings(mode),client=client)
                director=DirectorRunner(database.work,model,actions=DirectorActions(database.work))
                paused=director.run(execution)
                self.assertEqual(paused.status,'waiting_input')
                with database.work() as work:
                    request=work.turns.get('room-a',paused.turn_id).pending_request_id
                TurnService(database.work).respond(player,'room-a',paused.turn_id,
                    ConfirmationReply(request_id=request,expected_state_version=2,decision='confirm'))
                jobs=JobService(database.work)
                execution=JobExecution(jobs,jobs.claim('room-a',execution.claim.job_id,worker_id='retry-cost-test',ttl_seconds=900))
                result=director.run(execution)
            self.assertEqual((result.status,result.reserved_calls,script.calls,len(backend.connections)),('draft_ready',4,4,8))
            reviewer=TestReviewer(database)
            submit=DirectorSettlement(database.work,reviewer=reviewer)
            self.assertEqual(submit.submit(execution),submit.submit(execution))
            self.assertEqual(reviewer.calls,1)
            with database.work() as work:
                current=work.states.get('room-a','character','actor-a').payload['current']
                self.assertEqual(current['sheet']['vitals']['magic_points'],6)
                checks=work.checks.for_turn('room-a',result.turn_id)
                self.assertEqual(len(checks),1)
                self.assertIsNotNone(checks[0].applied_state_version)
