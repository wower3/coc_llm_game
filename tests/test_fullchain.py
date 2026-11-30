import json
from pathlib import Path
import shutil
import subprocess
import unittest
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.job_service import job_id
from tests.dossier_fixtures import dossier_fixture
from tests.fullchain_support import fullchain_app,live_app
from tests.presentation_fixtures import scene_bindings


def node_client(config):
    result=subprocess.run([shutil.which('node'),'tests/js/fullchain_client.mjs'],input=json.dumps(config),
        capture_output=True,text=True,encoding='utf-8',cwd=Path(__file__).resolve().parents[1],timeout=config.get('process_timeout_seconds',40))
    if result.returncode:
        error=AssertionError(result.stdout+result.stderr)
        for line in result.stderr.splitlines():
            if line.startswith('D006_DIAGNOSTIC '):
                error.safe_diagnostics=json.loads(line.removeprefix('D006_DIAGNOSTIC '))
        raise error
    return json.loads(result.stdout)


class FullchainTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node required for fullchain native fetch')
    def test_command_confirmation_loss_reconstruction_and_server_restart(self):
        self.exercise()

    @unittest.skipUnless(shutil.which('node'),'Node required for asynchronous fullchain')
    def test_async_http_acceptance_and_worker_recovery_preserve_one_settlement(self):
        self.exercise(asynchronous=True)

    def exercise(self,asynchronous=False):
        db,_,player,_,receipt=dossier_fixture(include_other=False,render=True)
        passwords=ScryptPasswords();row=db.data['accounts'][player.user_id]
        db.data['accounts'][player.user_id]=row.model_copy(update={'password_hash':passwords.hash('fullchain-test-only')})
        observer=fullchain_app(db.work,passwords,scene_bindings=scene_bindings(receipt),asynchronous=asynchronous)
        with live_app(observer) as origin:
            config={'server':origin,'login':player.user_id,'password':'fullchain-test-only','room':'room-a','action':'play','expected_sanity':52,'async_executor':asynchronous}
            try:first=node_client(config)
            except AssertionError as error:
                raise AssertionError(str(error)+"\nSafe HTTP trace: "+json.dumps(observer.requests[-24:])) from error
            self.assertEqual(first['dice_effects'],1)
            if not asynchronous:self.assertEqual(first['live_effect_groups'],0)
            self.assertEqual(set(observer.replaced),{'commands','confirmations','ack'})
            port=int(origin.rsplit(':',1)[-1])
        # A new application / HTTP listener and native client process reuse storage.
        # This is memory-port reconstruction, explicitly not a database restart.
        second_observer=fullchain_app(db.work,passwords,scene_bindings=scene_bindings(receipt),faults=False)
        with live_app(second_observer,port=port) as same_origin:
            second=node_client({**config,'server':same_origin,'action':'read','metadata':first['metadata']})
        self.assertEqual((first['sanity'],first['story_items'],first['knowledge_items'],first['dice_effects']),
            (second['sanity'],second['story_items'],second['knowledge_items'],second['dice_effects']))
        self.assertEqual(second['live_effect_groups'],0)
        self.assertEqual(len(db.data['checks']),1)
        self.assertEqual(sum(m=='POST' and p.endswith('/commands') for m,p,_ in observer.requests),1)
        self.assertEqual(sum(m=='POST' and p.endswith('/confirmations') for m,p,_ in observer.requests),1)
        self.assertFalse(any(m=='POST' and p.endswith(('/commands','/confirmations')) for m,p,_ in second_observer.requests))
        latest=list(db.data['turns'].values())[-1]
        self.assertEqual(db.data['jobs'][('room-a',job_id('room-a',latest.turn_id,'publication'))].status,'succeeded')
