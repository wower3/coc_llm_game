"""One locked, authorized entry snapshot instead of competing same-room reads."""
from src_test.domain.game.entry_view import EntryView
from .opening_service import OpeningService
from .session_service import SessionService
from .harness.case_status import case_status_in


class EntryService:
    def __init__(self, work_factory, *, opening_status_in=None):
        self.work_factory=work_factory
        self.opening_status_in=opening_status_in or OpeningService.status_from_locked

    def get(self, actor, session_id):
        with self.work_factory() as work:
            SessionService.require_member(work,actor,session_id)
            session=work.sessions.get(session_id)
            controls=work.controls.for_user(session_id,actor.user_id)
            members=work.members.list(session_id)
            if len(controls)>100 or len(members)>100:
                raise ValueError("entry capacity exceeded")
            if any(row.controller_user_id!=actor.user_id for row in controls):
                raise ValueError("entry controls scope disagrees")
            return EntryView(session=session,controls=controls,members=members,
                opening=self.opening_status_in(work,session),case_status=case_status_in(work,session_id))
