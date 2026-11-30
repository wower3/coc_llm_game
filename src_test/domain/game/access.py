"""Identity and room authority; no narrative or character-state decisions."""

from typing import Literal, Protocol

from pydantic import Field

from .contracts import Contract, RecordID
from .storage import UnitOfWork


class Account(Contract):
    user_id: RecordID
    login: RecordID
    password_hash: str = Field(repr=False, exclude=True)
    active: bool = True


class Principal(Contract):
    # Constructed by the authentication adapter, never from a request body.
    user_id: RecordID


class AuthSession(Contract):
    token_digest: str = Field(repr=False, exclude=True, pattern=r"^[a-f0-9]{64}$")
    user_id: RecordID
    expires_at: int = Field(strict=True, ge=0)


class Member(Contract):
    session_id: RecordID
    user_id: RecordID
    role: Literal["owner", "player"]
    active: bool = True


class CharacterControl(Contract):
    session_id: RecordID
    character_id: RecordID
    controller_user_id: RecordID | None


class ActorContext(Contract):
    user_id: RecordID
    session_id: RecordID
    character_id: RecordID


class Unauthenticated(RuntimeError):
    pass


class AccessDenied(RuntimeError):
    pass


class AccessConflict(RuntimeError):
    pass


class Accounts(Protocol):
    def add(self, account: Account) -> None: ...
    def get(self, user_id: str, *, for_update: bool = False) -> Account | None: ...
    def by_login(self, login: str) -> Account | None: ...


class AuthSessions(Protocol):
    def add(self, record: AuthSession) -> None: ...
    def get(self, digest: str) -> AuthSession | None: ...
    def delete(self, digest: str) -> None: ...


class Members(Protocol):
    def get(self, session_id: str, user_id: str) -> Member | None: ...
    def save(self, member: Member) -> None: ...
    def list(self, session_id: str) -> tuple[Member, ...]: ...


class Controls(Protocol):
    def list(self, session_id: str) -> tuple[CharacterControl, ...]: ...
    def add(self, record: CharacterControl) -> None: ...
    def get(self, session_id: str, character_id: str) -> CharacterControl | None: ...
    def assign(self, session_id: str, character_id: str, user_id: str | None) -> None: ...
    def release_all(self, session_id: str, user_id: str) -> None: ...
    def for_user(self, session_id: str, user_id: str) -> tuple[CharacterControl, ...]: ...


class AccessUnitOfWork(UnitOfWork, Protocol):
    accounts: Accounts
    auth_sessions: AuthSessions
    members: Members
    controls: Controls
