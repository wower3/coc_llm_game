"""Private immutable playtest snapshots and empty-namespace restoration. No model calls."""
import base64
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
from uuid import uuid4

from src_test.infrastructure.database.migrations import LEDGER, MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.read_snapshot import begin_snapshot
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.domain.scenario.session_copy import COPY_KEY
from src_test.service.harness import versions


TABLES = (LEDGER, *(table for migration in MIGRATIONS for table in migration.tables))
EXCLUDED = {"users", "auth_sessions"}
DATA_TABLES = {table.suffix for table in TABLES} - EXCLUDED
FILES = {"game-data.json", "turns.sqlite3", "runtime-reference.json"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
INSTANCE = re.compile(r"[a-z][a-z0-9]{0,11}")


class SavepointError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise SavepointError(code)


def encode(value):
    if isinstance(value, dict): return {key: encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)): return [encode(item) for item in value]
    if isinstance(value, datetime): return {"__sp_type__": "datetime", "value": value.isoformat(timespec="microseconds")}
    if isinstance(value, date): return {"__sp_type__": "date", "value": value.isoformat()}
    if isinstance(value, Decimal): return {"__sp_type__": "decimal", "value": str(value)}
    if isinstance(value, bytes): return {"__sp_type__": "bytes", "value": base64.b64encode(value).decode()}
    return value


def decode(value):
    if isinstance(value, list): return [decode(item) for item in value]
    if isinstance(value, dict):
        if set(value) == {"__sp_type__", "value"}:
            return {"datetime": datetime.fromisoformat, "date": date.fromisoformat,
                    "decimal": Decimal, "bytes": base64.b64decode}[value["__sp_type__"]](value["value"])
        return {key: decode(item) for key, item in value.items()}
    return value


def packed(value):
    return json.dumps(encode(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value): return hashlib.sha256(packed(value).encode()).hexdigest()
def file_hash(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def read_json(path): return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_new(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(encode(value), stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")


def snapshot_database(factory, prefix):
    ns = RuntimeNamespace(prefix)
    require(prefix.startswith("coc_pt_pdf_"), "source_must_be_isolated_playtest")
    result = {"tables": {}, "identities": []}
    with factory() as db, db.cursor() as q:
        begin_snapshot(db)
        q.execute("SELECT TABLE_NAME,AUTO_INCREMENT FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                  "AND LEFT(TABLE_NAME,%s)=%s", (len(prefix), prefix))
        metadata = {row["TABLE_NAME"]: row["AUTO_INCREMENT"] for row in q.fetchall()}
        require(set(metadata) == {ns.table(t.suffix) for t in TABLES}, "unsupported_table_set")
        for table in TABLES:
            if table.suffix in EXCLUDED: continue
            name = ns.table(table.suffix)
            q.execute("SHOW CREATE TABLE `" + name + "`")
            schema = q.fetchone()["Create Table"]
            q.execute("SELECT * FROM `" + name + "`")
            rows = sorted(q.fetchall(), key=packed)
            result["tables"][table.suffix] = {"schema_sql": schema, "auto_increment": metadata[name],
                "rows": rows, "rows_hash": digest(rows)}
        q.execute("SELECT user_id,active FROM `" + ns.table("users") + "` ORDER BY user_id")
        result["identities"] = q.fetchall()
        db.rollback()
    return encode(result)


def sqlite_logical(path):
    result = {}
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "capture_database_corrupt")
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            require(bool(re.fullmatch(r"[A-Za-z0-9_]+", name)), "capture_table_invalid")
            rows = sorted(db.execute('SELECT * FROM "' + name + '"').fetchall(), key=packed)
            result[name] = {"rows": len(rows), "sha256": digest(rows)}
    return result


def position(saved):
    require(all(set(identity) <= {"user_id", "active"} for identity in saved["identities"]), "identity_contains_credentials")
    tables = decode(saved)["tables"]
    require(set(tables) == DATA_TABLES, "unsupported_table_set")
    sessions = tables["sessions"]["rows"]
    require(len(sessions) == 1, "one_room_namespace_required")
    session = sessions[0]
    room = session["session_id"]
    turns = tables["turns"]["rows"]
    require(all(row["session_id"] == room and row["status"] in ("completed", "cancelled") for row in turns), "turn_not_finished")
    require(not any(row["status"] in ("queued", "running", "waiting") for row in tables["jobs"]["rows"]), "jobs_not_idle")
    require(all(row["active_turn_id"] is None for row in tables["room_turns"]["rows"]), "active_turn_present")
    require(all(row["decision"] is not None for row in tables["confirmations"]["rows"]), "confirmation_unanswered")
    states = tables["state_records"]["rows"]
    actors = [json.loads(row["payload"]) for row in states if row["namespace"] == "character"]
    require(len(actors) == 1, "one_investigator_required")
    scene_id = actors[0]["current"]["location_id"]
    copies = [json.loads(row["payload"]) for row in states if row["namespace"] == "director" and row["entity_id"] == COPY_KEY]
    latest = max(turns, key=lambda row: (row["created_at"], row["turn_id"])) if turns else None
    return {"state_version": session["state_version"], "turns": len(turns), "checks": len(tables["checks"]["rows"]),
        "scene_id": scene_id, "scene_title": copies[0]["decomposition"]["scenes"][scene_id]["title"] if copies else scene_id,
        "copy_revision": copies[0]["revision"] if copies else None,
        "latest_turn_id": latest["turn_id"] if latest else None, "latest_action": latest["message"] if latest else None,
        "scenario_version": session["scenario_version"],
        "source_bundle_hash": copies[0]["source_bundle_hash"] if copies else tables["session_bindings"]["rows"][0]["bundle_hash"]}


class SavepointStore:
    def __init__(self, directory):
        self.root = Path(directory).resolve()

    def resolve(self, ref="default"):
        if ref == "default":
            alias = read_json(self.root / "default.json")
            target = self.resolve(alias["savepoint_id"])
            require(file_hash(target / "manifest.json") == alias["manifest_sha256"], "default_manifest_changed")
            return target
        require(isinstance(ref, str) and bool(IDENTIFIER.fullmatch(ref)), "invalid_savepoint_id")
        exact = self.root / ref
        candidates = [exact] if (exact / "manifest.json").is_file() else [
            p for p in self.root.iterdir() if p.name.startswith(ref + "-") and (p / "manifest.json").is_file()] if self.root.is_dir() else []
        require(len(candidates) == 1, "savepoint_missing_or_ambiguous")
        target = candidates[0].resolve()
        require(target.is_relative_to(self.root) and target != self.root, "savepoint_outside_store")
        return target

    def list(self):
        if not self.root.is_dir(): return []
        result = []
        for path in sorted(self.root.iterdir()):
            if path.name.startswith(".") or not (path / "manifest.json").is_file(): continue
            manifest, _ = self.verify(path.name)
            result.append({key: manifest[key] for key in ("savepoint_id", "label", "created_at", "position")})
        return result

    def verify(self, ref="default"):
        folder = self.resolve(ref)
        manifest = read_json(folder / "manifest.json")
        require(manifest.get("schema") == "coc-private-savepoint-1", "unsupported_savepoint_schema")
        require(manifest.get("savepoint_id") == folder.name, "savepoint_id_mismatch")
        require(set(manifest.get("files", {})) == FILES, "savepoint_file_set_invalid")
        for name, checksum in manifest["files"].items():
            path = (folder / name).resolve()
            require(path.is_relative_to(folder), "savepoint_file_outside_store")
            require(path.is_file() and file_hash(path) == checksum, "savepoint_file_changed")
        saved = read_json(folder / "game-data.json")
        require(position(saved) == manifest["position"], "savepoint_position_changed")
        for table in saved["tables"].values():
            require(digest(decode(table["rows"])) == table["rows_hash"], "savepoint_rows_changed")
        require(sqlite_logical(folder / "turns.sqlite3") == manifest["capture_tables"], "capture_rows_changed")
        require(all(set(identity) <= {"user_id", "active"} for identity in saved["identities"]), "identity_contains_credentials")
        return manifest, saved

    def set_default(self, ref):
        manifest, _ = self.verify(ref)
        target = self.root / manifest["savepoint_id"] / "manifest.json"
        temporary = self.root / (".default-" + uuid4().hex + ".json")
        write_new(temporary, {"default_phrase": "从这里开始测试", "savepoint_id": manifest["savepoint_id"],
            "manifest": str(target), "manifest_sha256": file_hash(target),
            "derive_isolated_copy": True, "overwrite_source_room": False})
        temporary.replace(self.root / "default.json")
        return manifest["savepoint_id"]

    def capture(self, ref, label, *, snapshot, capture_file, source, reference, expected_version=None):
        require(bool(IDENTIFIER.fullmatch(ref)) and ref != "default", "invalid_savepoint_id")
        require(isinstance(label, str) and 1 <= len(label) <= 200, "invalid_label")
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / ref
        require(not target.exists(), "savepoint_already_exists")
        saved = snapshot()
        point = position(saved)
        require(expected_version is None or point["state_version"] == expected_version, "source_version_changed")
        require(decode(saved)["tables"]["sessions"]["rows"][0]["session_id"] == source["session_id"], "source_room_changed")
        capture_file = Path(capture_file).resolve()
        calls = sqlite_logical(capture_file)
        staging = self.root / (".partial-" + uuid4().hex)
        staging.mkdir()
        with closing(sqlite3.connect(capture_file.as_uri() + "?mode=ro", uri=True)) as left, \
                closing(sqlite3.connect(staging / "turns.sqlite3")) as right:
            left.backup(right)
            right.commit()
        require(sqlite_logical(staging / "turns.sqlite3") == calls, "source_capture_changed")
        require(snapshot() == saved and sqlite_logical(capture_file) == calls, "source_changed_during_save")
        write_new(staging / "game-data.json", saved)
        write_new(staging / "runtime-reference.json", reference)
        manifest = {"schema": "coc-private-savepoint-1", "savepoint_id": ref, "label": label,
            "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
            "source": source, "position": point, "game_table_count": len(saved["tables"]),
            "authentication": "Authentication data and environment credentials excluded. New clone authentication required.",
            "capture_tables": calls, "files": {name: file_hash(staging / name) for name in sorted(FILES)},
            "immutable": True}
        write_new(staging / "manifest.json", manifest)
        require(not target.exists(), "savepoint_already_exists")
        staging.rename(target)
        self.verify(ref)
        return manifest


def clone_options(reference, *, instance, harness_version=None, port=15800):
    require(bool(INSTANCE.fullmatch(instance)), "invalid_instance")
    config = reference["source_instance"]
    version = harness_version if harness_version is not None else versions.CURRENT_DIRECTOR_VERSION
    require(versions.supported_savepoint_source(config["director_semantic_version"])
            and version in versions.savepoint_versions(), "interactive_clone_requires_scene_profile")
    require(1024 <= port <= 65535, "invalid_port")
    multiplier = config.get("budget_multiplier", 2)
    mode = config.get("thinking_mode", "provider_default")
    require(multiplier in (1, 2) and mode in ("provider_default", "disabled"), "unsupported_runtime_reference")
    require(config.get("director_investigator_value_tool", True), "unsupported_runtime_reference")
    storage = versions.storage_version_for(version)
    require(storage == versions.SAVEPOINT_STORAGE_VERSION, "interactive_clone_requires_scene_profile")
    prefix = f"coc_pt_pdf_{instance}_rd{storage}{'def' if mode == 'provider_default' else 'off'}{multiplier}_"
    RuntimeNamespace(prefix)
    return {"instance": instance, "prefix": prefix, "harness_version": version, "port": port,
        "budget_multiplier": multiplier, "thinking_mode": mode, "relaxed_budget": config.get("relaxed_budget", True),
        "runtime_knowledge": config.get("director_runtime_knowledge_mounted", False),
        "memory": config.get("director_memory_mounted", False),
        "knowledge_sharing": config.get("director_knowledge_sharing_mounted", False)}


def validate_migrations(saved):
    expected = {migration.version: migration.checksum for migration in MIGRATIONS}
    actual = {row["version"]: row["checksum"] for row in decode(saved)["tables"]["schema_migrations"]["rows"]}
    require(actual == expected, "savepoint_migrations_differ_from_runtime")


def restore_database(factory, saved, *, source_prefix, target_prefix, login):
    """Create only a completely absent namespace. No overwrite, rollback or cleanup API."""
    validate_migrations(saved)
    ns = RuntimeNamespace(target_prefix)
    require(target_prefix.startswith("coc_pt_pdf_sp") and target_prefix != source_prefix, "clone_prefix_not_isolated")
    data = decode(saved)
    require(set(data["tables"]) == DATA_TABLES, "unsupported_table_set")
    room = data["tables"]["sessions"]["rows"][0]["session_id"]
    owners = [row["user_id"] for row in data["tables"]["room_members"]["rows"]
              if row["session_id"] == room and row["role"] == "owner" and row["active"]]
    require(len(owners) == 1, "one_active_owner_required")
    owner = owners[0]
    password_hash = ScryptPasswords().hash(login["password"])
    with factory() as db, db.cursor() as q:
        q.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                  "AND LEFT(TABLE_NAME,%s)=%s", (len(target_prefix), target_prefix))
        require(q.fetchone()["n"] == 0, "clone_namespace_already_exists")
    MigrationRunner(factory, namespace=ns).apply()
    with factory() as db, db.cursor() as q:
        for identity in data["identities"]:
            active = identity["user_id"] == owner
            q.execute("INSERT INTO `" + ns.table("users") + "` (user_id,login,password_hash,active) VALUES (%s,%s,%s,%s)",
                (identity["user_id"], login["login"] if active else "disabled-" + uuid4().hex,
                 password_hash if active else "!disabled-savepoint-account", active))
        q.execute("DELETE FROM `" + ns.table("schema_migrations") + "`")
        for definition in TABLES:
            if definition.suffix in EXCLUDED: continue
            for row in data["tables"][definition.suffix]["rows"]:
                columns = tuple(row)
                require(all(re.fullmatch(r"[a-z_]+", name) for name in columns), "saved_column_invalid")
                q.execute("INSERT INTO `" + ns.table(definition.suffix) + "` (" + ",".join("`" + name + "`" for name in columns)
                    + ") VALUES (" + ",".join(["%s"] * len(columns)) + ")", tuple(row[name] for name in columns))
        db.commit()
        for suffix, table in data["tables"].items():
            if table["auto_increment"] is not None:
                q.execute("ALTER TABLE `" + ns.table(suffix) + "` AUTO_INCREMENT = " + str(int(table["auto_increment"])))
    restored = snapshot_database(factory, target_prefix)
    require({key: table["rows_hash"] for key, table in restored["tables"].items()} == {
        key: table["rows_hash"] for key, table in saved["tables"].items()}, "clone_rows_differ")
    require(position(restored) == position(saved), "clone_position_differ")
    return owner


def clone_savepoint(store, ref, *, factory, database, instance, storage_root, harness_version=None, port=15800, mysql_port=3306):
    manifest, saved = store.verify(ref)
    folder = store.resolve(ref)
    options = clone_options(read_json(folder / "runtime-reference.json"), instance=instance,
                            harness_version=harness_version, port=port)
    require(instance.startswith("sp"), "clone_instance_must_start_sp")
    require(1 <= mysql_port <= 65535, "invalid_mysql_port")
    directory = Path(storage_root).resolve() / (database + "-" + options["prefix"])
    require(not directory.exists(), "clone_directory_already_exists")
    directory.mkdir(parents=True)
    write_new(directory / "clone-started.json", {"event": "restore_started", "savepoint_id": manifest["savepoint_id"]})
    credentials = {"login": "sp-test-" + secrets.token_hex(6), "password": secrets.token_urlsafe(24)}
    owner = restore_database(factory, saved, source_prefix=manifest["source"]["prefix"],
                             target_prefix=options["prefix"], login=credentials)
    # Only the new runtime directory receives credentials; the savepoint never does.
    write_new(directory / "account.json", credentials)
    with closing(sqlite3.connect((folder / "turns.sqlite3").as_uri() + "?mode=ro", uri=True)) as left, \
            closing(sqlite3.connect(directory / "turns.sqlite3")) as right:
        left.backup(right)
        right.commit()
    require(sqlite_logical(directory / "turns.sqlite3") == manifest["capture_tables"], "clone_capture_differ")
    args = ["scripts/playtest.py", "serve", "--instance", instance, "--database", database, "--port", str(port),
        "--mysql-port", str(mysql_port), "--savepoint-clone",
        "--harness-version", str(options["harness_version"]), "--room-materials", "--public-room-directory",
        "--thinking-mode", options["thinking_mode"], "--budget-multiplier", str(options["budget_multiplier"])]
    for flag, value in (("relaxed-budget", options["relaxed_budget"]), ("director-runtime-knowledge", options["runtime_knowledge"]),
                        ("director-memory", options["memory"]), ("director-knowledge-sharing", options["knowledge_sharing"])):
        args.append("--" + ("" if value else "no-") + flag)
    plan = {"status": "ready", "savepoint_id": manifest["savepoint_id"], "manifest_sha256": file_hash(folder / "manifest.json"),
        "savepoint_manifest": str(folder / "manifest.json"),
        "source_room": manifest["source"]["session_id"], "position": manifest["position"], "database": database,
        "owner_user_id": owner, "directory": str(directory), "launch_arguments": args, "runtime_options": options,
        "inherited_model_calls": manifest["capture_tables"].get("calls", {}).get("rows", 0),
        "new_model_calls": 0, "configuration_policy": "Current model settings plus these explicit launch flags; saved configuration is reference only."}
    write_new(directory / "clone-plan.json", plan)
    store.verify(ref)
    return plan


def clone_bundle(directory, factory, namespace):
    """Resume the restored release, even if current draft files have since changed."""
    from scripts.playtest_pdf import PDFTrialReleases
    from src_test.infrastructure.database.read_snapshot import MySQLReadUnitOfWork
    from src_test.service.scenario_service import ScenarioService
    plan = read_json(Path(directory) / "clone-plan.json")
    require(plan.get("status") == "ready" and plan["runtime_options"]["prefix"] == namespace.prefix,
            "clone_plan_mismatch")
    require(namespace.prefix.startswith("coc_pt_pdf_sp"), "clone_prefix_not_isolated")
    path = Path(plan["savepoint_manifest"]).resolve()
    require(path.name == "manifest.json" and file_hash(path) == plan["manifest_sha256"], "clone_source_manifest_changed")
    manifest, _ = SavepointStore(path.parent.parent).verify(path.parent.name)
    require(manifest["savepoint_id"] == plan["savepoint_id"], "clone_plan_mismatch")
    with MySQLReadUnitOfWork(factory, namespace=namespace) as work:
        work.releases = PDFTrialReleases(work)
        session = work.sessions.get(plan["source_room"])
        require(session is not None, "clone_room_missing")
        release = ScenarioService.bound_release(work, session)
        require(release.bundle_hash == manifest["position"]["source_bundle_hash"], "clone_release_changed")
        require(release.bundle.kind == "scene_playtest", "interactive_clone_requires_scene_profile")
        return release.bundle
