"""Room-scoped command identity, lifecycle CAS and persistent active-turn slots."""

from src_test.domain.game.turns import ConfirmationRecord, RoomBusy, TurnConflict, TurnRecord
from .runtime_repository import Repository, decode, encode, operation, version


TURN_COLUMNS = ("session_id,turn_id,command_id,user_id,character_id,expected_state_version,message,"
                "request_hash,status,revision,execution_id,pending_request_id,result_state_version")


def turn_from_row(row):
    value = dict(row)
    command = {key: value.pop(key) for key in ("command_id", "expected_state_version", "message")}
    return TurnRecord.model_validate({**value, "command": command})


class MySQLTurns(Repository):
    @operation
    def player_actions(self, session_id, user_id, *, limit, offset):
        rows = self._execute("SELECT turn_id,command_id,character_id,expected_state_version AS base_state_version,"
            "message AS text,created_at FROM coc_turns WHERE session_id=%s AND user_id=%s "
            "AND turn_id NOT LIKE 'post-combat-%%' "
            "ORDER BY created_at DESC,turn_id DESC LIMIT %s OFFSET %s", (session_id, user_id, limit, offset), fetch=True)
        return tuple({**{key: value for key, value in row.items() if key != "created_at"},
                      "submitted_at": row["created_at"].isoformat(timespec="microseconds")} for row in rows)

    @operation
    def recent_for_user(self, session_id, user_id, *, limit, offset):
        rows = self._execute("SELECT " + TURN_COLUMNS + " FROM coc_turns WHERE session_id=%s AND user_id=%s "
                             "ORDER BY created_at DESC, turn_id DESC LIMIT %s OFFSET %s",
                             (session_id, user_id, limit, offset), fetch=True)
        return tuple(turn_from_row(row) for row in rows)

    @operation
    def has_history(self, session_id: str) -> bool:
        return bool(self._execute("SELECT 1 FROM coc_turns WHERE session_id=%s LIMIT 1", (session_id,), fetch=True))

    @operation
    def add(self, record: TurnRecord):
        row = record.model_dump()
        row.update(row.pop("command"))
        keys = TURN_COLUMNS.split(",")
        self._execute("INSERT INTO coc_turns (" + TURN_COLUMNS + ") VALUES (" + ",".join(["%s"] * len(keys)) + ")",
                      tuple(row[key] for key in keys))

    @operation
    def get(self, session_id, turn_id):
        rows = self._execute("SELECT " + TURN_COLUMNS + " FROM coc_turns WHERE session_id=%s AND turn_id=%s FOR UPDATE",
                             (session_id, turn_id), fetch=True)
        return turn_from_row(rows[0]) if rows else None

    @operation
    def by_command(self, session_id, command_id):
        rows = self._execute("SELECT " + TURN_COLUMNS + " FROM coc_turns WHERE session_id=%s AND command_id=%s FOR UPDATE",
                             (session_id, command_id), fetch=True)
        return turn_from_row(rows[0]) if rows else None

    @operation
    def active(self, session_id):
        rows = self._execute("SELECT active_turn_id FROM coc_room_turns WHERE session_id=%s FOR UPDATE",
                             (session_id,), fetch=True)
        if not rows or rows[0]["active_turn_id"] is None:
            return None
        return self.get(session_id, rows[0]["active_turn_id"])

    @operation
    def save(self, record: TurnRecord, *, expected_revision: int):
        version(expected_revision)
        if record.revision != expected_revision + 1:
            raise TurnConflict("turn revision must advance once")
        changed, _ = self._execute(
            "UPDATE coc_turns SET status=%s,revision=%s,execution_id=%s,pending_request_id=%s,result_state_version=%s "
            "WHERE session_id=%s AND turn_id=%s AND revision=%s",
            (record.status, record.revision, record.execution_id, record.pending_request_id, record.result_state_version,
             record.session_id, record.turn_id, expected_revision))
        if changed != 1:
            raise TurnConflict("turn revision changed")

    @operation
    def claim_slot(self, session_id, turn_id):
        rows = self._execute("SELECT active_turn_id FROM coc_room_turns WHERE session_id=%s FOR UPDATE", (session_id,), fetch=True)
        if not rows:
            self._execute("INSERT INTO coc_room_turns (session_id,active_turn_id) VALUES (%s,%s)", (session_id, turn_id))
        else:
            changed, _ = self._execute("UPDATE coc_room_turns SET active_turn_id=%s WHERE session_id=%s AND active_turn_id IS NULL",
                                       (turn_id, session_id))
            if changed != 1:
                raise RoomBusy("room has an active turn")

    @operation
    def release_slot(self, session_id, turn_id):
        changed, _ = self._execute("UPDATE coc_room_turns SET active_turn_id=NULL WHERE session_id=%s AND active_turn_id=%s",
                                   (session_id, turn_id))
        if changed != 1:
            raise TurnConflict("turn no longer owns the room slot")


class MySQLConfirmations(Repository):
    @operation
    def add(self, record: ConfirmationRecord):
        row = record.model_dump()
        row["private_payload"] = encode(row["private_payload"])
        keys = tuple(row)
        self._execute("INSERT INTO coc_confirmations (" + ",".join(keys) + ") VALUES (" + ",".join(["%s"] * len(keys)) + ")",
                      tuple(row[key] for key in keys))

    @operation
    def get(self, session_id, request_id):
        rows = self._execute("SELECT session_id,turn_id,request_id,user_id,character_id,expected_state_version,"
                             "public_prompt,private_payload,expires_at,decision,answered_at FROM coc_confirmations "
                             "WHERE session_id=%s AND request_id=%s FOR UPDATE", (session_id, request_id), fetch=True)
        return ConfirmationRecord.model_validate({**rows[0], "private_payload": decode(rows[0]["private_payload"])}) if rows else None

    @operation
    def answer(self, record: ConfirmationRecord):
        if record.decision is None or record.answered_at is None:
            raise TurnConflict("confirmation needs an answer")
        changed, _ = self._execute("UPDATE coc_confirmations SET decision=%s,answered_at=%s "
                                   "WHERE session_id=%s AND request_id=%s AND turn_id=%s AND decision IS NULL",
            (record.decision, record.answered_at, record.session_id, record.request_id, record.turn_id))
        if changed != 1:
            raise TurnConflict("confirmation already answered")

    @operation
    def for_turn(self, session_id, turn_id):
        rows = self._execute("SELECT session_id,turn_id,request_id,user_id,character_id,expected_state_version,"
                             "public_prompt,private_payload,expires_at,decision,answered_at FROM coc_confirmations "
                             "WHERE session_id=%s AND turn_id=%s ORDER BY created_at,request_id",
                             (session_id, turn_id), fetch=True)
        return tuple(ConfirmationRecord.model_validate({**row, "private_payload": decode(row["private_payload"])}) for row in rows)
