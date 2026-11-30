import unittest
from unittest.mock import MagicMock
from src_test.domain.game.access import AccessDenied,Account,Member,CharacterControl,Principal
from src_test.domain.game.storage import RollbackOnlyError,TransactionStateError
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.session_service import SessionService


ACCOUNT={'user_id':'user','login':'test-user','password_hash':'unused','active':True}
MEMBER={'session_id':'room-a','user_id':'user','role':'player','active':True}
CONTROL={'session_id':'room-a','character_id':'actor','controller_user_id':'user'}
ROOM={'session_id':'room-a','scenario_id':'test','scenario_version':'1','rules_version':'test','state_version':1}


class LockedAuthorityReadTests(unittest.TestCase):
    def work(self):return MySQLUnitOfWork(MagicMock)

    def seed(self,work):
        work.sessions._execute=MagicMock(return_value=[ROOM])
        for repository,row in ((work.accounts,ACCOUNT),(work.members,MEMBER),(work.controls,CONTROL)):
            repository._execute=MagicMock(return_value=[row])

    def test_repeated_authority_checks_reuse_only_rows_already_held_in_this_unit(self):
        with self.work() as work:
            self.seed(work)
            for _ in range(3):SessionService.require_actor(work,Principal(user_id='user'),'room-a','actor')
            for repository in (work.sessions,work.accounts,work.members,work.controls):repository._execute.assert_called_once()

    def test_account_shared_lock_upgrade_still_queries_for_update(self):
        with self.work() as work:
            work.accounts._execute=MagicMock(return_value=[ACCOUNT])
            work.accounts.get('user');work.accounts.get('user')
            self.assertEqual(work.accounts._execute.call_count,1)
            self.assertTrue(work.accounts._execute.call_args.args[0].endswith('LOCK IN SHARE MODE'))
            work.accounts.get('user',for_update=True);work.accounts.get('user',for_update=True)
            self.assertEqual(work.accounts._execute.call_count,2)
            self.assertTrue(work.accounts._execute.call_args.args[0].endswith('FOR UPDATE'))

    def test_member_revocation_written_in_this_transaction_is_immediately_enforced(self):
        with self.work() as work:
            self.seed(work);actor=Principal(user_id='user')
            SessionService.require_actor(work,actor,'room-a','actor')
            work.members.save(Member(**{**MEMBER,'active':False}))
            with self.assertRaises(AccessDenied):SessionService.require_actor(work,actor,'room-a','actor')
            self.assertFalse(work.members.get('room-a','user').active)

    def test_assignment_and_bulk_release_update_only_matching_cached_controls(self):
        with self.work() as work:
            self.seed(work);actor=Principal(user_id='user')
            SessionService.require_actor(work,actor,'room-a','actor')
            work.controls.add(CharacterControl(session_id='room-b',character_id='actor',controller_user_id='user'))
            work.controls.assign('room-a','actor','other')
            with self.assertRaises(AccessDenied):SessionService.require_actor(work,actor,'room-a','actor')
            work.controls.assign('room-a','actor','user');work.controls.release_all('room-a','user')
            self.assertIsNone(work.controls.get('room-a','actor').controller_user_id)
            self.assertEqual(work.controls.get('room-b','actor').controller_user_id,'user')

    def test_unlocked_discovery_reads_do_not_populate_authority_cache(self):
        with self.work() as work:
            self.seed(work)
            work.accounts.by_login('test-user');work.accounts._execute.return_value=[{**ACCOUNT,'active':False}]
            self.assertFalse(work.accounts.get('user').active)
            work.members.list('room-a');work.members._execute.return_value=[{**MEMBER,'active':False}]
            self.assertFalse(work.members.get('room-a','user').active)
            work.controls.for_user('room-a','user');work.controls._execute.return_value=[{**CONTROL,'controller_user_id':'other'}]
            self.assertEqual(work.controls.get('room-a','actor').controller_user_id,'other')
            for repository in (work.accounts,work.members,work.controls):self.assertEqual(repository._execute.call_count,2)

    def test_missing_rows_are_not_cached_and_successful_inserts_are_visible(self):
        with self.work() as work:
            for repository,args,row,model in ((work.accounts,('user',),ACCOUNT,Account),
                    (work.members,('room-a','user'),MEMBER,Member),(work.controls,('room-a','actor'),CONTROL,CharacterControl)):
                repository._execute=MagicMock(return_value=[])
                self.assertIsNone(repository.get(*args));self.assertIsNone(repository.get(*args))
                (repository.save if repository is work.members else repository.add)(model(**row))
                self.assertEqual(repository.get(*args),model(**row))
                self.assertEqual(repository._execute.call_count,3)

    def test_poison_and_closed_unit_checks_run_before_any_cached_read(self):
        with self.work() as work:
            self.seed(work);work.members.get('room-a','user')
            work.members._execute.side_effect=OSError('unavailable')
            with self.assertRaises(OSError):work.members.save(Member(**MEMBER))
            with self.assertRaises(RollbackOnlyError):work.members.get('room-a','user')
        with self.assertRaises(TransactionStateError):work.members.get('room-a','user')

    def test_reusing_a_physical_connection_never_reuses_previous_authority_records(self):
        connection=MagicMock()
        for active in (True,False):
            with MySQLUnitOfWork(lambda:connection) as work:
                self.seed(work)
                work.accounts._execute.return_value=[{**ACCOUNT,'active':active}]
                work.members._execute.return_value=[{**MEMBER,'active':active}]
                work.controls._execute.return_value=[{**CONTROL,'controller_user_id':'user' if active else None}]
                self.assertEqual(work.accounts.get('user').active,active)
                self.assertEqual(work.members.get('room-a','user').active,active)
                self.assertEqual(work.controls.get('room-a','actor').controller_user_id,'user' if active else None)
