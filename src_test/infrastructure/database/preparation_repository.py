"""Preparation has no foreign key or mutation path into live game state."""

from src_test.domain.scenario.preparation import PreparationConflict, PreparationResult, PreparationTask
from .runtime_repository import Repository, decode, encode, operation, page, version


class MySQLPreparations(Repository):
    @operation
    def now(self):
        return int(self._execute("SELECT UNIX_TIMESTAMP() AS now", fetch=True)[0]["now"])

    @operation
    def owner(self, task_id):
        rows = self._execute("SELECT owner_user_id FROM coc_preparation_tasks WHERE task_id=%s", (task_id,), fetch=True)
        return rows[0]["owner_user_id"] if rows else None

    @operation
    def add(self, record):
        self._execute("INSERT INTO coc_preparation_tasks "
            "(task_id,owner_user_id,request_id,request_hash,status,revision,available_at,lease_until,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (record.task_id, record.owner_user_id, record.request.request_id,
                record.request_hash, record.status, record.revision, record.available_at, record.lease_until,
                encode(record.model_dump(mode="json"))))

    @operation
    def get(self, task_id):
        rows = self._execute("SELECT payload FROM coc_preparation_tasks WHERE task_id=%s FOR UPDATE", (task_id,), fetch=True)
        return PreparationTask.model_validate(decode(rows[0]["payload"])) if rows else None

    @operation
    def by_request(self, owner, request_id):
        rows = self._execute("SELECT payload FROM coc_preparation_tasks WHERE owner_user_id=%s AND request_id=%s FOR UPDATE",
                             (owner, request_id), fetch=True)
        return PreparationTask.model_validate(decode(rows[0]["payload"])) if rows else None

    @operation
    def list(self,owner,*,after_id='',limit=50):
        page(limit)
        rows=self._execute('SELECT payload FROM coc_preparation_tasks WHERE owner_user_id=%s AND task_id>%s '
            'ORDER BY task_id LIMIT %s',(owner,after_id,limit),fetch=True)
        return tuple(PreparationTask.model_validate(decode(r['payload'])) for r in rows)

    @operation
    def save(self, record, *, expected_revision):
        version(expected_revision)
        if record.revision != expected_revision + 1:
            raise PreparationConflict("preparation revision must advance once")
        count, _ = self._execute("UPDATE coc_preparation_tasks SET status=%s,revision=%s,available_at=%s,lease_until=%s,payload=%s "
            "WHERE task_id=%s AND owner_user_id=%s AND request_id=%s AND request_hash=%s AND revision=%s",
            (record.status, record.revision, record.available_at, record.lease_until, encode(record.model_dump(mode="json")),
             record.task_id, record.owner_user_id, record.request.request_id, record.request_hash, expected_revision))
        if count != 1:
            raise PreparationConflict("preparation revision or immutable input changed")

    @operation
    def due(self, *, limit=20):
        page(limit)
        rows = self._execute("SELECT task_id FROM coc_preparation_tasks WHERE "
            "(status='queued' AND available_at<=UNIX_TIMESTAMP()) OR "
            "(status='processing' AND lease_until<=UNIX_TIMESTAMP()) "
            "ORDER BY available_at,task_id LIMIT %s", (limit,), fetch=True)
        return tuple(row["task_id"] for row in rows)

    @operation
    def result(self, task_id, step_key):
        rows = self._execute("SELECT task_id,step_key,lease_id,content_hash,payload FROM coc_preparation_results "
            "WHERE task_id=%s AND step_key=%s", (task_id, step_key), fetch=True)
        return PreparationResult.model_validate({**rows[0], "payload": decode(rows[0]["payload"])}) if rows else None

    @operation
    def results(self, task_id):
        rows = self._execute("SELECT task_id,step_key,lease_id,content_hash,payload FROM coc_preparation_results "
            "WHERE task_id=%s ORDER BY step_key", (task_id,), fetch=True)
        return tuple(PreparationResult.model_validate({**row, "payload": decode(row["payload"])}) for row in rows)

    @operation
    def add_result(self, result):
        self._execute("INSERT INTO coc_preparation_results (task_id,step_key,lease_id,content_hash,payload) VALUES (%s,%s,%s,%s,%s)",
            (result.task_id, result.step_key, result.lease_id, result.content_hash, encode(result.payload)))
