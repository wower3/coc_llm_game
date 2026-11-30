"""Persistent jobs. Mutations are serialized by their parent room lock."""

from src_test.domain.game.jobs import JobConflict, JobRecord
from .runtime_repository import Repository, decode, encode, operation, version


COLUMNS = ("session_id,job_id,turn_id,kind,status,revision,attempts,max_attempts,available_at,"
           "lease_id,worker_id,lease_until,input_refs,checkpoint_refs,result_refs,error_code")
JSON_COLUMNS = ("input_refs", "checkpoint_refs", "result_refs")


def from_row(row):
    return JobRecord.model_validate({**row, **{key: decode(row[key]) for key in JSON_COLUMNS}})


class MySQLJobs(Repository):
    @operation
    def has_prior_output(self, session_id, turn_id):
        rows = self._execute("SELECT job_id FROM coc_jobs WHERE session_id=%s AND turn_id<>%s "
            "AND kind IN ('narration','publication') AND status NOT IN ('succeeded','cancelled') LIMIT 1 FOR UPDATE",
            (session_id, turn_id), fetch=True)
        return bool(rows)

    @operation
    def untracked(self, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        rows = self._execute("SELECT t.session_id,t.turn_id FROM coc_turns t LEFT JOIN coc_jobs j "
            "ON j.session_id=t.session_id AND j.turn_id=t.turn_id AND j.kind='director' "
            "WHERE j.job_id IS NULL AND t.status IN ('accepted','processing','ready','waiting_input') "
            "ORDER BY t.session_id,t.turn_id LIMIT %s", (limit,), fetch=True)
        return tuple((row["session_id"], row["turn_id"]) for row in rows)

    @operation
    def now(self):
        # Database time is shared by all workers, regardless of host clock skew.
        return int(self._execute("SELECT UNIX_TIMESTAMP() AS now", fetch=True)[0]["now"])

    @operation
    def add(self, record):
        row = record.model_dump()
        for key in JSON_COLUMNS:
            row[key] = encode(row[key])
        keys = COLUMNS.split(",")
        self._execute("INSERT INTO coc_jobs (" + COLUMNS + ") VALUES (" + ",".join(["%s"] * len(keys)) + ")",
                      tuple(row[key] for key in keys))

    @operation
    def get(self, session_id, job_id):
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_jobs WHERE session_id=%s AND job_id=%s FOR UPDATE",
                             (session_id, job_id), fetch=True)
        return from_row(rows[0]) if rows else None

    @operation
    def for_turn(self, session_id, turn_id, kind):
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_jobs WHERE session_id=%s AND turn_id=%s AND kind=%s FOR UPDATE",
                             (session_id, turn_id, kind), fetch=True)
        return from_row(rows[0]) if rows else None

    @operation
    def for_turn_all(self, session_id, turn_id):
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_jobs WHERE session_id=%s AND turn_id=%s ORDER BY kind FOR UPDATE",
                             (session_id, turn_id), fetch=True)
        return tuple(from_row(row) for row in rows)

    @operation
    def save(self, record, *, expected_revision):
        version(expected_revision)
        if record.revision != expected_revision + 1:
            raise JobConflict("job revision must advance once")
        keys = ("status", "revision", "attempts", "available_at", "lease_id", "worker_id", "lease_until",
                "checkpoint_refs", "result_refs", "error_code")
        row = record.model_dump()
        for key in JSON_COLUMNS:
            row[key] = encode(row[key])
        count, _ = self._execute("UPDATE coc_jobs SET " + ",".join(key + "=%s" for key in keys)
            + " WHERE session_id=%s AND job_id=%s AND revision=%s",
            tuple(row[key] for key in keys) + (record.session_id, record.job_id, expected_revision))
        if count != 1:
            raise JobConflict("job revision changed")

    @operation
    def due(self, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        # Discovery deliberately takes no job locks; claim locks room BEFORE job.
        rows = self._execute("SELECT " + COLUMNS + " FROM coc_jobs WHERE ("
            "(status='queued' AND available_at<=UNIX_TIMESTAMP()) OR "
            "(status='running' AND lease_until<=UNIX_TIMESTAMP()) OR "
            "(status='waiting' AND EXISTS (SELECT 1 FROM coc_turns t JOIN coc_confirmations c "
            "ON c.session_id=t.session_id AND c.request_id=t.pending_request_id "
            "WHERE t.session_id=coc_jobs.session_id AND t.turn_id=coc_jobs.turn_id "
            "AND c.decision IS NULL AND c.expires_at<=UNIX_TIMESTAMP()))) "
            "AND (kind<>'director' OR NOT EXISTS (SELECT 1 FROM coc_jobs p "
            "WHERE p.session_id=coc_jobs.session_id AND p.turn_id<>coc_jobs.turn_id "
            "AND p.kind IN ('narration','publication') AND p.status NOT IN ('succeeded','cancelled'))) "
            "ORDER BY available_at,session_id,job_id LIMIT %s", (limit,), fetch=True)
        return tuple(from_row(row) for row in rows)
