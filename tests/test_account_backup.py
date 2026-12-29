import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
import uuid
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from cliosight_app.accounts.account_backup import (
    BackupError, BackupVerificationError, build_account_backup, build_account_database_backup,
    restore_account_backup_to_empty_target, verify_account_backup,
)
from cliosight_app.data.ml_storage import SCHEMA as ML_SCHEMA


class AccountBackupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent
        self.database = self.root / f".account-backup-{uuid.uuid4().hex}.sqlite3"
        self.external_state = self.root / f".account-backup-state-{uuid.uuid4().hex}"
        self.connection = sqlite3.connect(self.database)
        self.connection.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT);
            CREATE TABLE datasets (
                id INTEGER PRIMARY KEY, owner_id INTEGER, name TEXT, content TEXT, draft TEXT,
                share_token TEXT, allow_public_sql INTEGER, storage_backend TEXT, storage_key TEXT,
                share_expires_at TEXT
            );
            CREATE TABLE report_links (id INTEGER PRIMARY KEY, owner_id INTEGER, name TEXT, url TEXT);
            CREATE TABLE reports (
                id INTEGER PRIMARY KEY, owner_id INTEGER, source_dataset_id INTEGER, name TEXT,
                content TEXT, share_token TEXT, allow_public_sql INTEGER, saved_sql TEXT,
                share_expires_at TEXT
            );
            CREATE TABLE automation_configs (
                id INTEGER PRIMARY KEY, owner_id INTEGER, kind TEXT, name TEXT, config_json TEXT,
                created_at TEXT, updated_at TEXT, enabled INTEGER
            );
            CREATE TABLE notebooks (
                id INTEGER PRIMARY KEY, owner_id INTEGER, name TEXT, content BLOB, updated_at TEXT
            );
            CREATE TABLE hidden_demo_notebooks (owner_id INTEGER, name TEXT);
            CREATE TABLE workflow_triggers (
                id INTEGER PRIMARY KEY, owner_id INTEGER, workflow_config_id INTEGER, name TEXT,
                kind TEXT, definition_json TEXT, event_type TEXT, email_address TEXT,
                enabled INTEGER, next_run_at TEXT, webhook_token TEXT, webhook_secret TEXT,
                created_at TEXT, updated_at TEXT
            );
            CREATE TABLE automation_events (
                id INTEGER PRIMARY KEY, owner_id INTEGER, event_type TEXT, source TEXT,
                payload_json TEXT, dedupe_key TEXT, runs_queued INTEGER, created_at TEXT
            );
            CREATE TABLE automation_runs (
                id INTEGER PRIMARY KEY, owner_id INTEGER, workflow_config_id INTEGER,
                workflow_name TEXT, trigger_id INTEGER, started_by TEXT, event_id INTEGER,
                status TEXT, definition_json TEXT, inputs_json TEXT, outputs_json TEXT,
                steps_json TEXT, error TEXT, dedupe_key TEXT, claimed_by TEXT, queued_at TEXT,
                started_at TEXT, finished_at TEXT, control_action TEXT
            );
            CREATE TABLE row_summary_requests (
                id INTEGER PRIMARY KEY, owner_id INTEGER, source_json TEXT, options_json TEXT,
                table_json TEXT, summaries_json TEXT, status TEXT, rows_total INTEGER, rows_done INTEGER,
                error TEXT, model TEXT, saved_json TEXT, claimed_by TEXT, created_at TEXT,
                started_at TEXT, finished_at TEXT
            );
            INSERT INTO users VALUES (1, 'alice', 'alice-password-hash');
            INSERT INTO users VALUES (2, 'bob', 'bob-password-hash');
            INSERT INTO datasets VALUES
                (1, 1, 'private', 'value\nalice-current\n', 'value\nalice-draft\n',
                 'dataset-share-secret', 1, 'sqlite', NULL, NULL);
            INSERT INTO datasets VALUES
                (2, 2, 'other-account', 'value\nbob-private\n', NULL, 'bob-share-secret',
                 0, 'sqlite', NULL, NULL);
            INSERT INTO reports VALUES
                (1, 1, 1, 'report', 'alice report', 'report-share-secret', 1,
                 'SELECT * FROM data', NULL);
            INSERT INTO automation_configs VALUES
                (1, 1, 'workflow', 'workflow', '{}', 'created', 'updated', 1);
            INSERT INTO workflow_triggers VALUES
                (1, 1, 1, 'webhook', 'webhook', '{"trigger_type":"webhook","inputs":{}}',
                 NULL, NULL, 1, NULL, 'trigger-token-secret', 'trigger-secret-secret',
                 'created', 'updated');
            CREATE TABLE dataset_1 (value TEXT);
            INSERT INTO dataset_1 VALUES ('alice-live');
            CREATE TABLE dataset_2 (value TEXT);
            INSERT INTO dataset_2 VALUES ('bob-live');
        """)
        notebook = (
            b'{"nbformat":4,"nbformat_minor":5,"metadata":{},'
            b'"cells":[{"cell_type":"code","execution_count":null,"metadata":{},'
            b'"outputs":[],"source":"print(1)","id":"fixture-cell"}]}'
        )
        self.connection.execute(
            "INSERT INTO notebooks VALUES (?, ?, ?, ?, ?)",
            (1, 1, "fixture notebook", notebook, "updated"),
        )
        self.connection.commit()
        self.connection.close()

    def tearDown(self):
        if self.external_state.exists():
            shutil.rmtree(self.external_state)
        for suffix in ("", "-shm", "-wal"):
            path = Path(str(self.database) + suffix)
            if path.exists():
                path.unlink()

    def backup(self, **kwargs):
        kwargs.setdefault("a2a_reporting_database_path", None)
        return build_account_backup(
            self.database, 1, notebook_work_dir=None, workflow_state_dir=None, **kwargs
        )

    def test_account_backup_contains_only_owned_rows_and_omits_auth_secrets(self):
        archive_bytes = self.backup(created_at="2026-01-02T03:04:05+00:00")
        report = verify_account_backup(archive_bytes)
        self.assertTrue(report["valid"])
        self.assertTrue(report["complete"])
        self.assertFalse(report["restore_performed"])
        self.assertEqual(report["datasets"], 1)
        self.assertEqual(report["reports"], 1)
        self.assertEqual(report["notebooks"], 1)
        self.assertEqual(report["workflow_triggers"], 1)

        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            account = json.loads(archive.read("account.json"))
            self.assertEqual(
                archive.read(account["datasets"][0]["live_content_file"]),
                b"value\nalice-live\n",
            )
            encoded = archive.read("account.json").decode("utf-8")
            for secret in (
                "alice-password-hash", "dataset-share-secret", "report-share-secret",
                "bob-password-hash", "bob-share-secret", "storage_key",
                "trigger-token-secret", "trigger-secret-secret",
            ):
                self.assertNotIn(secret, encoded)
            self.assertNotIn("bob-private", encoded)
            self.assertNotIn("owner_id", encoded)
            self.assertEqual(account["automation_configs"][0]["enabled"], 0)
            self.assertEqual(account["workflow_triggers"][0]["enabled"], 0)

    def test_database_backup_is_account_scoped_and_marks_external_stores_not_included(self):
        archive_bytes = build_account_database_backup(
            self.database, 1, created_at="2026-01-02T03:04:05+00:00"
        )
        report = verify_account_backup(archive_bytes)
        self.assertEqual(report["scope"], "registered_account_database_data")
        self.assertTrue(report["complete"])
        self.assertTrue(report["restore_supported"])
        self.assertEqual(report["coverage"]["workflow_runner_state"], "not_included")
        self.assertEqual(report["coverage"]["a2a_reporting_history"], "not_included")
        self.assertEqual(report["coverage"]["unregistered_mysql_schemas"], "not_included")
        self.assertEqual(report["coverage"]["prior_backup_artifacts"], "not_included")
        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            document = json.loads(archive.read("account.json"))
            self.assertIsNone(document["workflow_state"])
            self.assertIsNone(document["notebook_work_files"])
            self.assertIsNone(document["a2a_reporting"])
            self.assertEqual(len(document["datasets"]), 1)
            self.assertNotIn(b"bob-private", b"".join(
                archive.read(name) for name in archive.namelist()
            ))

    def test_ml_backup_and_restore_are_account_scoped_and_stop_active_jobs(self):
        connection = sqlite3.connect(self.database)
        connection.executescript(ML_SCHEMA)
        model = {"version": 1, "kind": "classifier", "target": "y",
                 "features": [{"name": "x", "kind": "numeric", "median": 0, "mean": 0, "scale": 1}],
                 "coefficients": [[1]], "intercept": [0], "classes": ["a", "b"], "example": "alice"}
        connection.executemany(
            "INSERT INTO ml_models (id, owner_id, kind, model_json, created_at) VALUES (?, ?, ?, ?, ?)",
            [(1, 1, "classifier", json.dumps(model), "created"),
             (2, 2, "regressor", '{"kind":"regressor","example":"bob-private"}', "created")],
        )
        connection.executemany(
            "INSERT INTO ml_jobs (id, owner_id, operation, payload_json, status, claimed_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(1, 1, "predict", '{"input":"alice"}', "queued", None, "created"),
             (2, 1, "cluster", '{"input":"alice"}', "running", "host:42", "created"),
             (3, 2, "predict", '{"input":"bob-private"}', "queued", None, "created")],
        )
        connection.commit()
        connection.close()

        payload = build_account_database_backup(self.database, 1)
        report = verify_account_backup(payload)
        self.assertEqual((report["format_version"], report["ml_models"], report["ml_jobs"]), (4, 1, 2))
        self.assertEqual(verify_account_backup(self.backup())["format_version"], 5)
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            account = json.loads(archive.read("account.json"))
            self.assertEqual([row["id"] for row in account["ml_models"]], [1])
            self.assertEqual([row["id"] for row in account["ml_jobs"]], [1, 2])
            self.assertNotIn("bob-private", json.dumps(account))
            self.assertNotIn("claimed_by", json.dumps(account))

        def malformed(document, manifest):
            document["ml_models"][0]["model_json"] = '{"kind":"regressor"}'

        with self.assertRaisesRegex(BackupVerificationError, "model kind"):
            verify_account_backup(self.rewrite_backup(payload, malformed))

        from app import app, db, init_db

        self.external_state.mkdir()
        target = self.external_state / "target.sqlite3"
        with patch.dict(app.config, {"DATABASE": str(target), "TESTING": True}):
            init_db()
            with app.app_context():
                db().execute("INSERT INTO users (id, username, password_hash) VALUES (9, 'target', 'hash')")
                db().commit()
            restore_account_backup_to_empty_target(payload, target, 9)
        connection = sqlite3.connect(target)
        try:
            self.assertEqual(connection.execute(
                "SELECT owner_id, kind FROM ml_models").fetchall(), [(9, "classifier")])
            from cliosight_app.data.ml_storage import predict
            restored_model = json.loads(connection.execute(
                "SELECT model_json FROM ml_models").fetchone()[0])
            self.assertEqual(predict(restored_model, [["-1"], ["1"]]), ["a", "b"])
            self.assertEqual(connection.execute(
                "SELECT owner_id, status, payload_json, claimed_by FROM ml_jobs ORDER BY id"
            ).fetchall(), [(9, "failed", "{}", None), (9, "failed", "{}", None)])
        finally:
            connection.close()

    def test_legacy_database_backup_restores_to_target_with_ml_schema(self):
        payload = build_account_database_backup(self.database, 1)
        self.assertEqual(verify_account_backup(payload)["format_version"], 3)
        from app import app, db, init_db

        self.external_state.mkdir()
        target = self.external_state / "target.sqlite3"
        with patch.dict(app.config, {"DATABASE": str(target), "TESTING": True}):
            init_db()
            with app.app_context():
                db().execute("INSERT INTO users (id, username, password_hash) VALUES (9, 'target', 'hash')")
                db().commit()
            report = restore_account_backup_to_empty_target(payload, target, 9)
        self.assertEqual((report["ml_models"], report["ml_jobs"]), (0, 0))
        connection = sqlite3.connect(target)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM ml_models").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM datasets").fetchone()[0], 1)
        finally:
            connection.close()

    def test_demo_scoreboard_marker_survives_account_restore(self):
        connection = sqlite3.connect(self.database)
        connection.execute("ALTER TABLE datasets ADD COLUMN stress_demo_scoreboard INTEGER NOT NULL DEFAULT 0")
        connection.execute("UPDATE datasets SET stress_demo_scoreboard=1 WHERE id=1")
        connection.commit()
        connection.close()
        payload = build_account_database_backup(self.database, 1)
        self.assertTrue(verify_account_backup(payload)["valid"])
        from app import app, db, init_db

        self.external_state.mkdir()
        target = self.external_state / "target.sqlite3"
        with patch.dict(app.config, {"DATABASE": str(target), "TESTING": True}):
            init_db()
            with app.app_context():
                db().execute("INSERT INTO users (id, username, password_hash) VALUES (9, 'target', 'hash')")
                db().commit()
            restore_account_backup_to_empty_target(payload, target, 9)
        with sqlite3.connect(target) as connection:
            self.assertEqual(connection.execute(
                "SELECT owner_id, stress_demo_scoreboard FROM datasets"
            ).fetchall(), [(9, 1)])

    def test_database_backup_rejects_misreported_external_coverage(self):
        def claim_absent(document, manifest):
            manifest["coverage"]["workflow_runner_state"] = "absent"

        with self.assertRaisesRegex(BackupVerificationError, "scope or coverage"):
            verify_account_backup(self.rewrite_backup(
                build_account_database_backup(self.database, 1), claim_absent
            ))

    def test_database_backup_rejects_sqlite_values_csv_cannot_preserve(self):
        for value in (None, b"binary"):
            with self.subTest(value=value), sqlite3.connect(self.database) as connection:
                connection.execute("UPDATE dataset_1 SET value = ?", (value,))
            with self.subTest(value=value), self.assertRaisesRegex(BackupError, "NULL or non-text"):
                build_account_database_backup(self.database, 1)

    def test_agent_audit_events_are_backed_up_only_for_the_owner(self):
        from cliosight_app.automation.automation_events import agent_audit_event

        with sqlite3.connect(self.database) as connection:
            agent_audit_event(
                connection, 1, str(uuid.uuid4()), "started",
                {"status": "started", "max_tools": 2},
            )
            agent_audit_event(
                connection, 2, str(uuid.uuid4()), "started",
                {"status": "started", "max_tools": 1},
            )
        with zipfile.ZipFile(BytesIO(self.backup())) as archive:
            events = json.loads(archive.read("account.json"))["automation_events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "agent.query")
        self.assertEqual(json.loads(events[0]["payload_json"])["max_tools"], 2)

    def test_mysql_dataset_requires_explicit_reader_and_does_not_export_key(self):
        connection = sqlite3.connect(self.database)
        connection.execute(
            "INSERT INTO datasets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (3, 1, "mysql", "value\nold\n", None, None, 0, "mysql",
             "a" * 32, None),
        )
        connection.commit()
        connection.close()

        with self.assertRaisesRegex(BackupError, "no MySQL dataset reader"):
            self.backup()

        seen_keys = []

        def reader(key):
            seen_keys.append(key)
            return "value\nmysql-live\n"

        archive_bytes = self.backup(mysql_dataset_reader=reader)
        self.assertEqual(seen_keys, ["a" * 32])
        report = verify_account_backup(archive_bytes)
        self.assertEqual(report["datasets"], 2)
        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            account = json.loads(archive.read("account.json"))
            mysql_dataset = next(item for item in account["datasets"] if item["id"] == 3)
            self.assertEqual(archive.read(mysql_dataset["live_content_file"]),
                             b"value\nmysql-live\n")
            self.assertNotIn("a" * 32, archive.read("account.json").decode("utf-8"))

    def test_unknown_account_or_root_table_fails_instead_of_partial_backup(self):
        connection = sqlite3.connect(self.database)
        connection.execute("CREATE TABLE root_a2a_reports (account_id INTEGER, payload TEXT)")
        connection.execute("INSERT INTO root_a2a_reports VALUES (1, 'unhandled receiver state')")
        connection.commit()
        connection.close()
        with self.assertRaisesRegex(BackupError, "Unsupported SQLite table"):
            self.backup()

    def test_auth_token_in_saved_link_fails_closed(self):
        connection = sqlite3.connect(self.database)
        connection.execute(
            "INSERT INTO report_links VALUES (?, ?, ?, ?)",
            (1, 1, "unsafe link", "https://example.test/report?access_token=do-not-export"),
        )
        connection.commit()
        connection.close()
        with self.assertRaisesRegex(BackupError, "authentication or sharing token"):
            self.backup()

    def test_restore_refuses_nonempty_target_without_changing_its_data(self):
        connection = sqlite3.connect(self.database)
        auth_before = connection.execute(
            "SELECT password_hash FROM users WHERE id=1"
        ).fetchone()[0]
        connection.close()
        with self.assertRaisesRegex(BackupError, "Restore target"):
            restore_account_backup_to_empty_target(self.backup(), self.database, 1)
        connection = sqlite3.connect(self.database)
        self.assertEqual(
            connection.execute("SELECT password_hash FROM users WHERE id=1").fetchone()[0],
            auth_before,
        )
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM datasets").fetchone()[0], 2)
        connection.close()

    def test_archive_tampering_is_detected_before_restore_preflight(self):
        archive_bytes = self.backup()
        rewritten = BytesIO()
        with zipfile.ZipFile(BytesIO(archive_bytes)) as source, zipfile.ZipFile(
            rewritten, "w", compression=zipfile.ZIP_DEFLATED
        ) as altered:
            for item in source.infolist():
                content = source.read(item.filename)
                if item.filename == "datasets/1.csv":
                    content += b"tampered\n"
                altered.writestr(item.filename, content)
        with self.assertRaises(BackupVerificationError):
            verify_account_backup(rewritten.getvalue())

    def test_workflow_artifacts_are_bound_to_saved_references(self):
        self.external_state.mkdir()
        workflow_db = sqlite3.connect(self.external_state / "runs.sqlite3")
        workflow_db.executescript("""
            CREATE TABLE runs (
                id TEXT PRIMARY KEY, request_key TEXT, fingerprint TEXT, status TEXT,
                definition_json TEXT, inputs_json TEXT, outputs_json TEXT, error TEXT,
                created_at TEXT, finished_at TEXT
            );
            CREATE TABLE steps (
                run_id TEXT, code TEXT, status TEXT, attempts INTEGER, output_json TEXT,
                error TEXT, started_at TEXT, finished_at TEXT
            );
        """)
        run_id = "run-1"
        artifact = b"fixture-only workflow output"
        digest = hashlib.sha256(artifact).hexdigest()
        reference = {"file": "result.csv", "sha256": digest, "size_bytes": len(artifact)}
        workflow_db.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, "request", "fingerprint", "succeeded", "{}", "{}",
             json.dumps({"result": reference}), None, "created", "finished"),
        )
        workflow_db.commit()
        workflow_db.close()
        run_directory = self.external_state / run_id
        run_directory.mkdir()
        (run_directory / "result.csv").write_bytes(artifact)

        archive_bytes = build_account_backup(
            self.database, 1, notebook_work_dir=None, workflow_state_dir=self.external_state,
            a2a_reporting_database_path=None,
        )
        report = verify_account_backup(archive_bytes)
        self.assertEqual(report["workflow_artifacts"], 1)
        with self.assertRaisesRegex(BackupError, "external workflow artifacts"):
            restore_account_backup_to_empty_target(archive_bytes, self.database, 1)

        (run_directory / "result.csv").write_bytes(b"modified")
        with self.assertRaisesRegex(BackupError, "does not match"):
            build_account_backup(
                self.database, 1, notebook_work_dir=None, workflow_state_dir=self.external_state,
                a2a_reporting_database_path=None,
            )

    def test_external_state_scope_must_be_explicit(self):
        with self.assertRaisesRegex(BackupError, "Explicitly identify"):
            build_account_backup(self.database, 1)

    def reporting_database(self):
        from a2a_reporting import _initialize_database, _insert_or_get_task

        self.external_state.mkdir()
        path = self.external_state / "reporting.sqlite3"
        _initialize_database(path)
        metrics = {
            "schema_version": 1, "run_id": "owned-run", "period_start": "2026-01-01",
            "period_end": "2026-01-01", "workload": "fixture", "model": "fixture-model",
            "test_count": 10, "failure_count": 1, "mean_latency_ms": 3,
            "p95_latency_ms": 5, "token_usage": None,
        }
        _insert_or_get_task(path, 1, metrics)
        _insert_or_get_task(path, 2, dict(metrics, run_id="other-owner-run"))
        return path, metrics

    def rewrite_backup(self, payload, mutate, *, rehash=True):
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        document = json.loads(files["account.json"])
        manifest = json.loads(files["manifest.json"])
        mutate(document, manifest)
        files["account.json"] = json.dumps(document).encode()
        if rehash:
            manifest["entries"]["account.json"] = {
                "size_bytes": len(files["account.json"]),
                "sha256": hashlib.sha256(files["account.json"]).hexdigest(),
            }
        files["manifest.json"] = json.dumps(manifest).encode()
        output = BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return output.getvalue()

    def test_reporting_input_is_explicit_and_absence_is_verified(self):
        with self.assertRaisesRegex(BackupError, "Explicitly identify the A2A"):
            build_account_backup(
                self.database, 1, notebook_work_dir=None, workflow_state_dir=None
            )
        self.assertEqual(
            verify_account_backup(self.backup())["a2a_reporting"],
            {"present": False, "task_count": 0},
        )
        for path in (self.external_state / "missing.sqlite3", self.database):
            with self.subTest(path=path), self.assertRaises(BackupError):
                self.backup(a2a_reporting_database_path=path)
        self.assertFalse(self.external_state.exists())

    def test_reporting_export_is_owned_readonly_and_restore_fails_closed(self):
        path, metrics = self.reporting_database()
        before = path.read_bytes()
        payload = self.backup(a2a_reporting_database_path=path)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(
            verify_account_backup(payload)["a2a_reporting"],
            {"present": True, "task_count": 1},
        )
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            state = json.loads(archive.read("account.json"))["a2a_reporting"]
            task = state["tasks"][0]
            self.assertEqual(json.loads(task["payload_json"]), metrics)
            self.assertIn("fixture-model", task["artifact_text"])
            all_data = b"".join(archive.read(name) for name in archive.namelist())
            self.assertNotIn(b"other-owner-run", all_data)
            self.assertNotIn(str(path).encode(), all_data)
            self.assertNotIn("owner_id", json.dumps(state))
        with self.assertRaisesRegex(BackupError, "A2A reporting history"):
            restore_account_backup_to_empty_target(payload, self.database, 1)
        self.assertEqual(before, path.read_bytes())

    def test_reporting_schema_owner_and_payload_drift_are_rejected(self):
        path, _ = self.reporting_database()
        statements = [
            "ALTER TABLE a2a_reporting_tasks ADD COLUMN submit_token TEXT",
            "CREATE TABLE unexpected (secret TEXT)",
            "CREATE VIEW unexpected AS SELECT * FROM a2a_reporting_tasks",
            "CREATE TRIGGER unexpected AFTER INSERT ON a2a_reporting_tasks BEGIN SELECT 1; END",
            "UPDATE a2a_reporting_tasks SET owner_id='unmapped' WHERE owner_id=1",
            "UPDATE a2a_reporting_tasks SET payload_json='{}' WHERE owner_id=1",
            "UPDATE a2a_reporting_tasks SET run_id='mismatch' WHERE owner_id=1",
            "UPDATE a2a_reporting_tasks SET created_at='invalid' WHERE owner_id=1",
            "UPDATE a2a_reporting_tasks SET task_id='invalid' WHERE owner_id=1",
        ]
        for sql in statements:
            with self.subTest(sql=sql):
                connection = sqlite3.connect(path)
                try:
                    connection.execute("BEGIN")
                    connection.execute(sql)
                    # Export a disposable committed variant; restore the fixture afterward.
                    connection.commit()
                    with self.assertRaises(BackupError):
                        self.backup(a2a_reporting_database_path=path)
                finally:
                    connection.close()
                    shutil.rmtree(self.external_state)
                    path, _ = self.reporting_database()
        link = self.external_state / "symlink.sqlite3"
        link.symlink_to(path)
        with self.assertRaises(BackupError):
            self.backup(a2a_reporting_database_path=link)

    def test_reporting_empty_owner_store_is_present_and_not_restorable(self):
        path, _ = self.reporting_database()
        connection = sqlite3.connect(path)
        connection.execute("DELETE FROM a2a_reporting_tasks WHERE owner_id=1")
        connection.commit()
        connection.close()
        payload = self.backup(a2a_reporting_database_path=path)
        self.assertEqual(
            verify_account_backup(payload)["a2a_reporting"],
            {"present": True, "task_count": 0},
        )
        with self.assertRaisesRegex(BackupError, "A2A reporting history"):
            restore_account_backup_to_empty_target(payload, self.database, 1)

    def test_reporting_missing_constraints_are_not_treated_as_known_schema(self):
        path, _ = self.reporting_database()
        connection = sqlite3.connect(path)
        connection.executescript("""
            DROP TABLE a2a_reporting_tasks;
            CREATE TABLE a2a_reporting_tasks (
                task_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL,
                run_id TEXT NOT NULL, payload_json TEXT NOT NULL,
                artifact_text TEXT NOT NULL, created_at TEXT NOT NULL
            );
        """)
        connection.close()
        with self.assertRaisesRegex(BackupError, "Unsupported A2A reporting"):
            self.backup(a2a_reporting_database_path=path)

    def test_reporting_snapshot_is_consistent_during_wal_write(self):
        from cliosight_app.accounts import account_backup
        from a2a_reporting import _insert_or_get_task

        path, metrics = self.reporting_database()
        writer = sqlite3.connect(path)
        writer.execute("PRAGMA journal_mode=WAL").fetchone()
        writer.execute("SELECT COUNT(*) FROM a2a_reporting_tasks").fetchone()
        original_check = account_backup._check_integrity
        reporting_checks = []

        def check(connection):
            original_check(connection)
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='a2a_reporting_tasks'"
            ).fetchone():
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("DELETE FROM a2a_reporting_tasks")
                _insert_or_get_task(path, 1, dict(metrics, run_id="concurrent-run"))
                reporting_checks.append(True)

        try:
            with patch('cliosight_app.accounts.account_backup._check_integrity', side_effect=check):
                payload = self.backup(a2a_reporting_database_path=path)
            self.assertEqual(reporting_checks, [True])
            self.assertEqual(verify_account_backup(payload)["a2a_reporting"]["task_count"], 1)
            self.assertEqual(
                writer.execute(
                    "SELECT COUNT(*) FROM a2a_reporting_tasks WHERE owner_id=1"
                ).fetchone()[0], 2,
            )
        finally:
            writer.close()

    def test_reporting_checksum_manifest_and_semantics_are_verified(self):
        path, _ = self.reporting_database()
        payload = self.backup(a2a_reporting_database_path=path)

        def change_artifact(document, manifest):
            document["a2a_reporting"]["tasks"][0]["artifact_text"] = "altered"

        with self.assertRaisesRegex(BackupVerificationError, "entry failed"):
            verify_account_backup(self.rewrite_backup(payload, change_artifact, rehash=False))

        mutations = [
            lambda d, m: m["a2a_reporting"].update(task_count=2),
            lambda d, m: d["a2a_reporting"].update(present=False),
            lambda d, m: d["a2a_reporting"]["tasks"][0].update(owner_id=2),
            lambda d, m: d["a2a_reporting"]["tasks"][0].update(payload_json="{}"),
            lambda d, m: d["a2a_reporting"]["tasks"].append(d["a2a_reporting"]["tasks"][0]),
            lambda d, m: d.pop("a2a_reporting"),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), self.assertRaises(BackupVerificationError):
                verify_account_backup(self.rewrite_backup(payload, mutate))

    def test_legacy_archive_does_not_claim_reporting_coverage(self):
        def legacy(document, manifest):
            document.pop("a2a_reporting")
            manifest.pop("a2a_reporting")
            manifest["format_version"] = 1

        report = verify_account_backup(self.rewrite_backup(self.backup(), legacy))
        self.assertEqual(report["format_version"], 1)
        self.assertIsNone(report["a2a_reporting"])

    def test_backup_against_actual_app_init_db_schema_is_account_scoped(self):
        instance = self.root / f".account-init-backup-{uuid.uuid4().hex}"
        env = os.environ.copy()
        env["CLIOSIGHT_INSTANCE"] = str(instance)
        code = r'''
import json
import os
import sqlite3
import zipfile
from io import BytesIO
from pathlib import Path

from app import app, db, init_db, store_dataset_table
from cliosight_app.accounts.account_backup import build_account_database_backup, verify_account_backup
from cliosight_app.accounts.account_backup import restore_account_backup_to_empty_target
from werkzeug.security import generate_password_hash

app.config["DATABASE"] = str(Path(os.environ["CLIOSIGHT_INSTANCE"]) / "app.sqlite3")
init_db()
with app.app_context():
    connection = db()
    connection.execute("INSERT INTO users (id, username, password_hash) VALUES (1, ?, ?)",
                       ("fixture-alice", "fixture-hash-a"))
    connection.execute("INSERT INTO users (id, username, password_hash) VALUES (2, ?, ?)",
                       ("fixture-bob", "fixture-hash-b"))
    own_csv = "value\nalice-live\n"
    other_csv = "value\nbob-private\n"
    own_id = connection.execute(
        "INSERT INTO datasets (owner_id, name, content) VALUES (?, ?, ?)",
        (1, "fixture-owned", own_csv),
    ).lastrowid
    mysql_key = "a" * 32
    mysql_id = connection.execute(
        "INSERT INTO datasets "
        "(owner_id, name, content, storage_backend, storage_key) VALUES (?, ?, ?, ?, ?)",
        (1, "fixture-mysql", "value\nmysql-snapshot\n", "mysql", mysql_key),
    ).lastrowid
    other_id = connection.execute(
        "INSERT INTO datasets (owner_id, name, content) VALUES (?, ?, ?)",
        (2, "fixture-other", other_csv),
    ).lastrowid
    store_dataset_table(own_id, own_csv)
    store_dataset_table(other_id, other_csv)
    connection.execute(
        "INSERT INTO reports (owner_id, source_dataset_id, name, content, source_backend, stress_run_id) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (1, mysql_id, "fixture-report", "alice report", "mysql", "fixture-run"),
    )
    connection.execute(
        "INSERT INTO automation_configs (owner_id, kind, name, config_json, enabled) "
        "VALUES (?, ?, ?, ?, ?)",
        (1, "workflow", "fixture-workflow", "{}", 1),
    )
    config_id = connection.execute(
        "SELECT id FROM automation_configs WHERE owner_id=1"
    ).fetchone()[0]
    trigger_id = connection.execute(
        "INSERT INTO workflow_triggers "
        "(owner_id, workflow_config_id, name, kind, definition_json, enabled, "
        "webhook_token, webhook_secret, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (1, config_id, "fixture-webhook", "webhook",
         '{"trigger_type":"webhook","inputs":{}}', 1, "fixture-token", "fixture-secret",
         "created", "updated"),
    ).lastrowid
    connection.execute(
        "INSERT INTO automation_runs "
        "(owner_id, workflow_config_id, workflow_name, trigger_id, started_by, status, "
        "definition_json, inputs_json, queued_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (1, config_id, "fixture-workflow", trigger_id, "manual", "queued", "{}", "{}", "queued"),
    )
    notebook = (
        b'{"nbformat":4,"nbformat_minor":5,"metadata":{},'
        b'"cells":[{"cell_type":"code","execution_count":null,"metadata":{},'
        b'"outputs":[],"source":"print(1)","id":"fixture-cell"}]}'
    )
    connection.execute(
        "INSERT INTO notebooks (owner_id, name, content) VALUES (?, ?, ?)",
        (1, "fixture notebook", notebook),
    )
    connection.commit()

archive_bytes = build_account_database_backup(
    app.config["DATABASE"], 1,
    mysql_dataset_reader=lambda key: "value\nmysql-live\n" if key == mysql_key else "",
)
summary = verify_account_backup(archive_bytes)
with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
    record = json.loads(archive.read("account.json"))
    live_csv = archive.read(record["datasets"][0]["live_content_file"]).decode("utf-8")
    all_data = b"".join(archive.read(name) for name in archive.namelist())
assert summary["valid"] and summary["complete"]
assert summary["scope"] == "registered_account_database_data"
assert summary["coverage"]["mysql_schema_and_credentials"] == "not_included"
assert summary["datasets"] == 2
assert live_csv == own_csv
assert b"bob-private" not in all_data
assert b"fixture-hash" not in all_data
assert mysql_key.encode() not in all_data

source_path = app.config["DATABASE"]
target_path = Path(os.environ["CLIOSIGHT_INSTANCE"]) / "restore-target.sqlite3"
app.config["DATABASE"] = str(target_path)
init_db()
target_password_hash = generate_password_hash(
    "disposable-target-password", method="pbkdf2:sha256:1000"
)
with app.app_context():
    db().execute(
        "INSERT INTO users (id, username, password_hash) VALUES (?, ?, ?)",
        (9, "fresh-target", target_password_hash),
    )
    db().commit()
restore_result = restore_account_backup_to_empty_target(archive_bytes, target_path, 9)
with app.app_context():
    connection = db()
    restored_dataset = connection.execute(
        "SELECT id, owner_id, content, storage_backend, storage_key, allow_public_sql "
        "FROM datasets"
    ).fetchone()
    restored_report = connection.execute("SELECT * FROM reports").fetchone()
    restored_config = connection.execute("SELECT enabled FROM automation_configs").fetchone()
    restored_trigger = connection.execute(
        "SELECT enabled, webhook_token, webhook_secret FROM workflow_triggers"
    ).fetchone()
    restored_run = connection.execute("SELECT status, error FROM automation_runs").fetchone()
    restored_notebook = connection.execute("SELECT content FROM notebooks").fetchone()
    restored_auth = connection.execute(
        "SELECT username, password_hash FROM users WHERE id=9"
    ).fetchone()
    live_rows = connection.execute("SELECT value FROM dataset_1").fetchall()
    mysql_rows = connection.execute(    "SELECT value FROM dataset_2").fetchall()
assert restore_result["restore_performed"]
assert restore_result["mysql_datasets_recreated_as_sqlite"] == 1
assert restored_dataset["owner_id"] == 9
assert restored_dataset["storage_backend"] == "sqlite"
assert restored_dataset["storage_key"] is None
assert restored_dataset["allow_public_sql"] == 0
assert restored_report["owner_id"] == 9
assert restored_report["source_backend"] == "sqlite"
assert restored_report["stress_run_id"] == "fixture-run"
assert restored_config["enabled"] == 0
assert tuple(restored_trigger) == (0, None, None)
assert restored_run["status"] == "cancelled"
assert "requeue manually" in restored_run["error"]
assert restored_notebook["content"] == notebook
assert restored_auth["username"] == "fresh-target"
assert restored_auth["password_hash"] == target_password_hash
assert [row["value"] for row in live_rows] == ["alice-live"]
assert [row["value"] for row in mysql_rows] == ["mysql-live"]
source_connection = sqlite3.connect(source_path)
assert source_connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
assert source_connection.execute("SELECT COUNT(*) FROM datasets").fetchone()[0] == 3
assert source_connection.execute(
    "SELECT password_hash FROM users WHERE id=1"
).fetchone()[0] == "fixture-hash-a"
source_connection.close()
print(json.dumps(summary, sort_keys=True))
'''
        try:
            completed = subprocess.run(
                [sys.executable, "-c", code],
                cwd=self.root.parent,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(completed.stdout)
            self.assertTrue(result["valid"])
            self.assertEqual(result["datasets"], 2)
        finally:
            if instance.exists():
                shutil.rmtree(instance)


if __name__ == "__main__":
    unittest.main()
