"""Parameterized runtime repositories, owned by a single Unit of Work."""

from functools import wraps
import json

from src_test.domain.game.storage import GameEventRecord, OutboxRecord, SessionRecord, StateRecord, VersionConflict


def operation(method):
    @wraps(method)
    def checked(self, *args, **kwargs):
        self._uow._require_open()
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self._uow._rollback_only = True
            raise
    return checked


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)


def decode(value):
    return json.loads(value)


def page(limit: int, after_sequence: int = 0) -> None:
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")
    if type(after_sequence) is not int or after_sequence < 0:
        raise ValueError("after_sequence must be a nonnegative integer")


def version(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("expected_version must be a nonnegative integer")


class Repository:
    def __init__(self, uow):
        self._uow = uow

    def _execute(self, sql, parameters=(), *, fetch=False):
        with self._uow._connection.cursor() as cursor:
            cursor.execute(self._uow.namespace.render(sql), parameters)
            if fetch:
                return cursor.fetchall()
            return cursor.rowcount, cursor.lastrowid


class MySQLSessions(Repository):
    def __init__(self, uow):
        super().__init__(uow)
        # Only rows already locked by this transaction, never a cross-request cache.
        self._locked = {}

    @operation
    def add(self, record: SessionRecord) -> None:
        self._execute(
            "INSERT INTO coc_sessions (session_id,scenario_id,scenario_version,rules_version,state_version) "
            "VALUES (%s,%s,%s,%s,%s)",
            (record.session_id, record.scenario_id, record.scenario_version, record.rules_version, record.state_version),
        )
        self._locked[record.session_id] = record

    @operation
    def get(self, session_id: str) -> SessionRecord | None:
        if session_id in self._locked:
            return self._locked[session_id]
        rows = self._execute(
            "SELECT session_id,scenario_id,scenario_version,rules_version,state_version "
            "FROM coc_sessions WHERE session_id=%s", (session_id,), fetch=True,
        )
        return SessionRecord.model_validate(rows[0]) if rows else None

    @operation
    def lock(self, session_id: str) -> SessionRecord | None:
        if session_id in self._locked:
            return self._locked[session_id]
        rows = self._execute(
            "SELECT session_id,scenario_id,scenario_version,rules_version,state_version "
            "FROM coc_sessions WHERE session_id=%s FOR UPDATE", (session_id,), fetch=True,
        )
        if rows:
            record = SessionRecord.model_validate(rows[0])
            self._locked[session_id] = record
            return record
        return None

    @operation
    def advance_version(self, session_id: str, expected_version: int) -> int:
        version(expected_version)
        changed, _ = self._execute(
            "UPDATE coc_sessions SET state_version=state_version+1 "
            "WHERE session_id=%s AND state_version=%s", (session_id, expected_version),
        )
        if changed != 1:
            raise VersionConflict("session version changed or session does not exist")
        if session_id in self._locked:
            self._locked[session_id] = self._locked[session_id].model_copy(update={"state_version": expected_version+1})
        return expected_version + 1


class MySQLStates(Repository):
    @operation
    def list(self, session_id, namespace, *, after_entity_id="", limit=100):
        page(limit)
        if not isinstance(after_entity_id, str) or len(after_entity_id) > 128:
            raise ValueError("invalid state cursor")
        rows = self._execute(
            "SELECT session_id,namespace,entity_id,version,payload FROM coc_state_records "
            "WHERE session_id=%s AND namespace=%s AND entity_id>%s ORDER BY entity_id LIMIT %s",
            (session_id, namespace, after_entity_id, limit), fetch=True)
        return tuple(StateRecord.model_validate({**row, "payload": decode(row["payload"])}) for row in rows)

    @operation
    def get(self, session_id, namespace, entity_id, *, for_update=False) -> StateRecord | None:
        if type(for_update) is not bool:
            raise ValueError("for_update must be boolean")
        rows = self._execute(
            "SELECT session_id,namespace,entity_id,version,payload FROM coc_state_records "
            "WHERE session_id=%s AND namespace=%s AND entity_id=%s" + (" FOR UPDATE" if for_update else ""),
            (session_id, namespace, entity_id), fetch=True,
        )
        if not rows:
            return None
        return StateRecord.model_validate({**rows[0], "payload": decode(rows[0]["payload"])})

    @operation
    def put(self, session_id, namespace, entity_id, payload, *, expected_version=None) -> StateRecord:
        if expected_version is not None:
            version(expected_version)
        next_version = 0 if expected_version is None else expected_version + 1
        record = StateRecord(session_id=session_id, namespace=namespace, entity_id=entity_id,
                             version=next_version, payload=payload)
        encoded = encode(record.payload)
        if expected_version is None:
            self._execute(
                "INSERT INTO coc_state_records (session_id,namespace,entity_id,version,payload) "
                "VALUES (%s,%s,%s,%s,%s)",
                (session_id, namespace, entity_id, next_version, encoded),
            )
        else:
            changed, _ = self._execute(
                "UPDATE coc_state_records SET payload=%s,version=version+1 "
                "WHERE session_id=%s AND namespace=%s AND entity_id=%s AND version=%s",
                (encoded, session_id, namespace, entity_id, expected_version),
            )
            if changed != 1:
                raise VersionConflict("state version changed or record does not exist")
        return record


class MySQLEvents(Repository):
    @staticmethod
    def _record(row):
        return GameEventRecord.model_validate(
            {**row, "payload": decode(row["payload"]), "evidence": decode(row["evidence"])})

    @operation
    def get(self, session_id, event_id):
        rows = self._execute(
            "SELECT sequence,session_id,event_id,state_version,category,payload,definition_id,turn_id,evidence "
            "FROM coc_game_events WHERE session_id=%s AND event_id=%s",
            (session_id, event_id), fetch=True)
        return self._record(rows[0]) if rows else None

    @operation
    def recent(self, session_id, *, limit=100):
        page(limit)
        rows = self._execute(
            "SELECT sequence,session_id,event_id,state_version,category,payload,definition_id,turn_id,evidence "
            "FROM coc_game_events WHERE session_id=%s ORDER BY sequence DESC LIMIT %s",
            (session_id, limit), fetch=True)
        return tuple(self._record(row) for row in reversed(rows))

    @operation
    def append(self, record: GameEventRecord) -> GameEventRecord:
        if record.sequence is not None:
            raise ValueError("event sequence is assigned by storage")
        _, sequence = self._execute(
            "INSERT INTO coc_game_events "
            "(session_id,event_id,state_version,category,payload,definition_id,turn_id,evidence) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (record.session_id, record.event_id, record.state_version, record.category,
             encode(record.payload), record.definition_id, record.turn_id,
             encode([item.model_dump(mode="json") for item in record.evidence])),
        )
        return record.model_copy(update={"sequence": sequence})

    @operation
    def list(self, session_id, *, after_sequence=0, limit=100) -> tuple[GameEventRecord, ...]:
        page(limit, after_sequence)
        rows = self._execute(
            "SELECT sequence,session_id,event_id,state_version,category,payload,definition_id,turn_id,evidence "
            "FROM coc_game_events WHERE session_id=%s AND sequence>%s ORDER BY sequence LIMIT %s",
            (session_id, after_sequence, limit), fetch=True,
        )
        return tuple(GameEventRecord.model_validate(
            {**row, "payload": decode(row["payload"]), "evidence": decode(row["evidence"])}
        ) for row in rows)


class MySQLOutbox(Repository):
    @operation
    def list(self, session_id, *, after_sequence=0, limit=100):
        page(limit, after_sequence)
        rows = self._execute(
            "SELECT sequence,session_id,message_id,topic,payload,audience FROM coc_outbox "
            "WHERE session_id=%s AND sequence>%s ORDER BY sequence LIMIT %s",
            (session_id, after_sequence, limit), fetch=True)
        return tuple(OutboxRecord.model_validate({**row, "payload": decode(row["payload"]),
            "audience": decode(row["audience"])}) for row in rows)

    @operation
    def mark_published(self, session_id, message_id):
        if self.get(session_id, message_id) is None:
            raise VersionConflict("outbox message is absent")
        self._execute("UPDATE coc_outbox SET published_at=COALESCE(published_at,CURRENT_TIMESTAMP(6)) "
            "WHERE session_id=%s AND message_id=%s", (session_id, message_id))

    @operation
    def get(self, session_id, message_id):
        rows = self._execute("SELECT sequence,session_id,message_id,topic,payload,audience FROM coc_outbox "
            "WHERE session_id=%s AND message_id=%s", (session_id, message_id), fetch=True)
        return OutboxRecord.model_validate({**rows[0], "payload": decode(rows[0]["payload"]),
            "audience": decode(rows[0]["audience"])}) if rows else None

    @operation
    def append(self, record: OutboxRecord) -> OutboxRecord:
        if record.sequence is not None:
            raise ValueError("outbox sequence is assigned by storage")
        _, sequence = self._execute(
            "INSERT INTO coc_outbox (session_id,message_id,topic,payload,audience) VALUES (%s,%s,%s,%s,%s)",
            (record.session_id, record.message_id, record.topic, encode(record.payload), encode(record.audience)),
        )
        return record.model_copy(update={"sequence": sequence})

    @operation
    def pending(self, session_id, *, limit=100) -> tuple[OutboxRecord, ...]:
        page(limit)
        rows = self._execute(
            "SELECT sequence,session_id,message_id,topic,payload,audience FROM coc_outbox "
            "WHERE session_id=%s AND published_at IS NULL ORDER BY sequence LIMIT %s",
            (session_id, limit), fetch=True,
        )
        return tuple(OutboxRecord.model_validate(
            {**row, "payload": decode(row["payload"]), "audience": decode(row["audience"])}
        ) for row in rows)
