"""Savepoint corruption, immutable capture and isolated test-start boundaries."""
from copy import deepcopy
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import playtest_savepoints as cli
from scripts.savepoint_storage import (DATA_TABLES, MIGRATIONS, SavepointError, SavepointStore,
    clone_bundle, clone_options, clone_savepoint, decode, digest, encode, file_hash, position, read_json, restore_database)
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.domain.scenario.session_copy import COPY_KEY
from src_test.service.harness import versions


def snapshot():
    tables = {name: {"schema_sql": "", "auto_increment": None, "rows": []} for name in DATA_TABLES}
    rows = {"sessions": [{"session_id": "room-test", "state_version": 2, "scenario_version": "scene-test"}],
        "schema_migrations": [{"version": m.version, "checksum": m.checksum} for m in MIGRATIONS],
        "turns": [{"session_id": "room-test", "turn_id": "turn-one", "status": "completed", "message": "看看四周。",
                   "created_at": datetime(2026, 11, 27, 12)}],
        "jobs": [{"status": "succeeded"}], "room_turns": [{"active_turn_id": None}],
        "confirmations": [{"decision": "confirm"}], "checks": [{"result": "success"}],
        "room_members": [{"session_id": "room-test", "user_id": "owner", "role": "owner", "active": True}],
        "state_records": [
            {"namespace": "character", "entity_id": "actor", "payload": json.dumps({"current": {"location_id": "loc_x"}})},
            {"namespace": "director", "entity_id": COPY_KEY, "payload": json.dumps({"revision": 1,
                "source_bundle_hash": "a" * 64, "decomposition": {"scenes": {"loc_x": {"title": "测试地点"}}}})}]}
    for name, values in rows.items(): tables[name]["rows"] = values
    for table in tables.values(): table["rows_hash"] = digest(table["rows"])
    return encode({"tables": tables, "identities": [{"user_id": "owner", "active": True}]})


class SavepointTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = SavepointStore(self.root / "savepoints")
        self.trace = self.root / "source.sqlite3"
        with closing(sqlite3.connect(self.trace)) as db:
            db.execute("CREATE TABLE calls(id INTEGER PRIMARY KEY,body TEXT)")
            db.execute("INSERT INTO calls VALUES(1,'approved source')")
            db.commit()
        self.data = snapshot()
        self.source = {"session_id": "room-test", "prefix": "coc_pt_pdf_source_rd31def2_", "database": "test_db"}
        self.reference = {"source_instance": {"director_semantic_version": 31}}

    def capture(self, name="SP-test", **kwargs):
        return self.store.capture(name, "测试点", snapshot=kwargs.pop("snapshot", lambda: deepcopy(self.data)),
            capture_file=self.trace, source=self.source, reference=self.reference, **kwargs)

    def test_capture_and_verify_preserve_unicode_history_and_datetime(self):
        result = self.capture(expected_version=2)
        manifest, restored = self.store.verify("SP-test")
        self.assertEqual((manifest, restored), (result, self.data))
        self.assertEqual(decode(restored)["tables"]["turns"]["rows"][0]["created_at"], datetime(2026, 11, 27, 12))
        self.assertEqual(manifest["capture_tables"]["calls"]["rows"], 1)

    def test_same_savepoint_cannot_be_overwritten(self):
        self.capture(); before = file_hash(self.store.resolve("SP-test") / "manifest.json")
        with self.assertRaisesRegex(SavepointError, "savepoint_already_exists"): self.capture()
        self.assertEqual(file_hash(self.store.resolve("SP-test") / "manifest.json"), before)

    def test_new_save_does_not_change_explicit_default(self):
        self.capture("SP-one"); self.store.set_default("SP-one")
        before = (self.store.root / "default.json").read_bytes()
        self.capture("SP-two")
        self.assertEqual((self.store.root / "default.json").read_bytes(), before)
        self.assertEqual(self.store.verify()[0]["savepoint_id"], "SP-one")

    def test_unfinished_turn_is_not_saved(self):
        self.data["tables"]["turns"]["rows"][0]["status"] = "waiting_confirmation"
        with self.assertRaisesRegex(SavepointError, "turn_not_finished"): self.capture()
        self.assertFalse((self.store.root / "SP-test").exists())

    def test_pending_job_or_confirmation_is_not_saved(self):
        for table, key, value, error in [("jobs", "status", "running", "jobs_not_idle"),
                                          ("confirmations", "decision", None, "confirmation_unanswered")]:
            with self.subTest(table=table):
                self.data = snapshot(); self.data["tables"][table]["rows"][0][key] = value
                with self.assertRaisesRegex(SavepointError, error): self.capture()

    def test_source_changing_mid_capture_never_seals_a_savepoint(self):
        other = deepcopy(self.data); other["tables"]["checks"]["rows"][0]["result"] = "failure"
        values = iter([self.data, other])
        with self.assertRaisesRegex(SavepointError, "source_changed_during_save"):
            self.capture(snapshot=lambda: next(values))
        self.assertEqual(self.store.list(), [])

    def test_unexpected_version_fails_before_backup(self):
        with self.assertRaisesRegex(SavepointError, "source_version_changed"):
            self.capture(expected_version=99)
        self.assertFalse((self.store.root / "SP-test").exists())

    def test_file_tampering_is_rejected(self):
        self.capture(); folder = self.store.resolve("SP-test")
        with (folder / "game-data.json").open("a", encoding="utf-8") as stream: stream.write(" ")
        with self.assertRaisesRegex(SavepointError, "savepoint_file_changed"): self.store.verify("SP-test")

    def test_row_tampering_is_rejected_even_if_file_hash_is_updated(self):
        self.capture(); folder = self.store.resolve("SP-test")
        data = read_json(folder / "game-data.json"); data["tables"]["checks"]["rows"][0]["result"] = "failure"
        (folder / "game-data.json").write_text(json.dumps(data), encoding="utf-8")
        manifest = read_json(folder / "manifest.json"); manifest["files"]["game-data.json"] = file_hash(folder / "game-data.json")
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(SavepointError, "savepoint_rows_changed"): self.store.verify("SP-test")

    def test_default_manifest_change_is_rejected(self):
        self.capture(); self.store.set_default("SP-test")
        path = self.store.resolve("SP-test") / "manifest.json"
        with path.open("a", encoding="utf-8") as stream: stream.write(" ")
        with self.assertRaisesRegex(SavepointError, "default_manifest_changed"): self.store.verify()

    def test_manifest_cannot_request_a_file_outside_savepoint(self):
        self.capture(); folder = self.store.resolve("SP-test")
        manifest = read_json(folder / "manifest.json"); manifest["files"]["../source.sqlite3"] = "a" * 64
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(SavepointError, "savepoint_file_set_invalid"): self.store.verify("SP-test")

    def test_ambiguous_short_name_and_path_traversal_are_rejected(self):
        self.capture("SP-one"); self.capture("SP-two")
        with self.assertRaisesRegex(SavepointError, "savepoint_missing_or_ambiguous"): self.store.resolve("SP")
        with self.assertRaisesRegex(SavepointError, "invalid_savepoint_id"): self.store.resolve("../SP-test")

    def test_readonly_cli_commands_never_request_database_credentials(self):
        self.capture(); self.store.set_default("SP-test")
        with patch.object(cli, "database_factory", side_effect=AssertionError("no database expected")):
            self.assertEqual(cli.run(cli.parser().parse_args(["verify"]), store=self.store)["verified"], "SP-test")
            self.assertEqual(len(cli.run(cli.parser().parse_args(["list"]), store=self.store)["savepoints"]), 1)

    def test_changed_migrations_stop_before_any_database_connection(self):
        self.data["tables"]["schema_migrations"]["rows"][0]["checksum"] = "f" * 64
        with self.assertRaisesRegex(SavepointError, "savepoint_migrations_differ_from_runtime"):
            restore_database(lambda: self.fail("must not connect"), self.data,
                source_prefix=self.source["prefix"], target_prefix="coc_pt_pdf_spcase_rd31def2_", login={})

    def test_authentication_fields_are_rejected_before_any_save_files_are_created(self):
        self.data["identities"][0]["password_hash"] = "must-not-be-saved"
        with self.assertRaisesRegex(SavepointError, "identity_contains_credentials"): self.capture()
        self.assertEqual(list(self.store.root.iterdir()), [])

    def test_ready_clone_is_bound_to_its_own_namespace_before_database_access(self):
        directory = self.root / "clone"; directory.mkdir()
        (directory / "clone-plan.json").write_text(json.dumps({"status": "ready",
            "runtime_options": {"prefix": "coc_pt_pdf_spother_rd31def2_"}}), encoding="utf-8")
        with self.assertRaisesRegex(SavepointError, "clone_plan_mismatch"):
            clone_bundle(directory, lambda: self.fail("must not connect"), RuntimeNamespace("coc_pt_pdf_spcase_rd31def2_"))

    def test_clone_does_not_overwrite_existing_runtime_directory(self):
        self.capture()
        options = clone_options(self.reference, instance="spcase", harness_version=32)
        existing = self.root / "runtime" / ("test_db-" + options["prefix"])
        existing.mkdir(parents=True); (existing / "sentinel").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(SavepointError, "clone_directory_already_exists"):
            clone_savepoint(self.store, "SP-test", factory=lambda: self.fail("must not connect"), database="test_db",
                            instance="spcase", storage_root=self.root / "runtime", harness_version=32)
        self.assertEqual((existing / "sentinel").read_text(encoding="utf-8"), "keep")

    def test_version_selection_changes_test_profile_without_changing_saved_state(self):
        self.capture(); before = (self.store.resolve("SP-test") / "manifest.json").read_bytes()
        old = clone_options(self.reference, instance="spcase", harness_version=31)
        new = clone_options(self.reference, instance="spcase")
        self.assertEqual((old["harness_version"], new["harness_version"]), (31, versions.CURRENT_DIRECTOR_VERSION))
        self.assertEqual(old["prefix"], new["prefix"])
        self.assertEqual(self.reference["source_instance"]["director_semantic_version"], 31)
        self.assertEqual((self.store.resolve("SP-test") / "manifest.json").read_bytes(), before)

    def test_savepoint_cli_and_storage_accept_the_same_scene_versions(self):
        for version in versions.SUPPORTED_DIRECTOR_VERSIONS:
            if version < versions.SCENE_PACKAGE_FROM:
                continue
            with self.subTest(version=version):
                for args in (["clone", "--instance", "spcase"],
                             ["save", "--instance", "spcase", "--id", "SP-case", "--label", "test"]):
                    parsed = cli.parser().parse_args([*args, "--harness-version", str(version)])
                    options = clone_options(self.reference, instance="spcase", harness_version=parsed.harness_version)
                    self.assertEqual(options["harness_version"], version)
                    self.assertEqual(options["prefix"], "coc_pt_pdf_spcase_rd31def2_")

    def test_new_central_version_reaches_cli_defaults_choices_and_storage(self):
        future = versions.CURRENT_DIRECTOR_VERSION + 1
        with patch.object(versions, "CURRENT_DIRECTOR_VERSION", future), \
                patch.object(versions, "SUPPORTED_DIRECTOR_VERSIONS", (*versions.SUPPORTED_DIRECTOR_VERSIONS, future)):
            parser = cli.parser()
            for extra in ([], ["--harness-version", str(future)]):
                args = parser.parse_args(["clone", "--instance", "spcase", *extra])
                self.assertEqual(args.harness_version, future)
                self.assertEqual(clone_options(self.reference, instance=args.instance,
                                              harness_version=args.harness_version)["harness_version"], future)

    def test_save_uses_declared_source_version_instead_of_new_clone_default(self):
        for version in (31, versions.CURRENT_DIRECTOR_VERSION):
            with self.subTest(version=version):
                directory = self.root / "runtime" / "test_db-coc_pt_pdf_source_rd31def2_"
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "turns.sqlite3").write_bytes(self.trace.read_bytes())
                args = cli.parser().parse_args(["--database", "test_db", "save", "--instance", "source",
                    "--id", f"SP-save{version}", "--label", "test", "--harness-version", str(version)])
                with patch.object(cli, "STORAGE", self.root / "runtime"), \
                        patch.object(cli, "snapshot_database", return_value=deepcopy(self.data)):
                    result = cli.run(args, store=self.store, factory=lambda: self.fail("unexpected database connection"))
                reference = read_json(self.store.resolve(result["saved"]) / "runtime-reference.json")
                self.assertEqual(reference["source_instance"]["director_semantic_version"], version)
                self.assertFalse(result["default_changed"])

    def test_default_clone_plan_selects_current_version_and_copies_history_unchanged(self):
        self.capture()
        manifest_before = (self.store.resolve("SP-test") / "manifest.json").read_bytes()
        with patch("scripts.savepoint_storage.restore_database", return_value="owner") as restore:
            args = cli.parser().parse_args(["--database", "test_db", "clone", "SP-test", "--instance", "spcase"])
            with patch.object(cli, "STORAGE", self.root / "runtime"):
                plan = cli.run(args, store=self.store, factory=lambda: self.fail("unexpected database connection"))
        self.assertEqual(plan["runtime_options"]["harness_version"], versions.CURRENT_DIRECTOR_VERSION)
        launch = plan["launch_arguments"]
        self.assertEqual(int(launch[launch.index("--harness-version") + 1]), versions.CURRENT_DIRECTOR_VERSION)
        self.assertEqual(restore.call_args.args[1], self.data)
        self.assertEqual(restore.call_args.kwargs["target_prefix"], "coc_pt_pdf_spcase_rd31def2_")
        self.assertEqual((plan["inherited_model_calls"], plan["new_model_calls"]), (1, 0))
        self.assertEqual((self.store.resolve("SP-test") / "manifest.json").read_bytes(), manifest_before)

    def test_unsupported_or_new_storage_line_stops_before_creating_clone(self):
        self.capture()
        for version in (9, 30, versions.CURRENT_DIRECTOR_VERSION + 1):
            with self.subTest(version=version), self.assertRaisesRegex(SavepointError, "interactive_clone_requires_scene_profile"):
                clone_savepoint(self.store, "SP-test", factory=lambda: self.fail("must not connect"),
                    database="test_db", instance="spcase", storage_root=self.root / "runtime", harness_version=version)
        with patch.object(versions, "STORAGE_LADDER", ((versions.CURRENT_DIRECTOR_VERSION, 99), *versions.STORAGE_LADDER)):
            with self.assertRaisesRegex(SavepointError, "interactive_clone_requires_scene_profile"):
                clone_savepoint(self.store, "SP-test", factory=lambda: self.fail("must not connect"),
                    database="test_db", instance="spcase", storage_root=self.root / "runtime")
        self.assertFalse((self.root / "runtime").exists())


if __name__ == "__main__":
    unittest.main()
