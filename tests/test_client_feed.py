"""Chunking, durable client ordering and retries; protocol data, no narrative policy."""

from copy import deepcopy
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import httpx

from src_test.adapter.client.feed_client import FeedClient
from src_test.adapter.client.feed_journal import MemoryJournal, SQLiteJournal, scope_key
from src_test.adapter.client.sse import ClientFeedError, RetryableFeedError, SSEDecoder
from src_test.domain.scenario.preparation import digest


def message(key="message-1", text="获准的中文叙述 🌙。", *, confirmed=False):
    return {"message_id":key,"event":"narration","payload":{"schema_version":"narration-message-1",
        "turn_id":"turn-1","state_version":3,"text":text},"receipt_token":None if confirmed else "r"*43,
        "reception":"acknowledged" if confirmed else "awaiting_ack"}


def wire(*items, cursor=None, more=False, end=True):
    value="".join("id: "+item["message_id"]+"\nevent: narration\ndata: "+json.dumps(item,ensure_ascii=False)+"\n\n" for item in items)
    if end:
        value+="event: feed.end\ndata: "+json.dumps({"cursor":items[-1]["message_id"] if items else cursor,"has_more":more})+"\n\n"
    return value.encode()


class Bytes(httpx.SyncByteStream):
    def __init__(self, data, size=1):self.data,self.size=data,size
    def __iter__(self):
        for start in range(0,len(self.data),self.size):yield self.data[start:start+self.size]


class Fixture:
    def __init__(self):
        self.requests=[];self.acked=False;self.acks=0;self.events=0;self.lost_ack=False;self.custom=None
    def respond(self, request):
        self.requests.append(request)
        if request.url.path.endswith("/auth/me"):return httpx.Response(200,json={"user_id":"user-1"})
        if request.url.path=="/runtime/sessions/room-a":
            return httpx.Response(200,json={"session_id":"room-a","scenario_id":"test","scenario_version":"v1","rules_version":"test","state_version":3})
        if request.url.path.endswith("/ack"):
            self.acks+=1;self.acked=True
            if self.lost_ack and self.acks==1:raise httpx.ReadError("PRIVATE_ACK_FAILURE",request=request)
            key=request.url.path.split("/")[-2]
            return httpx.Response(200,json={"message_id":key,"reception":"acknowledged"})
        if request.url.path.endswith("/events"):
            self.events+=1
            if self.custom:return self.custom(request,self.events)
            cursor=request.headers.get("Last-Event-ID")
            data=wire(cursor=cursor) if cursor else wire(message(confirmed=self.acked))
            return httpx.Response(200,headers={"content-type":"text/event-stream"},stream=Bytes(data))
        raise AssertionError("unexpected route")


class ClientFeedTests(unittest.TestCase):
    def setUp(self):
        self.fixture=Fixture();self.journal=MemoryJournal();self.consumed=[];self.sleeps=[]
        self.client=httpx.Client(base_url="http://testserver/runtime/",transport=httpx.MockTransport(self.fixture.respond),follow_redirects=False)
        self.addCleanup(self.client.close)
        self.scope=scope_key(str(self.client.base_url),"user-1","room-a")
    def runner(self, **options):
        return FeedClient(self.client,token="AUTH_PRIVATE_TOKEN",session_id="room-a",journal=options.pop("journal",self.journal),
            consume=options.pop("consume",self.consumed.append),sleeper=self.sleeps.append,**options)

    def test_complete_bytewise_stream_consumes_then_confirms_and_keeps_only_metadata(self):
        result=self.runner().run()
        self.assertEqual((result["status"],result["new_messages"]),("caught_up",1))
        self.assertEqual(self.journal.cursor(self.scope),"message-1")
        self.assertEqual(len(self.consumed),1)
        self.assertNotIn("receipt_token",self.consumed[0])
        persisted=json.dumps(self.journal.scopes)
        for private in ("AUTH_PRIVATE_TOKEN","r"*43,"获准的中文"):
            self.assertNotIn(private,persisted)
        self.assertEqual(self.fixture.acks,1)
        self.runner().run()
        self.assertEqual((len(self.consumed),self.fixture.acks),(1,1))

    def test_lost_ack_response_replays_without_duplicate_consumption(self):
        self.fixture.lost_ack=True
        result=self.runner().run()
        self.assertEqual((result["new_messages"],result["retries"]),(1,1))
        self.assertEqual((len(self.consumed),self.fixture.acks,self.fixture.events),(1,1,2))
        self.assertEqual(self.journal.cursor(self.scope),"message-1")

    def test_empty_successful_ack_response_recovers_via_server_replay(self):
        original=self.fixture.respond
        def lost(request):
            response=original(request)
            if request.url.path.endswith("/ack") and self.fixture.acks==1:return httpx.Response(200,content=b"")
            return response
        self.client.close()
        self.client=httpx.Client(base_url="http://testserver/runtime/",transport=httpx.MockTransport(lost))
        self.addCleanup(self.client.close)
        result=self.runner().run()
        self.assertEqual((result["retries"],len(self.consumed),self.fixture.acks),(1,1,1))

    def test_missing_end_retries_from_confirmed_cursor_without_reconsuming(self):
        def event(request,count):
            data=wire(message(),end=False) if count==1 else wire(cursor=request.headers.get("Last-Event-ID"))
            return httpx.Response(200,headers={"content-type":"text/event-stream"},stream=Bytes(data))
        self.fixture.custom=event
        result=self.runner().run()
        self.assertEqual((result["retries"],len(self.consumed)),(1,1))
        self.assertEqual(self.fixture.requests[-1].headers["Last-Event-ID"],"message-1")

    def test_consumer_failure_never_acknowledges_or_advances_cursor(self):
        with self.assertRaisesRegex(ClientFeedError,"feed_consumer_failed"):
            self.runner(consume=lambda value:False).run()
        self.assertEqual(self.fixture.acks,0)
        self.assertIsNone(self.journal.cursor(self.scope))
        self.runner().run()
        self.assertEqual(len(self.consumed),1)

    def test_cancel_after_consumption_keeps_handled_state_for_safe_resume(self):
        stopped=[False]
        def consume(value):self.consumed.append(value);stopped[0]=True
        with self.assertRaisesRegex(ClientFeedError,"feed_cancelled"):
            self.runner(consume=consume,cancelled=lambda:stopped[0]).run()
        self.assertIsNone(self.journal.cursor(self.scope))
        self.assertEqual(self.fixture.acks,0)
        self.runner().run()
        self.assertEqual((len(self.consumed),self.fixture.acks),(1,1))

    def test_journal_failure_stops_before_ack_and_preserves_cursor(self):
        class Broken(MemoryJournal):
            def handled(self,*args):raise OSError("PRIVATE_DISK_PATH")
        journal=Broken()
        with self.assertRaisesRegex(ClientFeedError,"feed_journal_unavailable"):
            self.runner(journal=journal).run()
        self.assertEqual((len(self.consumed),self.fixture.acks),(1,0))
        self.assertIsNone(journal.cursor(self.scope))

    def test_changed_body_under_same_id_is_rejected(self):
        self.runner().run()
        self.fixture.custom=lambda request,count:httpx.Response(200,headers={"content-type":"text/event-stream"},
            content=wire(message(text="被替换的正文。",confirmed=True)))
        with self.assertRaisesRegex(ClientFeedError,"feed_message_identity_conflict"):
            self.runner().run()
        self.assertEqual(len(self.consumed),1)
        self.assertEqual(self.journal.cursor(self.scope),"message-1")

    def test_invalid_message_and_unknown_event_do_not_acknowledge(self):
        bad=message();bad["private_debug"]="HIDDEN"
        cases=[wire(bad),wire(message()).replace(b"id: message-1",b"id: other-id"),b"event: unknown\ndata: {}\n\n"]
        for data in cases:
            self.fixture.custom=lambda request,count,data=data:httpx.Response(200,headers={"content-type":"text/event-stream"},content=data)
            with self.subTest(data=data[:20]), self.assertRaises(ClientFeedError):self.runner().run()
        self.assertEqual((self.fixture.acks,len(self.consumed)),(0,0))

    def test_end_cursor_cannot_skip_unprocessed_content(self):
        data=wire(message()).replace(b'"cursor": "message-1"',b'"cursor": "future-id"')
        self.fixture.custom=lambda request,count:httpx.Response(200,headers={"content-type":"text/event-stream"},content=data)
        with self.assertRaisesRegex(ClientFeedError,"feed_protocol_invalid"):self.runner().run()
        self.assertEqual(self.journal.cursor(self.scope),"message-1")

    def test_retries_watch_and_cancel_are_finite(self):
        self.fixture.custom=lambda request,count:httpx.Response(503,text="PRIVATE_DATABASE_ERROR")
        with self.assertRaisesRegex(ClientFeedError,"feed_retries_exhausted"):self.runner().run(max_retries=2)
        self.assertEqual((self.fixture.events,self.sleeps),(3,[0.25,0.5]))
        self.fixture.custom=lambda request,count:httpx.Response(200,headers={"content-type":"text/event-stream"},content=wire())
        self.sleeps.clear()
        result=self.runner().run(watch=True,max_batches=3,poll_seconds=0)
        self.assertEqual((result["status"],result["batches"]),("batch_limit",3))
        with self.assertRaisesRegex(ClientFeedError,"feed_cancelled"):self.runner(cancelled=lambda:True).run()

    def test_authorization_and_redirect_failures_do_not_retry_or_echo_body(self):
        for status in (401,403,307):
            self.fixture.events=0;self.sleeps.clear()
            self.fixture.custom=lambda request,count,status=status:httpx.Response(status,text="PRIVATE_PROVIDER_BODY",headers={"Location":"https://elsewhere.invalid"})
            with self.subTest(status=status), self.assertRaises(ClientFeedError) as error:self.runner().run()
            self.assertNotIn("PRIVATE",str(error.exception))
            self.assertEqual((self.fixture.events,self.sleeps),(1,[]))

    def test_pagination_and_scope_isolation(self):
        def event(request,count):
            key="message-2" if request.headers.get("Last-Event-ID")=="message-1" else "message-1"
            return httpx.Response(200,headers={"content-type":"text/event-stream"},content=wire(message(key),more=key=="message-1"))
        self.fixture.custom=event
        self.assertEqual(self.runner().run()["new_messages"],2)
        self.assertEqual(self.journal.cursor(self.scope),"message-2")
        for other in (scope_key(str(self.client.base_url),"another-user","room-a"),scope_key(str(self.client.base_url),"user-1","room-b"),scope_key("https://elsewhere/runtime/","user-1","room-a")):
            self.assertIsNone(self.journal.cursor(other))


class SSEDecoderTests(unittest.TestCase):
    def test_bom_unicode_crlf_and_multiline_all_byte_splits(self):
        raw="\ufeff: heartbeat\r\nid: first\r\nevent: narration\r\ndata: 中文\r\ndata: 🌙\r\n\r\n".encode()
        for size in (1,2,3,7,len(raw)):
            decoder=SSEDecoder();frames=[]
            for start in range(0,len(raw),size):frames.extend(decoder.push(raw[start:start+size]))
            frames.extend(decoder.push(b"",final=True))
            self.assertEqual([(frame.id,frame.data,frame.event) for frame in frames],[("first","中文\n🌙","narration")])
    def test_incomplete_frames_discard_and_invalid_utf8_never_displays_partial(self):
        decoder=SSEDecoder()
        self.assertEqual(decoder.push(b"data: partial"),[])
        self.assertEqual(decoder.push(b"",final=True),[])
        decoder=SSEDecoder();decoder.push("data: 中".encode()[:-1])
        with self.assertRaises(RetryableFeedError):decoder.push(b"",final=True)
    def test_id_persistence_is_distinct_from_explicit_id_and_null_is_ignored(self):
        decoder=SSEDecoder()
        frames=decoder.push(b"id: old\ndata: one\n\nid: bad\x00id\ndata: two\n\ndata: three\n\n")
        self.assertEqual([frame.id for frame in frames],["old","old","old"])
        self.assertEqual([frame.explicit_id for frame in frames],[True,False,False])
    def test_stream_and_frame_limits(self):
        with self.assertRaisesRegex(ClientFeedError,"feed_frame_limit"):SSEDecoder(max_frame_chars=4).push(b"data: too long")
        with self.assertRaisesRegex(ClientFeedError,"feed_stream_limit"):SSEDecoder(max_stream_bytes=4).push(b"longer")


class JournalTests(unittest.TestCase):
    def test_sqlite_reopen_metadata_scope_and_no_private_body(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"feed.sqlite3";journal=SQLiteJournal(path);scope="a"*64
            journal.stage(scope,"message-1",digest("approved"));journal.handled(scope,"message-1");journal.confirm(scope,"message-1")
            reopened=SQLiteJournal(path)
            self.assertEqual(reopened.cursor(scope),"message-1")
            self.assertTrue(reopened.stage(scope,"message-1",digest("approved"))["handled"])
            self.assertIsNone(reopened.cursor("b"*64))
            self.assertNotIn(b"approved",path.read_bytes())
    def test_os_lock_is_exclusive_and_releases_for_reconstruction(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"feed.sqlite3";one=SQLiteJournal(path);two=SQLiteJournal(path)
            with one.lock("scope"):
                with self.assertRaisesRegex(ClientFeedError,"feed_consumer_busy"):
                    with two.lock("scope"):pass
            with two.lock("scope"):pass
    def test_actual_subprocess_reopens_log_and_observes_parent_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"feed.sqlite3";journal=SQLiteJournal(path);scope="s"*64
            journal.stage(scope,"message-1",digest("approved"));journal.handled(scope,"message-1");journal.confirm(scope,"message-1")
            code="""import json,sys
from src_test.adapter.client.feed_journal import SQLiteJournal
from src_test.adapter.client.sse import ClientFeedError
value=json.load(sys.stdin);journal=SQLiteJournal(value['path'])
try:
 with journal.lock(value['scope']):print(json.dumps({'cursor':journal.cursor(value['scope']),'locked':False}))
except ClientFeedError as error:print(json.dumps({'cursor':journal.cursor(value['scope']),'locked':error.code=='feed_consumer_busy'}))
"""
            with journal.lock(scope):
                result=subprocess.run([sys.executable,"-c",code],input=json.dumps({"path":str(path),"scope":scope}),text=True,capture_output=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),{"cursor":"message-1","locked":True})
    def test_foreign_sqlite_database_is_not_modified(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"other.sqlite3"
            with closing(sqlite3.connect(path)) as connection:connection.execute("CREATE TABLE keep_me(value TEXT)")
            before=path.read_bytes()
            with self.assertRaisesRegex(ClientFeedError,"feed_journal_not_owned"):SQLiteJournal(path)
            self.assertEqual(path.read_bytes(),before)
    def test_capacity_conflicts_and_unhandled_cursor_are_rejected(self):
        for journal in (MemoryJournal(max_entries=1),):
            journal.stage("s","one",digest("first"))
            with self.assertRaisesRegex(ClientFeedError,"feed_not_handled"):journal.confirm("s","one")
            with self.assertRaisesRegex(ClientFeedError,"identity_conflict"):journal.stage("s","one",digest("changed"))
            with self.assertRaisesRegex(ClientFeedError,"capacity"):journal.stage("s","two",digest("next"))
            self.assertIsNone(journal.cursor("s"))


if __name__=="__main__":unittest.main()
