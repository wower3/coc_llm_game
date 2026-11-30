"""Explicit-commit MySQL Unit of Work; normal exit defaults to rollback."""

from src_test.domain.game.storage import RollbackOnlyError, TransactionStateError

from .runtime_repository import MySQLEvents, MySQLOutbox, MySQLSessions, MySQLStates
from .namespace import RuntimeNamespace
from .access_repository import MySQLAccounts, MySQLAuthSessions, MySQLMembers, MySQLControls
from .turn_repository import MySQLTurns, MySQLConfirmations
from .check_repository import MySQLChecks
from .job_repository import MySQLJobs
from .preparation_repository import MySQLPreparations
from .release_repository import MySQLReleases, MySQLSessionBindings
from .authoring_repository import MySQLAuthoring


class MySQLUnitOfWork:
    def __init__(self, connection_factory, *, namespace: RuntimeNamespace = RuntimeNamespace()):
        self._factory = connection_factory
        self.namespace = namespace
        self._connection = None
        self._state = "new"
        self._rollback_only = False

    def __enter__(self):
        if self._state != "new":
            raise TransactionStateError("unit of work can only be entered once")
        self._state = "entering"
        try:
            self._connection = self._factory()
            self._connection.autocommit(False)
            self._connection.begin()
        except Exception:
            self._state = "closed"
            if self._connection is not None:
                self._connection.close()
            raise
        self._state = "open"
        self.sessions = MySQLSessions(self)
        self.states = MySQLStates(self)
        self.events = MySQLEvents(self)
        self.outbox = MySQLOutbox(self)
        self.accounts = MySQLAccounts(self)
        self.auth_sessions = MySQLAuthSessions(self)
        self.members = MySQLMembers(self)
        self.controls = MySQLControls(self)
        self.turns = MySQLTurns(self)
        self.confirmations = MySQLConfirmations(self)
        self.checks = MySQLChecks(self)
        self.jobs = MySQLJobs(self)
        self.preparations = MySQLPreparations(self)
        self.releases = MySQLReleases(self)
        self.session_bindings = MySQLSessionBindings(self)
        self.authoring = MySQLAuthoring(self)
        return self

    def _require_open(self):
        if self._state != "open":
            raise TransactionStateError("transaction is not open")
        if self._rollback_only:
            raise RollbackOnlyError("a repository operation failed; transaction must roll back")

    def commit(self):
        self._require_open()
        try:
            self._connection.commit()
        except Exception:
            self._rollback_only = True
            raise
        self._state = "committed"

    def mark_rollback_only(self):
        if self._state != "open":
            raise TransactionStateError("transaction is not open")
        self._rollback_only = True

    def rollback(self):
        if self._state != "open":
            raise TransactionStateError("transaction is not open")
        try:
            self._connection.rollback()
        finally:
            self._state = "rolled_back"

    def __exit__(self, exc_type, exc, traceback):
        cleanup_error = None
        try:
            if self._state == "open":
                try:
                    self._connection.rollback()
                except Exception as error:
                    # A disconnected socket may fail rollback too. Preserve the
                    # original query/commit error (including ambiguous commits).
                    cleanup_error = error
        finally:
            self._state = "closed"
            if self._connection is not None:
                try:
                    self._connection.close()
                except Exception as error:
                    if cleanup_error is None:
                        cleanup_error = error
        if exc is None and cleanup_error is not None:
            raise cleanup_error
        return False
