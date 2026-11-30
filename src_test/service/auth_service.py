"""Operator-provisioned accounts and revocable, opaque authentication sessions."""

from dataclasses import dataclass, field
from hashlib import sha256
import re
import secrets
import time
from typing import Callable, Protocol
from uuid import uuid4

from src_test.domain.game.access import (
    AccessConflict, AccessUnitOfWork, Account, AuthSession, Principal, Unauthenticated,
)


class Passwords(Protocol):
    def hash(self, password: str) -> str: ...
    def verify(self, password: str, encoded: str) -> bool: ...


def normalize_login(login: str) -> str:
    value = login.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}", value):
        raise ValueError("login must contain 3 to 64 ASCII letters, digits, dots, underscores or hyphens")
    return value


def token_digest(token: str) -> str:
    if not isinstance(token, str) or not re.fullmatch(r"coc1_[A-Za-z0-9_-]{43}", token):
        raise Unauthenticated("authentication required")
    return sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class LoginGrant:
    access_token: str = field(repr=False)
    user_id: str
    expires_at: int


class AuthService:
    def __init__(self, work_factory: Callable[[], AccessUnitOfWork], passwords: Passwords,
                 *, clock: Callable[[], float] = time.time, ttl_seconds: int = 43200):
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 86400:
            raise ValueError("authentication lifetime must be between 60 and 86400 seconds")
        self.work_factory = work_factory
        self.passwords = passwords
        self.clock = clock
        self.ttl_seconds = ttl_seconds
        # Same verification cost for unknown users; never accepted as an account.
        self._dummy_hash = passwords.hash(secrets.token_urlsafe(24))

    def provision(self, login: str, password: str) -> Principal:
        """Trusted operator entry only; deliberately has no public HTTP route."""
        login = normalize_login(login)
        password_hash = self.passwords.hash(password)
        account = Account(user_id="user-" + uuid4().hex, login=login, password_hash=password_hash)
        with self.work_factory() as work:
            if work.accounts.by_login(login) is not None:
                raise AccessConflict("account already exists")
            work.accounts.add(account)
            work.commit()
        return Principal(user_id=account.user_id)

    def login(self, login: str, password: str) -> LoginGrant:
        try:
            login = normalize_login(login)
        except ValueError:
            login = ""  # Still perform the dummy password verification.
        with self.work_factory() as work:
            account = work.accounts.by_login(login)
            valid = self.passwords.verify(password, account.password_hash if account else self._dummy_hash)
            if not valid or account is None or not account.active:
                raise Unauthenticated("invalid credentials")
            token = "coc1_" + secrets.token_urlsafe(32)
            expiry = int(self.clock()) + self.ttl_seconds
            work.auth_sessions.add(AuthSession(token_digest=token_digest(token), user_id=account.user_id,
                                               expires_at=expiry))
            work.commit()
        return LoginGrant(token, account.user_id, expiry)

    def authenticate(self, token: str) -> Principal:
        digest = token_digest(token)
        with self.work_factory() as work:
            session = work.auth_sessions.get(digest)
            if session is None or session.expires_at <= int(self.clock()):
                raise Unauthenticated("authentication required")
            account = work.accounts.get(session.user_id)
            if account is None or not account.active:
                raise Unauthenticated("authentication required")
            return Principal(user_id=account.user_id)

    def logout(self, token: str) -> None:
        digest = token_digest(token)
        with self.work_factory() as work:
            work.auth_sessions.delete(digest)
            work.commit()
