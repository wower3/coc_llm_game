"""Room authority uses short transactions, independent of Agent narration."""

from typing import Callable
from uuid import uuid4

from src_test.domain.game.access import (
    AccessConflict, AccessDenied, AccessUnitOfWork, ActorContext, CharacterControl, Member, Principal,
)
from src_test.domain.game.storage import SessionRecord
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import CreateSessionRequest, ScenarioConflict, SessionBinding
from .scenario_service import ScenarioService


class SessionService:
    def __init__(self, work_factory: Callable[[], AccessUnitOfWork], *, read_work_factory=None):
        self.work_factory = work_factory
        self._read_factory = read_work_factory

    @property
    def read_factory(self):
        return self._read_factory or self.work_factory

    def create_from_release(self,principal:Principal,request:CreateSessionRequest):
        request=CreateSessionRequest.model_validate(request.model_dump())
        request_hash=digest({"owner_user_id":principal.user_id,"request":request.model_dump()})
        with self.work_factory() as work:
            # Only new rooms are inserted below. Existing-room replay uses a plain
            # read, so account -> room locks never oppose the normal room -> account order.
            ScenarioService.account(work,principal,exclusive=True)
            existing=work.session_bindings.by_request(principal.user_id,request.request_id)
            if existing is not None:
                if existing.request_hash!=request_hash:
                    raise ScenarioConflict("room request id was used for different input")
                session=work.sessions.get(existing.session_id)
                if session is None:
                    raise ScenarioConflict("room binding has no session")
                ScenarioService.bound_release(work,session)
                return session
            release=ScenarioService.require_owned_release(work,principal,request.scenario_id,request.scenario_version)
            session=SessionRecord(session_id="room-"+uuid4().hex,scenario_id=request.scenario_id,
                scenario_version=request.scenario_version,rules_version=request.rules_version)
            self.initialize_room(work,session,principal)
            work.session_bindings.add(SessionBinding(session_id=session.session_id,owner_user_id=principal.user_id,
                request_id=request.request_id,request_hash=request_hash,release_id=release.release_id,
                bundle_hash=release.bundle_hash,scenario_id=session.scenario_id,scenario_version=session.scenario_version,
                rules_version=session.rules_version))
            work.commit()
            return session

    def scenario(self,principal:Principal,session_id:str):
        with self.read_factory() as work:
            self.require_member(work,principal,session_id)
            session=work.sessions.get(session_id)
            return ScenarioService.summary(ScenarioService.bound_release(work,session))

    @staticmethod
    def initialize_room(work: AccessUnitOfWork, session: SessionRecord, owner: Principal) -> None:
        """Server-only hook for B-003 after publication checks, in its transaction.

        INSERT must succeed before owner membership is added. Existing rooms
        cannot be claimed by this hook. It does not commit the caller's work.
        """
        account = work.accounts.get(owner.user_id)
        if account is None or not account.active:
            raise AccessDenied("access denied")
        work.sessions.add(session)
        work.members.save(Member(session_id=session.session_id, user_id=owner.user_id, role="owner"))

    @staticmethod
    def require_member(work: AccessUnitOfWork, principal: Principal, session_id: str,
                       *, owner_only: bool = False) -> Member:
        # All authority reads and writes take this lock first. A later business
        # write must use this SAME work, and must not wait for a model under it.
        if work.sessions.lock(session_id) is None:
            raise AccessDenied("access denied")
        account = work.accounts.get(principal.user_id)
        member = work.members.get(session_id, principal.user_id)
        if account is None or not account.active or member is None or not member.active:
            raise AccessDenied("access denied")
        if owner_only and member.role != "owner":
            raise AccessDenied("access denied")
        return member

    @classmethod
    def require_actor(cls, work: AccessUnitOfWork, principal: Principal, session_id: str,
                      character_id: str) -> ActorContext:
        cls.require_member(work, principal, session_id)
        control = work.controls.get(session_id, character_id)
        if control is None or control.controller_user_id != principal.user_id:
            raise AccessDenied("access denied")
        return ActorContext(user_id=principal.user_id, session_id=session_id, character_id=character_id)

    @staticmethod
    def _target_member(work: AccessUnitOfWork, session_id: str, user_id: str) -> None:
        account = work.accounts.get(user_id)
        member = work.members.get(session_id, user_id)
        if account is None or not account.active or member is None or not member.active:
            raise AccessDenied("access denied")

    def room(self, principal: Principal, session_id: str) -> SessionRecord:
        with self.read_factory() as work:
            self.require_member(work, principal, session_id)
            return work.sessions.get(session_id)

    def members(self, principal: Principal, session_id: str) -> tuple[Member, ...]:
        with self.read_factory() as work:
            self.require_member(work, principal, session_id)
            return work.members.list(session_id)

    def add_member(self, principal: Principal, session_id: str, user_id: str) -> Member:
        with self.work_factory() as work:
            self.require_member(work, principal, session_id, owner_only=True)
            account = work.accounts.get(user_id)
            if account is None or not account.active:
                raise AccessDenied("access denied")
            existing = work.members.get(session_id, user_id)
            if existing is not None and existing.active:
                return existing
            member = Member(session_id=session_id, user_id=user_id, role="player")
            work.members.save(member)
            work.commit()
            return member

    def remove_member(self, principal: Principal, session_id: str, user_id: str) -> None:
        with self.work_factory() as work:
            self.require_member(work, principal, session_id, owner_only=True)
            target = work.members.get(session_id, user_id)
            if target is None or not target.active:
                raise AccessDenied("access denied")
            if target.role == "owner":
                raise AccessConflict("room owner cannot be removed")
            work.controls.release_all(session_id, user_id)
            work.members.save(target.model_copy(update={"active": False}))
            work.commit()

    def create_character(self, principal: Principal, session_id: str, user_id: str) -> CharacterControl:
        with self.work_factory() as work:
            self.require_member(work, principal, session_id, owner_only=True)
            self._target_member(work, session_id, user_id)
            record = CharacterControl(session_id=session_id, character_id="char-" + uuid4().hex,
                                      controller_user_id=user_id)
            work.controls.add(record)
            work.commit()
            return record

    def assign_character(self, principal: Principal, session_id: str, character_id: str,
                         user_id: str | None) -> CharacterControl:
        with self.work_factory() as work:
            self.require_member(work, principal, session_id, owner_only=True)
            control = work.controls.get(session_id, character_id)
            if control is None:
                raise AccessDenied("access denied")
            if user_id is not None:
                self._target_member(work, session_id, user_id)
            work.controls.assign(session_id, character_id, user_id)
            work.commit()
            return control.model_copy(update={"controller_user_id": user_id})

    def my_characters(self, principal: Principal, session_id: str) -> tuple[CharacterControl, ...]:
        with self.read_factory() as work:
            self.require_member(work, principal, session_id)
            return work.controls.for_user(session_id, principal.user_id)
