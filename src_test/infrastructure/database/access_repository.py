"""Identity repositories; authorization lives in application services."""

from src_test.domain.game.access import Account, AuthSession, CharacterControl, Member

from .runtime_repository import Repository, operation


class MySQLAccounts(Repository):
    def __init__(self,uow):
        super().__init__(uow)
        self._held={}

    @operation
    def add(self, account: Account) -> None:
        self._execute("INSERT INTO coc_users (user_id,login,password_hash,active) VALUES (%s,%s,%s,%s)",
                      (account.user_id, account.login, account.password_hash, account.active))
        self._held[account.user_id]=(account,True)

    @operation
    def get(self, user_id: str, *, for_update=False) -> Account | None:
        held=self._held.get(user_id)
        if held is not None and (held[1] or not for_update):
            return held[0]
        lock = " FOR UPDATE" if for_update else " LOCK IN SHARE MODE"
        rows = self._execute("SELECT user_id,login,password_hash,active FROM coc_users WHERE user_id=%s" + lock,
                             (user_id,), fetch=True)
        if not rows:return None
        record=Account.model_validate(rows[0])
        self._held[user_id]=(record,bool(for_update))
        return record

    @operation
    def by_login(self, login: str) -> Account | None:
        rows = self._execute("SELECT user_id,login,password_hash,active FROM coc_users WHERE login=%s",
                             (login,), fetch=True)
        return Account.model_validate(rows[0]) if rows else None


class MySQLAuthSessions(Repository):
    @operation
    def add(self, record: AuthSession) -> None:
        self._execute("INSERT INTO coc_auth_sessions (token_digest,user_id,expires_at) VALUES (%s,%s,%s)",
                      (record.token_digest, record.user_id, record.expires_at))

    @operation
    def get(self, digest: str) -> AuthSession | None:
        rows = self._execute("SELECT token_digest,user_id,expires_at FROM coc_auth_sessions WHERE token_digest=%s",
                             (digest,), fetch=True)
        return AuthSession.model_validate(rows[0]) if rows else None

    @operation
    def delete(self, digest: str) -> None:
        self._execute("DELETE FROM coc_auth_sessions WHERE token_digest=%s", (digest,))


class MySQLMembers(Repository):
    def __init__(self,uow):
        super().__init__(uow)
        self._held={}

    @operation
    def get(self, session_id: str, user_id: str) -> Member | None:
        key=(session_id,user_id)
        if key in self._held:return self._held[key]
        rows = self._execute("SELECT session_id,user_id,role,active FROM coc_room_members "
                             "WHERE session_id=%s AND user_id=%s FOR UPDATE", (session_id, user_id), fetch=True)
        if not rows:return None
        record=Member.model_validate(rows[0]);self._held[key]=record
        return record

    @operation
    def save(self, member: Member) -> None:
        # Callers serialize all authority changes with the room row lock.
        self._execute("INSERT INTO coc_room_members (session_id,user_id,role,active) VALUES (%s,%s,%s,%s) "
                      "ON DUPLICATE KEY UPDATE role=%s,active=%s",
                      (member.session_id, member.user_id, member.role, member.active, member.role, member.active))
        self._held[(member.session_id,member.user_id)]=member

    @operation
    def list(self, session_id: str) -> tuple[Member, ...]:
        rows = self._execute("SELECT session_id,user_id,role,active FROM coc_room_members "
                             "WHERE session_id=%s AND active=TRUE ORDER BY user_id", (session_id,), fetch=True)
        return tuple(Member.model_validate(row) for row in rows)


class MySQLControls(Repository):
    def __init__(self,uow):
        super().__init__(uow)
        self._held={}

    @operation
    def list(self, session_id: str) -> tuple[CharacterControl, ...]:
        rows = self._execute("SELECT session_id,character_id,controller_user_id FROM coc_character_controls "
                             "WHERE session_id=%s ORDER BY character_id", (session_id,), fetch=True)
        return tuple(CharacterControl.model_validate(row) for row in rows)

    @operation
    def add(self, record: CharacterControl) -> None:
        self._execute("INSERT INTO coc_character_controls (session_id,character_id,controller_user_id) "
                      "VALUES (%s,%s,%s)", (record.session_id, record.character_id, record.controller_user_id))
        self._held[(record.session_id,record.character_id)]=record

    @operation
    def get(self, session_id: str, character_id: str) -> CharacterControl | None:
        key=(session_id,character_id)
        if key in self._held:return self._held[key]
        rows = self._execute("SELECT session_id,character_id,controller_user_id FROM coc_character_controls "
                             "WHERE session_id=%s AND character_id=%s FOR UPDATE", (session_id, character_id), fetch=True)
        if not rows:return None
        record=CharacterControl.model_validate(rows[0]);self._held[key]=record
        return record

    @operation
    def assign(self, session_id: str, character_id: str, user_id: str | None) -> None:
        self._execute("UPDATE coc_character_controls SET controller_user_id=%s "
                      "WHERE session_id=%s AND character_id=%s", (user_id, session_id, character_id))
        key=(session_id,character_id)
        if key in self._held:
            self._held[key]=self._held[key].model_copy(update={'controller_user_id':user_id})

    @operation
    def release_all(self, session_id: str, user_id: str) -> None:
        self._execute("UPDATE coc_character_controls SET controller_user_id=NULL "
                      "WHERE session_id=%s AND controller_user_id=%s", (session_id, user_id))
        for key,record in tuple(self._held.items()):
            if key[0]==session_id and record.controller_user_id==user_id:
                self._held[key]=record.model_copy(update={'controller_user_id':None})

    @operation
    def for_user(self, session_id: str, user_id: str) -> tuple[CharacterControl, ...]:
        rows = self._execute("SELECT session_id,character_id,controller_user_id FROM coc_character_controls "
                             "WHERE session_id=%s AND controller_user_id=%s ORDER BY character_id",
                             (session_id, user_id), fetch=True)
        return tuple(CharacterControl.model_validate(row) for row in rows)
