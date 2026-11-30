"""Test-only commit faults restricted to the current owned random namespace."""

import re

import pymysql

from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork


FAULTS = (None, "disconnect_before_settlement", "lose_settlement_reply", "exit_after_settlement", "exit_after_output")


class CommitFaultConnection:
    def __init__(self, connection, fault, armed, checkpoint):
        self.connection, self.fault, self.armed, self.checkpoint = connection, fault, armed, checkpoint

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def commit(self):
        if not self.armed():
            return self.connection.commit()
        if self.fault == "disconnect_before_settlement":
            self.connection.close()  # Real socket close; the server rolls the open transaction back.
            return self.connection.commit()
        self.connection.commit()
        if self.fault == "lose_settlement_reply":
            self.connection.close()
            raise pymysql.OperationalError(2013, "test-only lost response after server commit")
        self.checkpoint(72 if self.fault=="exit_after_settlement" else 74)


class RecoveryWork(MySQLUnitOfWork):
    def __init__(self, factory, *, namespace, target_room, fault=None, checkpoint=None, active=None):
        if not re.fullmatch(r"coc_test_[a-f0-9]{16}_", namespace.prefix) or fault not in FAULTS:
            raise ValueError("recovery faults require an owned test namespace and known mode")
        super().__init__(factory, namespace=namespace)
        self.target_room, self.fault, self.checkpoint, self.active = target_room, fault, checkpoint, active
        self.armed = False

    def __enter__(self):
        super().__enter__()
        if self.active is not None:
            self.active[0] += 1
        if self.fault:
            self._connection = CommitFaultConnection(self._connection, self.fault, lambda:self.armed, self.checkpoint)
            append_event, append_message = self.events.append, self.outbox.append
            def event(row):
                result = append_event(row)
                if (row.session_id==self.target_room and row.payload.get("record_type")=="settlement_receipt"
                        and self.fault != "exit_after_output"):
                    self.armed = True
                return result
            def message(row):
                result = append_message(row)
                if row.session_id==self.target_room and self.fault=="exit_after_output":
                    self.armed = True
                return result
            self.events.append, self.outbox.append = event, message
        return self

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            if self.active is not None:
                self.active[0] -= 1
