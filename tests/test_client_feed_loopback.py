"""Independent real processes use formal CLI/native JS over actual loopback HTTP."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from src_test.service.job_service import JobService
from tests.client_feed_support import live_client_fixture


def export_case(name, result):
    folder=os.getenv("COC_D002_REPORT_DIR")
    if not folder:return
    root=Path.cwd();directory=Path(folder).resolve()
    if not directory.is_relative_to((root/".local/agent_evaluations").resolve()):raise ValueError("report outside private workspace")
    directory.mkdir(parents=True,exist_ok=True)
    sources=("src_test/adapter/client/sse.py","src_test/adapter/client/feed_journal.py","src_test/adapter/client/feed_client.py",
        "src_test/adapter/cli/runtime_client.py","src_test/front/runtime/sse.mjs","src_test/front/runtime/journal.mjs",
        "src_test/front/runtime/client.mjs","tests/client_feed_support.py","tests/test_client_feed_loopback.py","tests/js/feed_loopback_client.mjs")
    result={**result,"source_sha256":{path:sha256((root/path).read_bytes()).hexdigest() for path in sources}}
    with (directory/(name+".json")).open("x",encoding="utf-8") as file:file.write(json.dumps(result,ensure_ascii=False,indent=2)+"\n")


class ClientFeedLoopbackTests(unittest.TestCase):
    def test_cli_process_restart_recovers_lost_ack_without_reprinting(self):
        with live_client_fixture() as case,tempfile.TemporaryDirectory() as folder:
            code="""import json,sys,io,hashlib
from contextlib import redirect_stdout
from unittest.mock import patch
from src_test.adapter.cli import runtime_client
config=json.load(sys.stdin);output=io.StringIO()
with patch.object(runtime_client.getpass,'getpass',return_value=config['password']),redirect_stdout(output):
 result=runtime_client.main(['--server',config['server'],'--login',config['login'],'feed','--session','room-a','--feed-state',config['state']])
rows=[json.loads(line) for line in output.getvalue().splitlines()]
texts=[row['payload']['text'] for row in rows if row.get('event')=='narration']
print(json.dumps({'code':result,'consumed':len(texts),'text_hashes':[hashlib.sha256(text.encode()).hexdigest() for text in texts],'summary':rows[-1]}))
"""
            config={"server":case["server"],"login":case["player"].user_id,"password":"client-loopback-password","state":str(Path(folder)/"client.sqlite3")}
            results=[]
            for attempt in range(2):
                run=subprocess.run([sys.executable,"-c",code],input=json.dumps(config),text=True,encoding="utf-8",capture_output=True,timeout=20)
                self.assertEqual(run.returncode,0,run.stderr)
                value=json.loads(run.stdout);self.assertEqual(value["code"],0,value)
                results.append(value)
            self.assertEqual([value["consumed"] for value in results],[1,0])
            self.assertEqual(results[0]["text_hashes"],[case["text_sha256"]])
            self.assertEqual(results[0]["summary"]["feed"]["retries"],1)
            with case["db"].work() as work:
                self.assertEqual(work.jobs.for_turn("room-a",case["receipt"].turn_id,"publication").status,"succeeded")
            self.assertFalse(any(path.endswith("/commands") for _,path,_ in case["observer"].requests))
            raw=Path(config["state"]).read_bytes()
            self.assertNotIn(b"client-loopback-password",raw)
            self.assertNotIn(case["receipt"].proposal.disclosures[0].text.encode(),raw)
            export_case("cli",{"verification":"D002_actual_loopback_CLI_two_processes","storage":"transactional_memory_server_and_actual_SQLite_client",
                "consumed_per_process":[1,0],"post_commit_response_failure":"controlled_HTTP_503_not_TCP_packet_loss",
                "retries_first_process":1,"command_resubmissions":0,"supplier_calls":0,"production_database_calls":0,
                "publication_after_client":"succeeded","source_text_sha256":case["text_sha256"],
                "http_statuses":[status for _,_,status in case["observer"].requests],"client_cache_contains_prose_or_credentials":False})

    @unittest.skipUnless(shutil.which("node"),"Node is required for native JS client network checks")
    def test_javascript_native_fetch_reconstructs_metadata_in_a_new_process(self):
        with live_client_fixture() as case:
            config={"server":case["server"],"login":case["player"].user_id,"password":"client-loopback-password",
                "expected_text_sha256":case["text_sha256"]}
            results=[]
            for attempt in range(2):
                run=subprocess.run([shutil.which("node"),"tests/js/feed_loopback_client.mjs"],input=json.dumps(config),text=True,
                    encoding="utf-8",capture_output=True,timeout=20)
                self.assertEqual(run.returncode,0,run.stderr)
                value=json.loads(run.stdout);results.append(value);config["metadata"]=value["metadata"]
            self.assertEqual([value["consumed"] for value in results],[1,0])
            self.assertEqual(results[0]["result"]["retries"],1)
            self.assertEqual(results[0]["text_hashes"],[case["text_sha256"]])
            raw=json.dumps(config["metadata"],ensure_ascii=False)
            self.assertNotIn("client-loopback-password",raw)
            self.assertNotIn(case["receipt"].proposal.disclosures[0].text,raw)
            with case["db"].work() as work:
                self.assertEqual(work.jobs.for_turn("room-a",case["receipt"].turn_id,"publication").status,"succeeded")
            self.assertFalse(any(path.endswith("/commands") for _,path,_ in case["observer"].requests))
            export_case("javascript",{"verification":"D002_actual_loopback_JS_native_fetch_two_processes",
                "runtime":"Node_native_fetch_not_real_browser","persistence":"metadata_transfer_Web_Storage_and_Web_Locks_port_doubles",
                "consumed_per_process":[1,0],"post_commit_response_failure":"controlled_HTTP_503_not_TCP_packet_loss",
                "retries_first_process":1,"command_resubmissions":0,"supplier_calls":0,"production_database_calls":0,
                "publication_after_client":"succeeded","source_text_sha256":case["text_sha256"],
                "http_statuses":[status for _,_,status in case["observer"].requests],"client_cache_contains_prose_or_credentials":False})


if __name__=="__main__":unittest.main()
