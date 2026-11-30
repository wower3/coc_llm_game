"""Append-only calculation results; only application markers can change."""

from src_test.domain.game.checks import CheckConflict, CheckRecord
from .runtime_repository import Repository, decode, encode, operation, version


COLUMNS = ",".join("`" + key + "`" for key in (
    "sequence,session_id,turn_id,check_id,user_id,character_id,rules_version,base_state_version,"
    "character_version,request,request_hash,outcome,applied_state_version").split(","))


def record_from_row(row):
    return CheckRecord.model_validate({**row, "request": decode(row["request"]), "outcome": decode(row["outcome"])})


class MySQLChecks(Repository):
    @operation
    def get(self, session_id, check_id):
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_checks WHERE session_id=%s AND check_id=%s",
                             (session_id, check_id), fetch=True)
        return record_from_row(rows[0]) if rows else None

    @operation
    def add(self, record: CheckRecord):
        if record.sequence is not None or record.applied_state_version is not None:
            raise CheckConflict("check sequence and application are assigned by storage")
        row = record.model_dump(mode="json")
        row.pop("sequence")
        row["action_id"] = record.request.action_id
        row["request"], row["outcome"] = encode(row["request"]), encode(row["outcome"])
        keys = tuple(row)
        _, sequence = self._execute("INSERT INTO coc_checks (" + ",".join("`" + key + "`" for key in keys) + ") VALUES (" +
                                    ",".join(["%s"] * len(keys)) + ")", tuple(row[key] for key in keys))
        return record.model_copy(update={"sequence": sequence})

    @operation
    def by_action(self, session_id, turn_id, action_id):
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_checks WHERE session_id=%s AND turn_id=%s AND action_id=%s FOR UPDATE",
                             (session_id, turn_id, action_id), fetch=True)
        return record_from_row(rows[0]) if rows else None

    @operation
    def for_turn(self, session_id, turn_id):
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_checks WHERE session_id=%s AND turn_id=%s ORDER BY sequence FOR UPDATE",
                             (session_id, turn_id), fetch=True)
        return tuple(record_from_row(row) for row in rows)

    @operation
    def mark_applied(self, session_id, check_id, state_version):
        version(state_version)
        changed, _ = self._execute("UPDATE coc_checks SET applied_state_version=%s "
                                   "WHERE session_id=%s AND check_id=%s AND applied_state_version IS NULL",
                                   (state_version, session_id, check_id))
        if changed != 1:
            raise CheckConflict("check was already applied or does not exist")
