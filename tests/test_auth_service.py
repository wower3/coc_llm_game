import unittest

from src_test.domain.game.access import AccessConflict, Account, Unauthenticated
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService, token_digest
from tests.fakes_runtime import MemoryDatabase


class AuthServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.now = 1000000
        self.passwords = ScryptPasswords()
        self.service = AuthService(self.db.work, self.passwords, clock=lambda: self.now, ttl_seconds=60)
        self.password = "test-password-only"
        self.user = self.service.provision("Test.User", self.password)

    def test_password_salted_and_plaintext_not_stored_or_represented(self):
        account = self.db.data["accounts"][self.user.user_id]
        self.assertNotIn(self.password, account.password_hash)
        self.assertNotIn("password_hash", repr(account))
        self.assertNotIn("password_hash", account.model_dump())
        second = self.passwords.hash(self.password)
        self.assertNotEqual(account.password_hash, second)
        self.assertTrue(self.passwords.verify(self.password, second))
        self.assertFalse(self.passwords.verify("wrong-password", second))

    def test_tokens_are_distinct_and_only_digests_persist(self):
        first = self.service.login("TEST.USER", self.password)
        second = self.service.login("test.user", self.password)
        self.assertNotEqual(first.access_token, second.access_token)
        self.assertNotIn(first.access_token, repr(first))
        self.assertNotIn(first.access_token, repr(self.db.data))
        self.assertIn(token_digest(first.access_token), self.db.data["tokens"])
        self.assertEqual(self.service.authenticate(first.access_token), self.user)

    def test_wrong_unknown_and_disabled_account_all_refused(self):
        for login, password in (("test.user", "wrong"), ("missing-user", self.password), ("!?", self.password)):
            with self.subTest(login=login), self.assertRaises(Unauthenticated):
                self.service.login(login, password)
        account = self.db.data["accounts"][self.user.user_id]
        self.db.data["accounts"][self.user.user_id] = account.model_copy(update={"active": False})
        with self.assertRaises(Unauthenticated):
            self.service.login("test.user", self.password)
        self.assertEqual(self.db.data["tokens"], {})

    def test_expiry_boundary_and_logout_revoke_tokens(self):
        grant = self.service.login("test.user", self.password)
        self.now += 60
        with self.assertRaises(Unauthenticated):
            self.service.authenticate(grant.access_token)
        grant = self.service.login("test.user", self.password)
        self.service.logout(grant.access_token)
        with self.assertRaises(Unauthenticated):
            self.service.authenticate(grant.access_token)

    def test_disabling_account_invalidates_existing_token(self):
        grant = self.service.login("test.user", self.password)
        account = self.db.data["accounts"][self.user.user_id]
        self.db.data["accounts"][self.user.user_id] = account.model_copy(update={"active": False})
        with self.assertRaises(Unauthenticated):
            self.service.authenticate(grant.access_token)

    def test_legacy_arbitrary_unknown_and_malformed_tokens_rejected(self):
        for token in ("eyJ.test.legacy", "coc1_" + "x" * 43, "", "coc1_" + "x" * 10000):
            with self.subTest(length=len(token)), self.assertRaises(Unauthenticated):
                self.service.authenticate(token)

    def test_duplicate_login_and_short_password_do_not_create_accounts(self):
        with self.assertRaises(AccessConflict):
            self.service.provision("TEST.USER", self.password)
        with self.assertRaises(ValueError):
            self.service.provision("another-user", "short")
        self.assertEqual(len(self.db.data["accounts"]), 1)

    def test_corrupt_password_record_is_not_accepted(self):
        for encoded in ("", "scrypt-v1$x$y", "other$00$00"):
            self.assertFalse(self.passwords.verify(self.password, encoded))


if __name__ == "__main__":
    unittest.main()
