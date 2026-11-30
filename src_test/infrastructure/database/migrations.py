"""Versioned MySQL DDL, checksums and repeatable forward migration.

MySQL DDL commits implicitly. A failed version stays unrecorded and its
idempotent CREATE statements can be retried; this is not transactional DDL.
"""

from dataclasses import dataclass
from hashlib import sha256
import json

from .namespace import RuntimeNamespace


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class TableDefinition:
    suffix: str
    sql: str
    columns: tuple[str, ...]
    unique_keys: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Migration:
    version: str
    tables: tuple[TableDefinition, ...]

    @property
    def checksum(self) -> str:
        content = {"version": self.version, "tables": [
            {"suffix": t.suffix, "sql": t.sql, "columns": t.columns, "unique_keys": t.unique_keys}
            for t in self.tables
        ]}
        return sha256(json.dumps(content, sort_keys=True).encode("utf-8")).hexdigest()


LEDGER = TableDefinition(
    "schema_migrations",
    """CREATE TABLE IF NOT EXISTS coc_schema_migrations (
        version VARCHAR(64) NOT NULL PRIMARY KEY,
        checksum CHAR(64) NOT NULL,
        applied_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
    ("version", "checksum", "applied_at"), (("version",),),
)

INITIAL = Migration("0001_runtime_base", (
    TableDefinition("sessions", """CREATE TABLE IF NOT EXISTS coc_sessions (
        session_id VARCHAR(128) NOT NULL PRIMARY KEY,
        scenario_id VARCHAR(96) NOT NULL,
        scenario_version VARCHAR(128) NOT NULL,
        rules_version VARCHAR(128) NOT NULL,
        state_version BIGINT UNSIGNED NOT NULL DEFAULT 0,
        created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "scenario_id", "scenario_version", "rules_version", "state_version", "created_at"),
        (("session_id",),)),
    TableDefinition("state_records", """CREATE TABLE IF NOT EXISTS coc_state_records (
        session_id VARCHAR(128) NOT NULL,
        namespace VARCHAR(32) NOT NULL,
        entity_id VARCHAR(128) NOT NULL,
        version BIGINT UNSIGNED NOT NULL DEFAULT 0,
        payload JSON NOT NULL,
        PRIMARY KEY (session_id,namespace,entity_id),
        CONSTRAINT fk_coc_states_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "namespace", "entity_id", "version", "payload"),
        (("session_id", "namespace", "entity_id"),)),
    TableDefinition("game_events", """CREATE TABLE IF NOT EXISTS coc_game_events (
        sequence BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        event_id VARCHAR(128) NOT NULL,
        state_version BIGINT UNSIGNED NOT NULL,
        category VARCHAR(32) NOT NULL,
        payload JSON NOT NULL,
        definition_id VARCHAR(96) NULL,
        turn_id VARCHAR(128) NULL,
        evidence JSON NOT NULL,
        created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        UNIQUE KEY uq_coc_event_id (session_id,event_id),
        CONSTRAINT fk_coc_events_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("sequence", "session_id", "event_id", "state_version", "category", "payload",
         "definition_id", "turn_id", "evidence", "created_at"),
        (("sequence",), ("session_id", "event_id"))),
    TableDefinition("outbox", """CREATE TABLE IF NOT EXISTS coc_outbox (
        sequence BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        message_id VARCHAR(128) NOT NULL,
        topic VARCHAR(128) NOT NULL,
        payload JSON NOT NULL,
        audience JSON NOT NULL,
        created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        published_at TIMESTAMP(6) NULL,
        UNIQUE KEY uq_coc_message_id (session_id,message_id),
        CONSTRAINT fk_coc_outbox_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("sequence", "session_id", "message_id", "topic", "payload", "audience", "created_at", "published_at"),
        (("sequence",), ("session_id", "message_id"))),
))

ACCESS = Migration("0002_identity_and_room_access", (
    TableDefinition("users", """CREATE TABLE IF NOT EXISTS coc_users (
        user_id VARCHAR(128) NOT NULL PRIMARY KEY,
        login VARCHAR(128) NOT NULL,
        password_hash VARCHAR(256) NOT NULL,
        active BOOLEAN NOT NULL DEFAULT TRUE,
        UNIQUE KEY uq_coc_login (login)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("user_id", "login", "password_hash", "active"), (("user_id",), ("login",))),
    TableDefinition("auth_sessions", """CREATE TABLE IF NOT EXISTS coc_auth_sessions (
        token_digest CHAR(64) NOT NULL PRIMARY KEY,
        user_id VARCHAR(128) NOT NULL,
        expires_at BIGINT UNSIGNED NOT NULL,
        CONSTRAINT fk_coc_auth_user FOREIGN KEY (user_id) REFERENCES coc_users(user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("token_digest", "user_id", "expires_at"), (("token_digest",),)),
    TableDefinition("room_members", """CREATE TABLE IF NOT EXISTS coc_room_members (
        session_id VARCHAR(128) NOT NULL,
        user_id VARCHAR(128) NOT NULL,
        role VARCHAR(16) NOT NULL,
        active BOOLEAN NOT NULL DEFAULT TRUE,
        PRIMARY KEY (session_id,user_id),
        CONSTRAINT fk_coc_members_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id),
        CONSTRAINT fk_coc_members_user FOREIGN KEY (user_id) REFERENCES coc_users(user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "user_id", "role", "active"), (("session_id", "user_id"),)),
    TableDefinition("character_controls", """CREATE TABLE IF NOT EXISTS coc_character_controls (
        session_id VARCHAR(128) NOT NULL,
        character_id VARCHAR(128) NOT NULL,
        controller_user_id VARCHAR(128) NULL,
        PRIMARY KEY (session_id,character_id),
        CONSTRAINT fk_coc_controls_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id),
        CONSTRAINT fk_coc_controls_member FOREIGN KEY (session_id,controller_user_id)
            REFERENCES coc_room_members(session_id,user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "character_id", "controller_user_id"), (("session_id", "character_id"),)),
))

TURNS = Migration("0003_turn_coordination", (
    TableDefinition("turns", """CREATE TABLE IF NOT EXISTS coc_turns (
        session_id VARCHAR(128) NOT NULL,
        turn_id VARCHAR(128) NOT NULL,
        command_id VARCHAR(128) NOT NULL,
        user_id VARCHAR(128) NOT NULL,
        character_id VARCHAR(128) NOT NULL,
        expected_state_version BIGINT UNSIGNED NOT NULL,
        message TEXT NOT NULL,
        request_hash CHAR(64) NOT NULL,
        status VARCHAR(24) NOT NULL,
        revision BIGINT UNSIGNED NOT NULL,
        execution_id VARCHAR(128) NULL,
        pending_request_id VARCHAR(128) NULL,
        result_state_version BIGINT UNSIGNED NULL,
        created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        PRIMARY KEY (session_id,turn_id),
        UNIQUE KEY uq_coc_command (session_id,command_id),
        CONSTRAINT fk_coc_turn_member FOREIGN KEY (session_id,user_id) REFERENCES coc_room_members(session_id,user_id),
        CONSTRAINT fk_coc_turn_character FOREIGN KEY (session_id,character_id) REFERENCES coc_character_controls(session_id,character_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "turn_id", "command_id", "user_id", "character_id", "expected_state_version", "message",
         "request_hash", "status", "revision", "execution_id", "pending_request_id", "result_state_version", "created_at"),
        (("session_id", "turn_id"), ("session_id", "command_id"))),
    TableDefinition("room_turns", """CREATE TABLE IF NOT EXISTS coc_room_turns (
        session_id VARCHAR(128) NOT NULL PRIMARY KEY,
        active_turn_id VARCHAR(128) NULL,
        CONSTRAINT fk_coc_slot_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id),
        CONSTRAINT fk_coc_slot_turn FOREIGN KEY (session_id,active_turn_id) REFERENCES coc_turns(session_id,turn_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "active_turn_id"), (("session_id",),)),
    TableDefinition("confirmations", """CREATE TABLE IF NOT EXISTS coc_confirmations (
        session_id VARCHAR(128) NOT NULL,
        request_id VARCHAR(128) NOT NULL,
        turn_id VARCHAR(128) NOT NULL,
        user_id VARCHAR(128) NOT NULL,
        character_id VARCHAR(128) NOT NULL,
        expected_state_version BIGINT UNSIGNED NOT NULL,
        public_prompt TEXT NOT NULL,
        private_payload JSON NOT NULL,
        expires_at BIGINT UNSIGNED NOT NULL,
        decision VARCHAR(16) NULL,
        answered_at BIGINT UNSIGNED NULL,
        created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        PRIMARY KEY (session_id,request_id),
        CONSTRAINT fk_coc_confirmation_turn FOREIGN KEY (session_id,turn_id) REFERENCES coc_turns(session_id,turn_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "request_id", "turn_id", "user_id", "character_id", "expected_state_version",
         "public_prompt", "private_payload", "expires_at", "decision", "answered_at", "created_at"), (("session_id", "request_id"),)),
))

CHECKS = Migration("0004_trusted_checks", (
    TableDefinition("checks", """CREATE TABLE IF NOT EXISTS coc_checks (
        sequence BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        turn_id VARCHAR(128) NOT NULL,
        check_id VARCHAR(128) NOT NULL,
        action_id VARCHAR(128) NOT NULL,
        user_id VARCHAR(128) NOT NULL,
        character_id VARCHAR(128) NOT NULL,
        rules_version VARCHAR(128) NOT NULL,
        base_state_version BIGINT UNSIGNED NOT NULL,
        character_version BIGINT UNSIGNED NOT NULL,
        request JSON NOT NULL,
        request_hash CHAR(64) NOT NULL,
        outcome JSON NOT NULL,
        applied_state_version BIGINT UNSIGNED NULL,
        UNIQUE KEY uq_coc_check (session_id,check_id),
        UNIQUE KEY uq_coc_check_action (session_id,turn_id,action_id),
        CONSTRAINT fk_coc_check_turn FOREIGN KEY (session_id,turn_id) REFERENCES coc_turns(session_id,turn_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("sequence", "session_id", "turn_id", "check_id", "action_id", "user_id", "character_id", "rules_version",
         "base_state_version", "character_version", "request", "request_hash", "outcome", "applied_state_version"),
        (("sequence",), ("session_id", "check_id"), ("session_id", "turn_id", "action_id"))),
))

JOBS = Migration("0005_durable_jobs", (
    TableDefinition("jobs", """CREATE TABLE IF NOT EXISTS coc_jobs (
        session_id VARCHAR(128) NOT NULL,
        job_id VARCHAR(128) NOT NULL,
        turn_id VARCHAR(128) NOT NULL,
        kind VARCHAR(24) NOT NULL,
        status VARCHAR(24) NOT NULL,
        revision BIGINT UNSIGNED NOT NULL,
        attempts INT UNSIGNED NOT NULL,
        max_attempts INT UNSIGNED NOT NULL,
        available_at BIGINT UNSIGNED NOT NULL,
        lease_id VARCHAR(128) NULL,
        worker_id VARCHAR(128) NULL,
        lease_until BIGINT UNSIGNED NULL,
        input_refs JSON NOT NULL,
        checkpoint_refs JSON NOT NULL,
        result_refs JSON NOT NULL,
        error_code VARCHAR(32) NULL,
        PRIMARY KEY (session_id,job_id),
        UNIQUE KEY uq_coc_turn_job (session_id,turn_id,kind),
        KEY ix_coc_job_due (status,available_at,lease_until),
        CONSTRAINT fk_coc_job_turn FOREIGN KEY (session_id,turn_id) REFERENCES coc_turns(session_id,turn_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "job_id", "turn_id", "kind", "status", "revision", "attempts", "max_attempts",
         "available_at", "lease_id", "worker_id", "lease_until", "input_refs", "checkpoint_refs", "result_refs", "error_code"),
        (("session_id", "job_id"), ("session_id", "turn_id", "kind"))),
))

PREPARATION = Migration("0006_scenario_preparation", (
    TableDefinition("preparation_tasks", """CREATE TABLE IF NOT EXISTS coc_preparation_tasks (
        task_id VARCHAR(128) NOT NULL PRIMARY KEY,
        owner_user_id VARCHAR(128) NOT NULL,
        request_id VARCHAR(128) NOT NULL,
        request_hash CHAR(64) NOT NULL,
        status VARCHAR(24) NOT NULL,
        revision BIGINT UNSIGNED NOT NULL,
        available_at BIGINT UNSIGNED NOT NULL,
        lease_until BIGINT UNSIGNED NULL,
        payload JSON NOT NULL,
        UNIQUE KEY uq_coc_preparation_request (owner_user_id,request_id),
        KEY ix_coc_preparation_due (status,available_at,lease_until),
        CONSTRAINT fk_coc_preparation_owner FOREIGN KEY (owner_user_id) REFERENCES coc_users(user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("task_id", "owner_user_id", "request_id", "request_hash", "status", "revision", "available_at", "lease_until", "payload"),
        (("task_id",), ("owner_user_id", "request_id"))),
    TableDefinition("preparation_results", """CREATE TABLE IF NOT EXISTS coc_preparation_results (
        task_id VARCHAR(128) NOT NULL,
        step_key VARCHAR(128) NOT NULL,
        lease_id VARCHAR(128) NOT NULL,
        content_hash CHAR(64) NOT NULL,
        payload JSON NOT NULL,
        PRIMARY KEY (task_id,step_key),
        CONSTRAINT fk_coc_preparation_result FOREIGN KEY (task_id) REFERENCES coc_preparation_tasks(task_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("task_id", "step_key", "lease_id", "content_hash", "payload"), (("task_id", "step_key"),)),
))

RUNTIME_MIGRATIONS = (INITIAL, ACCESS, TURNS, CHECKS, JOBS)
PREPARATION_MIGRATIONS = (*RUNTIME_MIGRATIONS, PREPARATION)

PUBLICATION = Migration("0007_scenario_releases", (
    TableDefinition("scenario_releases", """CREATE TABLE IF NOT EXISTS coc_scenario_releases (
        release_id VARCHAR(128) NOT NULL PRIMARY KEY,
        imported_by_user_id VARCHAR(128) NOT NULL,
        scenario_id VARCHAR(96) NOT NULL,
        scenario_version VARCHAR(128) NOT NULL,
        bundle_hash CHAR(64) NOT NULL,
        published_at BIGINT UNSIGNED NOT NULL,
        payload JSON NOT NULL,
        UNIQUE KEY uq_coc_owned_release (imported_by_user_id,scenario_id,scenario_version),
        UNIQUE KEY uq_coc_release_hash (release_id,bundle_hash),
        CONSTRAINT fk_coc_release_importer FOREIGN KEY (imported_by_user_id) REFERENCES coc_users(user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("release_id", "imported_by_user_id", "scenario_id", "scenario_version", "bundle_hash", "published_at", "payload"),
        (("release_id",), ("imported_by_user_id", "scenario_id", "scenario_version"), ("release_id", "bundle_hash"))),
    TableDefinition("session_bindings", """CREATE TABLE IF NOT EXISTS coc_session_bindings (
        session_id VARCHAR(128) NOT NULL PRIMARY KEY,
        owner_user_id VARCHAR(128) NOT NULL,
        request_id VARCHAR(128) NOT NULL,
        request_hash CHAR(64) NOT NULL,
        release_id VARCHAR(128) NOT NULL,
        bundle_hash CHAR(64) NOT NULL,
        scenario_id VARCHAR(96) NOT NULL,
        scenario_version VARCHAR(128) NOT NULL,
        rules_version VARCHAR(128) NOT NULL,
        UNIQUE KEY uq_coc_room_request (owner_user_id,request_id),
        CONSTRAINT fk_coc_binding_session FOREIGN KEY (session_id) REFERENCES coc_sessions(session_id),
        CONSTRAINT fk_coc_binding_owner FOREIGN KEY (owner_user_id) REFERENCES coc_users(user_id),
        CONSTRAINT fk_coc_binding_release FOREIGN KEY (release_id,bundle_hash)
            REFERENCES coc_scenario_releases(release_id,bundle_hash)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ("session_id", "owner_user_id", "request_id", "request_hash", "release_id", "bundle_hash", "scenario_id", "scenario_version", "rules_version"),
        (("session_id",), ("owner_user_id", "request_id"))),
))

PUBLICATION_MIGRATIONS = (*PREPARATION_MIGRATIONS, PUBLICATION)

AUTHORING = Migration('0008_scenario_authoring', (
    TableDefinition('scenario_drafts', """CREATE TABLE IF NOT EXISTS coc_scenario_drafts (
        draft_id VARCHAR(128) NOT NULL PRIMARY KEY,
        owner_user_id VARCHAR(128) NOT NULL,
        scenario_id VARCHAR(96) NOT NULL,
        scenario_version VARCHAR(128) NOT NULL,
        state_version BIGINT UNSIGNED NOT NULL,
        payload JSON NOT NULL,
        UNIQUE KEY uq_coc_draft_version (owner_user_id,scenario_id,scenario_version),
        CONSTRAINT fk_coc_draft_owner FOREIGN KEY (owner_user_id) REFERENCES coc_users(user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ('draft_id','owner_user_id','scenario_id','scenario_version','state_version','payload'),
        (('draft_id',),('owner_user_id','scenario_id','scenario_version'))),
    TableDefinition('scenario_draft_revisions', """CREATE TABLE IF NOT EXISTS coc_scenario_draft_revisions (
        draft_id VARCHAR(128) NOT NULL,
        revision BIGINT UNSIGNED NOT NULL,
        content_hash CHAR(64) NOT NULL,
        payload JSON NOT NULL,
        PRIMARY KEY (draft_id,revision),
        CONSTRAINT fk_coc_revision_draft FOREIGN KEY (draft_id) REFERENCES coc_scenario_drafts(draft_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ('draft_id','revision','content_hash','payload'),(('draft_id','revision'),)),
    TableDefinition('scenario_draft_confirmations', """CREATE TABLE IF NOT EXISTS coc_scenario_draft_confirmations (
        confirmation_id VARCHAR(128) NOT NULL PRIMARY KEY,
        draft_id VARCHAR(128) NOT NULL,
        revision BIGINT UNSIGNED NOT NULL,
        payload JSON NOT NULL,
        CONSTRAINT fk_coc_confirmation_revision FOREIGN KEY (draft_id,revision)
            REFERENCES coc_scenario_draft_revisions(draft_id,revision)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ('confirmation_id','draft_id','revision','payload'),(('confirmation_id',),)),
    TableDefinition('scenario_authoring_receipts', """CREATE TABLE IF NOT EXISTS coc_scenario_authoring_receipts (
        owner_user_id VARCHAR(128) NOT NULL,
        request_id VARCHAR(128) NOT NULL,
        request_hash CHAR(64) NOT NULL,
        payload JSON NOT NULL,
        PRIMARY KEY (owner_user_id,request_id),
        CONSTRAINT fk_coc_authoring_request_owner FOREIGN KEY (owner_user_id) REFERENCES coc_users(user_id)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin""",
        ('owner_user_id','request_id','request_hash','payload'),(('owner_user_id','request_id'),)),
))

MIGRATIONS = (*PUBLICATION_MIGRATIONS, AUTHORING)


def _execute(connection, sql, params=(), *, fetch=False):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall() if fetch else None


def _verify_table(connection, namespace: RuntimeNamespace, table: TableDefinition):
    name = namespace.table(table.suffix)
    rows = _execute(connection,
        "SELECT ENGINE AS engine FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", (name,), fetch=True)
    if not rows or rows[0]["engine"].lower() != "innodb":
        raise MigrationError(f"required transactional table is missing or not InnoDB: {name}")
    rows = _execute(connection,
        "SELECT COLUMN_NAME AS column_name FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s", (name,), fetch=True)
    if not set(table.columns) <= {row["column_name"] for row in rows}:
        raise MigrationError(f"required columns are missing: {name}")
    rows = _execute(connection,
        "SELECT INDEX_NAME AS index_name,COLUMN_NAME AS column_name,SEQ_IN_INDEX AS position,"
        "SUB_PART AS sub_part FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND NON_UNIQUE=0", (name,), fetch=True)
    keys = {}
    for row in rows:
        keys.setdefault(row["index_name"], []).append(row)
    actual = {tuple(item["column_name"] for item in sorted(items, key=lambda item: item["position"]))
              for items in keys.values() if all(item["sub_part"] is None for item in items)}
    if not set(table.unique_keys) <= actual:
        raise MigrationError(f"required unique keys are missing: {name}")


def migration_lock_name(database: str, namespace: RuntimeNamespace) -> str:
    return "coc:migration:" + sha256(f"{database}:{namespace.prefix}".encode()).hexdigest()[:40]


class MigrationRunner:
    def __init__(self, connection_factory, *, namespace=RuntimeNamespace(), migrations=MIGRATIONS, lock_timeout=10):
        self._factory = connection_factory
        self.namespace = namespace
        self.migrations = tuple(migrations)
        self.lock_timeout = lock_timeout
        versions = [migration.version for migration in self.migrations]
        if len(versions) != len(set(versions)):
            raise ValueError("migration versions must be unique")

    def _read_applied(self, connection):
        rows = _execute(connection, self.namespace.render(
            "SELECT version,checksum FROM coc_schema_migrations ORDER BY version"), fetch=True)
        expected = {migration.version: migration.checksum for migration in self.migrations}
        for row in rows:
            if expected.get(row["version"]) != row["checksum"]:
                raise MigrationError("applied migration is unknown or its checksum changed")
        return {row["version"] for row in rows}

    def status(self):
        connection = self._factory()
        try:
            rows = _execute(connection, "SELECT COUNT(*) AS n FROM information_schema.TABLES "
                            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                            (self.namespace.table("schema_migrations"),), fetch=True)
            applied = self._read_applied(connection) if rows[0]["n"] else set()
            return tuple({"version": migration.version, "applied": migration.version in applied}
                         for migration in self.migrations)
        finally:
            connection.close()

    def apply(self) -> tuple[str, ...]:
        connection = self._factory()
        acquired = False
        try:
            database = _execute(connection, "SELECT DATABASE() AS name", fetch=True)[0]["name"]
            name = migration_lock_name(database, self.namespace)
            acquired = _execute(connection, "SELECT GET_LOCK(%s,%s) AS acquired",
                                (name, self.lock_timeout), fetch=True)[0]["acquired"] == 1
            if not acquired:
                raise MigrationError("could not acquire migration lock")
            _execute(connection, self.namespace.render(LEDGER.sql))
            _verify_table(connection, self.namespace, LEDGER)
            applied = self._read_applied(connection)
            added = []
            for migration in self.migrations:
                for table in migration.tables:
                    if migration.version not in applied:
                        _execute(connection, self.namespace.render(table.sql))
                    _verify_table(connection, self.namespace, table)
                if migration.version not in applied:
                    _execute(connection, self.namespace.render(
                        "INSERT INTO coc_schema_migrations (version,checksum) VALUES (%s,%s)"),
                        (migration.version, migration.checksum))
                    connection.commit()
                    added.append(migration.version)
            return tuple(added)
        except Exception:
            connection.rollback()
            raise
        finally:
            # This factory supplies nonpooled connections. Closing also releases GET_LOCK.
            connection.close()
