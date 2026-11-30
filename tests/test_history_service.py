from copy import deepcopy
import unittest
from unittest.mock import MagicMock
from fastapi.testclient import TestClient
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.feed import FeedAcknowledgement
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.feed_service import FeedService
from src_test.service.session_service import SessionService
from tests.test_feed_service import prepared


class HistoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.db,self.owner,self.player,self.other,self.receipt=prepared()
        self.write=MagicMock(side_effect=self.db.work);self.read=MagicMock(side_effect=self.db.work)
        self.feed=FeedService(self.write,read_work_factory=self.read)

    def test_history_uses_read_port_without_offering_tokens_or_marking_delivery(self):
        before=deepcopy(self.db.data)
        page=self.feed.history(self.player,'room-a')
        self.assertEqual(len(page.items),1)
        self.assertEqual(page.session_id,'room-a')
        self.assertEqual(page.items[0].payload.text,self.receipt.proposal.disclosures[0].text)
        self.read.assert_called_once();self.write.assert_not_called()
        self.assertEqual(before,self.db.data)
        for private in ('receipt_token','reception','audience','receipt_id','test-private'):
            self.assertNotIn(private,page.model_dump_json())

    def test_offer_reauthorizes_in_write_port_and_history_never_acknowledges(self):
        message=self.feed.history(self.player,'room-a').items[0]
        item=self.feed.offer(self.player,'room-a',message.message_id)
        self.assertEqual(item.reception,'awaiting_ack');self.assertIsNotNone(item.receipt_token)
        self.write.assert_called_once()
        before=deepcopy(self.db.data);self.feed.history(self.player,'room-a')
        self.assertEqual(before,self.db.data)
        self.feed.acknowledge(self.player,'room-a',item.message_id,FeedAcknowledgement(receipt_token=item.receipt_token))
        done=deepcopy(self.db.data)
        acknowledged=self.feed.offer(self.player,'room-a',item.message_id)
        self.assertEqual(acknowledged.reception,'acknowledged');self.assertIsNone(acknowledged.receipt_token)
        self.assertEqual(done,self.db.data)

    def test_control_revocation_between_history_and_offer_does_not_reuse_read_authority(self):
        key=self.feed.history(self.player,'room-a').items[0].message_id
        SessionService(self.db.work).assign_character(self.owner,'room-a','actor-a',self.other.user_id)
        before=deepcopy(self.db.data)
        with self.assertRaises(AccessDenied):self.feed.offer(self.player,'room-a',key)
        self.assertEqual(self.feed.history(self.player,'room-a').items,())
        self.assertEqual(self.feed.history(self.other,'room-a').items,())
        self.assertEqual(self.feed.history(self.owner,'room-a').items,())
        self.assertEqual(before,self.db.data)

    def test_history_cursor_and_offer_cannot_escape_room_or_original_recipient(self):
        key=self.feed.history(self.player,'room-a').items[0].message_id
        for actor,room in ((self.other,'room-a'),(self.player,'room-b')):
            with self.assertRaises(AccessDenied):self.feed.history(actor,room,after_id=key)
            with self.assertRaises(AccessDenied):self.feed.offer(actor,room,key)

    def test_http_history_and_offer_require_auth_and_never_cache(self):
        passwords=ScryptPasswords();account=self.db.data['accounts'][self.player.user_id]
        self.db.data['accounts'][self.player.user_id]=account.model_copy(update={'password_hash':passwords.hash('history-only-test')})
        auth=AuthService(self.db.work,passwords)
        headers={'Authorization':'Bearer '+auth.login(self.player.user_id,'history-only-test').access_token}
        with TestClient(create_runtime_app(auth,SessionService(self.db.work),feed_service=self.feed)) as client:
            path='/sessions/room-a/history'
            self.assertEqual(client.get(path).status_code,401)
            response=client.get(path,headers=headers);self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'no-store')
            key=response.json()['items'][0]['message_id'];offer='/sessions/room-a/feed/'+key+'/offer'
            self.assertEqual(client.post(offer).status_code,401)
            self.assertEqual(client.post(offer,headers=headers).status_code,200)
