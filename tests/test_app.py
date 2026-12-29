import hashlib
import io
import json
import multiprocessing
import os
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pandas as pd
import requests
import nbformat
import app as app_module
from cliosight_app.accounts import account_backup
from cliosight_app.accounts import account_integrity
from werkzeug.serving import make_server

from app import app, db, init_db, query_csv
from cliosight_client import CliosightClient
from data_preparation import prepare_rows


def _start_backup_process(process, instance_dir):
    previous_instance = os.environ.get("CLIOSIGHT_INSTANCE")
    os.environ["CLIOSIGHT_INSTANCE"] = str(instance_dir)
    try:
        process.start()
    finally:
        if previous_instance is None:
            os.environ.pop("CLIOSIGHT_INSTANCE", None)
        else:
            os.environ["CLIOSIGHT_INSTANCE"] = previous_instance


def _concurrent_backup_store(artifacts_dir, secret_key, payload, cap, start, results):
    import app as worker_app

    worker_app.app.config.update(
        BACKUP_ARTIFACTS_DIR=artifacts_dir, SECRET_KEY=secret_key
    )
    worker_app.MAX_ACCOUNT_BACKUP_STORAGE_BYTES = cap
    list_backups = worker_app._list_account_backups_unlocked

    def delayed_list(owner_id, directory):
        backups = list_backups(owner_id, directory)
        time.sleep(0.5)
        return backups

    worker_app._list_account_backups_unlocked = delayed_list
    start.wait(20)
    try:
        verification = account_backup.verify_account_backup(payload)
        metadata = worker_app._store_account_backup(1, payload, verification)
        results.put(("stored", metadata["id"]))
    except account_backup.BackupError as exc:
        results.put(("rejected", str(exc)))
    except Exception as exc:
        results.put(("error", f"{type(exc).__name__}: {exc}"))


def _concurrent_backup_list(artifacts_dir, secret_key, started, results):
    import app as worker_app
    import fcntl

    worker_app.app.config.update(
        BACKUP_ARTIFACTS_DIR=artifacts_dir, SECRET_KEY=secret_key
    )
    lock_flock = fcntl.flock

    def report_lock_attempt(descriptor, operation):
        if operation & fcntl.LOCK_EX:
            started.set()
        return lock_flock(descriptor, operation)

    fcntl.flock = report_lock_attempt
    try:
        backups = worker_app._list_account_backups(1)
        results.put(("ok", [item["id"] for item in backups]))
    except Exception as exc:
        results.put(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        fcntl.flock = lock_flock


def _crashed_backup_writer(artifacts_dir, secret_key, backup_id, payload, ready):
    import app as worker_app

    worker_app.app.config.update(
        BACKUP_ARTIFACTS_DIR=artifacts_dir, SECRET_KEY=secret_key
    )
    directory = worker_app._account_backup_directory(1, create=True)
    with worker_app._account_backup_storage_lock(directory):
        worker_app._write_private_file(directory / f"{backup_id}.zip", payload)
        ready.set()
        while True:
            time.sleep(1)


class PrototypeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        app.config.update(
            TESTING=True, DATABASE=str(Path(self.directory.name) / "test.sqlite3"),
            BACKUP_ARTIFACTS_DIR=str(Path(self.directory.name) / "backups"),
        )
        init_db()
        self.client = app.test_client()

    def tearDown(self):
        self.directory.cleanup()

    def test_data_table_expands_long_and_multiline_values_without_losing_text(self):
        long_value = "<script>'\r\n" + "x" * 30 + "</script>"
        with app.app_context():
            html = app.jinja_env.get_template("_table.html").render(
                table_headers=["short", "long", "lines", "empty"],
                table_rows=[["Alice", long_value, "line 1\nline 2", None]],
            )
        self.assertIn('class="table-wrap data-table-wrap"', html)
        self.assertIn('<td><div class="table-cell">Alice</div>', html)
        self.assertEqual(html.count('<details class="data-cell">'), 2)
        self.assertIn("&lt;script&gt;&#39;", html)
        self.assertNotIn("<script>", html)
        self.assertIn("line 1\nline 2", html)
        self.assertIn('<div class="table-cell">NULL</div>', html)
        copied = [json.loads(value) for value in re.findall(r"data-copy-value='([^']*)'", html)]
        self.assertEqual(copied, ["Alice", long_value, "line 1\nline 2", "NULL"])

    def test_query_editor_includes_independent_json_formatter(self):
        with app.test_request_context("/"):
            html = app.jinja_env.get_template("_query.html").render(
                csrf_token="token", sql="SELECT * FROM data", result=None,
            )
        self.assertIn('name="sql"', html)
        self.assertIn('id="json-formatter-input"', html)
        self.assertIn('type="button" class="secondary icon-button" data-json-paste', html)
        self.assertIn('type="button" class="secondary icon-button" data-json-format', html)
        self.assertNotIn('name="json-formatter-input"', html)

    def token(self, client):
        return client.get("/api/session").get_json()["csrf_token"]

    def post(self, client, path, data=None):
        values = dict(data or {})
        values["csrf_token"] = self.token(client)
        return client.post(path, data=values, follow_redirects=True)

    def account(self, client, username):
        response = self.post(client, "/register", {"username": username, "password": "password123"})
        self.assertIn(b"Account created", response.data)
        response = self.post(client, "/login", {"username": username, "password": "password123"})
        self.assertIn(b"<h1>Data Analysis</h1>", response.data)

    def upload(self, client):
        response = self.post(client, "/datasets", {
            "file": (io.BytesIO(b"name,amount\nAlice,10\nBob,20\n"), "example.csv"),
        })
        self.assertIn(b"CSV uploaded", response.data)
        return client.get("/api/datasets").get_json()["datasets"][0]["id"]

    def test_database_export_is_account_scoped_and_contains_live_sqlite_data(self):
        self.account(self.client, "alice")
        alice_id = self.upload(self.client)
        other = app.test_client()
        self.account(other, "bob")
        bob_id = self.upload(other)
        with app.app_context():
            db().execute(f"UPDATE dataset_{bob_id} SET name='Bob private'")
            db().commit()
        with app.app_context():
            db().execute(f"UPDATE dataset_{alice_id} SET amount='99' WHERE name='Alice'")
            db().execute(f"UPDATE dataset_{bob_id} SET name='Bob private'")
            db().commit()
        page = self.client.get("/").data
        self.assertIn(b"Download SQLite data", page)
        self.assertNotIn(b"Download MySQL data", page)
        response = self.post(self.client, "/database-export/sqlite")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["database"], "sqlite")
            self.assertEqual(manifest["datasets"], [
                {"name": "example.csv", "file": f"datasets/{alice_id}.csv"}
            ])
            content = archive.read(f"datasets/{alice_id}.csv")
            self.assertIn(b"Alice,99", content)
            self.assertNotIn(b"Bob private", content)
            self.assertNotIn(f"datasets/{bob_id}.csv", archive.namelist())

    def test_database_export_requires_session_csrf_and_used_database(self):
        visitor = app.test_client()
        response = visitor.post("/database-export/sqlite", data={"csrf_token": self.token(visitor)})
        self.assertEqual(response.status_code, 302)
        self.account(self.client, "alice")
        self.assertEqual(self.client.post("/database-export/sqlite").status_code, 400)
        response = self.post(self.client, "/database-export/mysql")
        self.assertEqual(response.status_code, 404)
        with patch.dict('cliosight_app.security_settings.ENDPOINT_REQUESTS_PER_MINUTE', {"download_database_export": 10}):
            self.assertEqual(self.post(self.client, "/database-export/postgresql").status_code, 404)

    def test_database_export_fails_for_missing_tables_and_size_limit(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        with patch('cliosight_app.accounts.account_backup.MAX_DATABASE_EXPORT_BYTES', 10):
            response = self.post(self.client, "/database-export/sqlite")
            self.assertEqual(response.status_code, 503)
            self.assertNotEqual(response.mimetype, "application/zip")
        with app.app_context():
            db().execute(f"DROP TABLE dataset_{dataset_id}")
            db().commit()
        response = self.post(self.client, "/database-export/sqlite")
        self.assertEqual(response.status_code, 503)
        self.assertNotEqual(response.mimetype, "application/zip")

    def test_database_export_mysql_uses_owned_storage_and_surfaces_failure(self):
        from cliosight_app.data import mysql_storage

        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        with app.app_context():
            db().executemany(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (?, 'mysql fixture', 'name\\nvalue\\n', 'mysql', ?)",
                [(1, "a" * 32), (2, "b" * 32)],
            )
            db().commit()
        self.assertIn(b"Download MySQL data", self.client.get("/").data)
        with patch("app.mysql_storage.read", return_value="name\nalice-live\n") as reader:
            response = self.post(self.client, "/database-export/mysql")
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual(archive.read("datasets/1.csv"), b"name\nalice-live\n")
                self.assertNotIn("datasets/2.csv", archive.namelist())
            reader.assert_called_once_with(app.config["MYSQL_INSTANCE"], "a" * 32)
        with patch("app.mysql_storage.read", side_effect=mysql_storage.MySQLStorageError("unavailable")):
            response = self.post(self.client, "/database-export/mysql")
            self.assertEqual(response.status_code, 503)
            self.assertNotEqual(response.mimetype, "application/zip")

    def test_database_export_rejects_shared_mysql_storage(self):
        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        with app.app_context():
            db().executemany(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (?, 'mysql fixture', 'name\\nvalue\\n', 'mysql', ?)",
                [(1, "a" * 32), (2, "a" * 32)],
            )
            db().commit()
        with patch("app.mysql_storage.read") as reader:
            response = self.post(self.client, "/database-export/mysql")
            self.assertEqual(response.status_code, 503)
            reader.assert_not_called()

    def test_account_database_backup_api_verifies_and_is_account_scoped(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        other = app.test_client()
        self.account(other, "bob")
        bob_id = self.upload(other)

        headers = {"X-CSRF-Token": self.token(self.client)}
        response = self.client.post("/api/account-backups", json={}, headers=headers)
        self.assertEqual(response.status_code, 201)
        result = response.get_json()
        backup_id = result["backup"]["id"]
        self.assertEqual(result["verification"]["scope"], "registered_account_database_data")
        self.assertTrue(result["verification"]["restore_supported"])
        self.assertEqual(
            result["verification"]["coverage"]["notebook_working_files"], "not_included"
        )

        listed = self.client.get("/api/account-backups").get_json()["backups"]
        self.assertEqual([item["id"] for item in listed], [backup_id])
        self.assertTrue(self.client.post(
            f"/api/account-backups/{backup_id}/verify",
            json={}, headers={"X-CSRF-Token": self.token(self.client)},
        ).get_json()["verification"]["valid"])
        download = self.client.get(f"/api/account-backups/{backup_id}/download")
        self.assertEqual(download.status_code, 200)
        report = account_backup.verify_account_backup(download.data)
        self.assertEqual(report["datasets"], 1)
        with zipfile.ZipFile(io.BytesIO(download.data)) as archive:
            all_data = b"".join(archive.read(name) for name in archive.namelist())
        self.assertIn(f"datasets/{dataset_id}.csv".encode(), all_data)
        self.assertNotIn(f"datasets/{bob_id}.csv".encode(), all_data)
        self.assertNotIn(b"Bob private", all_data)
        self.assertEqual(other.get(f"/api/account-backups/{backup_id}").status_code, 404)
        metadata_path = Path(app.config["BACKUP_ARTIFACTS_DIR"]) / "1" / f"{backup_id}.json"
        stored_metadata = json.loads(metadata_path.read_text())
        stored_metadata["created_at"] = "2026-01-01T00:00:00+00:00"
        metadata_path.write_text(json.dumps(stored_metadata))
        self.assertEqual(self.client.get(f"/api/account-backups/{backup_id}").status_code, 503)

    def test_account_database_backup_fails_closed_when_mysql_data_is_unreadable(self):
        self.account(self.client, "alice")
        with app.app_context():
            db().execute(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (1, 'private mysql', 'name\\nvalue\\n', 'mysql', ?)", ("a" * 32,)
            )
            db().commit()
        with patch("app.mysql_storage.read", side_effect=RuntimeError("private failure")):
            response = self.client.post(
                "/api/account-backups", json={},
                headers={"X-CSRF-Token": self.token(self.client)},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.get("/api/account-backups").get_json()["backups"], [])

    def test_concurrent_backup_creates_serialize_the_account_storage_cap(self):
        self.account(self.client, "alice")
        payload = account_backup.build_account_database_backup(app.config["DATABASE"], 1)
        context = multiprocessing.get_context("spawn")
        start = context.Event()
        results = context.Queue()
        processes = [
            context.Process(
                target=_concurrent_backup_store,
                args=(
                    app.config["BACKUP_ARTIFACTS_DIR"], app.config["SECRET_KEY"],
                    payload, len(payload), start, results,
                ),
            )
            for _ in range(2)
        ]
        instance_dir = Path(self.directory.name) / "worker-instance"
        try:
            for process in processes:
                _start_backup_process(process, instance_dir)
            start.set()
            outcomes = [results.get(timeout=30) for _ in processes]
        finally:
            start.set()
            for process in processes:
                process.join(20)
                if process.is_alive():
                    process.terminate()
                    process.join(5)

        self.assertEqual(sorted(result[0] for result in outcomes), ["rejected", "stored"])
        self.assertTrue(all(process.exitcode == 0 for process in processes))
        backups = app_module._list_account_backups(1)
        self.assertEqual(len(backups), 1)
        self.assertLessEqual(sum(item["size_bytes"] for item in backups), len(payload))

    def test_backup_listing_waits_for_atomic_pair_publication(self):
        self.account(self.client, "alice")
        payload = account_backup.build_account_database_backup(app.config["DATABASE"], 1)
        verification = account_backup.verify_account_backup(payload)
        directory = app_module._account_backup_directory(1, create=True)
        backup_id = uuid.uuid4().hex
        metadata = {
            "id": backup_id,
            "created_at": verification["created_at"],
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        signed = {
            **metadata,
            "auth_tag": app_module._backup_metadata_signature(metadata),
        }
        context = multiprocessing.get_context("spawn")
        started = context.Event()
        results = context.Queue()
        process = context.Process(
            target=_concurrent_backup_list,
            args=(app.config["BACKUP_ARTIFACTS_DIR"], app.config["SECRET_KEY"], started, results),
        )
        process_started = False
        try:
            with app_module._account_backup_storage_lock(directory):
                app_module._write_private_file(directory / f"{backup_id}.zip", payload)
                _start_backup_process(process, Path(self.directory.name) / "worker-instance")
                process_started = True
                self.assertTrue(started.wait(30))
                with self.assertRaises(queue.Empty):
                    results.get(timeout=0.3)
                app_module._write_private_file(
                    directory / f"{backup_id}.json",
                    json.dumps(signed, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                )
        finally:
            if process_started:
                process.join(20)
                if process.is_alive():
                    process.terminate()
                    process.join(5)

        self.assertEqual(process.exitcode, 0)
        status, listed = results.get(timeout=10)
        self.assertEqual(status, "ok")
        self.assertIn(backup_id, listed)

    def test_crashed_backup_writer_releases_lock_and_preserves_old_artifacts(self):
        self.account(self.client, "alice")
        payload = account_backup.build_account_database_backup(app.config["DATABASE"], 1)
        verification = account_backup.verify_account_backup(payload)
        previous = app_module._store_account_backup(1, payload, verification)
        directory = app_module._account_backup_directory(1)
        orphan_id = uuid.uuid4().hex
        context = multiprocessing.get_context("spawn")
        ready = context.Event()
        process = context.Process(
            target=_crashed_backup_writer,
            args=(
                app.config["BACKUP_ARTIFACTS_DIR"], app.config["SECRET_KEY"],
                orphan_id, payload, ready,
            ),
        )
        _start_backup_process(process, Path(self.directory.name) / "worker-instance")
        self.assertTrue(ready.wait(30))
        process.terminate()
        process.join(10)

        self.assertFalse(process.is_alive())
        self.assertTrue((directory / f"{previous['id']}.zip").is_file())
        self.assertTrue((directory / f"{previous['id']}.json").is_file())
        self.assertTrue((directory / f"{orphan_id}.zip").is_file())
        self.assertFalse((directory / f"{orphan_id}.json").exists())
        with self.assertRaises(account_backup.BackupError):
            app_module._list_account_backups(1)
        self.assertTrue((directory / f"{previous['id']}.zip").is_file())

    def test_backup_write_collision_never_deletes_existing_artifact(self):
        self.account(self.client, "alice")
        payload = account_backup.build_account_database_backup(app.config["DATABASE"], 1)
        verification = account_backup.verify_account_backup(payload)
        previous = app_module._store_account_backup(1, payload, verification)

        with patch("app.uuid.uuid4") as make_uuid:
            make_uuid.return_value.hex = previous["id"]
            with self.assertRaises(FileExistsError):
                app_module._store_account_backup(1, payload, verification)

        directory = app_module._account_backup_directory(1)
        self.assertTrue((directory / f"{previous['id']}.zip").is_file())
        self.assertTrue((directory / f"{previous['id']}.json").is_file())
        self.assertEqual(
            [item["id"] for item in app_module._list_account_backups(1)],
            [previous["id"]],
        )

    def test_partial_integrity_check_is_authenticated_and_csrf_protected(self):
        self.assertEqual(self.post(self.client, "/integrity-check").status_code, 200)
        self.account(self.client, "alice")
        self.assertEqual(self.client.post("/integrity-check").status_code, 400)
        result = self.post(self.client, "/integrity-check", {"checks": list(account_integrity.DEFAULT_CHECKS)})
        self.assertIn(b"No issues found in the checks performed", result.data)
        self.assertIn(b"does not verify MySQL data", result.data)
        self.assertIn(b"does not repair or back up data", result.data)

    def test_partial_integrity_check_reports_only_owned_record_findings(self):
        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        bob_dataset = self.upload(other)
        with app.app_context():
            connection = db()
            alice_id = connection.execute(
                "SELECT id FROM users WHERE username = 'alice'"
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO reports (owner_id, source_dataset_id, name, content) "
                "VALUES (?, ?, 'cross-owner', 'a\\nb\\n')", (alice_id, bob_dataset)
            )
            connection.execute(
                "INSERT INTO notebooks (owner_id, name, content) VALUES (?, ?, ?)",
                (alice_id, "broken", b"invalid notebook"),
            )
            connection.execute(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (?, 'mysql', 'a\\nb\\n', 'mysql', ?)", (alice_id, "a" * 32)
            )
            connection.execute("DROP TABLE dataset_%d" % bob_dataset)
            connection.commit()
        alice_result = self.post(self.client, "/integrity-check", {"checks": list(account_integrity.DEFAULT_CHECKS)})
        self.assertIn(b"1 owned notebook(s) have invalid stored content", alice_result.data)
        self.assertIn(b"1 owned record reference(s) point to another account", alice_result.data)
        self.assertIn(b"(1 dataset(s))", alice_result.data)
        self.assertNotIn(b"dataset table(s) are missing", alice_result.data)
        bob_result = self.post(other, "/integrity-check", {"checks": list(account_integrity.DEFAULT_CHECKS)})
        self.assertIn(b"1 owned SQLite dataset table(s) are missing", bob_result.data)
        self.assertNotIn(b"invalid stored content", bob_result.data)
        self.assertNotIn(b"point to another account", bob_result.data)

    def test_partial_integrity_check_fails_if_database_unavailable(self):
        self.account(self.client, "alice")
        with patch.dict(app.config, {"DATABASE": str(Path(self.directory.name) / "missing.sqlite3")}):
            result = self.post(self.client, "/integrity-check", {"checks": list(account_integrity.DEFAULT_CHECKS)})
            self.assertEqual(result.status_code, 503)
            self.assertIn(b"could not be completed", result.data)

    def test_integrity_api_runs_only_selected_checks_and_validates_input(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        with app.app_context():
            db().execute("DROP TABLE dataset_%d" % dataset_id)
            db().commit()
        headers = {"X-CSRF-Token": self.token(self.client)}
        invalid = self.client.post("/api/integrity-check", headers=headers, json={"checks": []})
        self.assertEqual(invalid.status_code, 400)
        selected = self.client.post(
            "/api/integrity-check", headers=headers, json={"checks": ["dataset_tables"]}
        )
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(selected.json["checks_performed"], ["dataset_tables"])
        self.assertIsNone(selected.json["notebooks_checked"])
        self.assertIn("1 owned SQLite dataset table(s) are missing.", selected.json["issues"])

    def test_integrity_check_excludes_unselected_categories(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        with app.app_context():
            db().execute("DROP TABLE dataset_%d" % dataset_id)
            db().commit()
        headers = {"X-CSRF-Token": self.token(self.client)}
        response = self.client.post(
            "/api/integrity-check", headers=headers, json={"checks": ["notebook_format"]}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["checks_performed"], ["notebook_format"])
        self.assertEqual(response.json["issues"], [])
        self.assertIsNone(response.json["datasets_checked"])

    def test_reporting_integrity_is_owner_scoped_and_fails_for_corrupt_history(self):
        from a2a_reporting import _initialize_database, _insert_or_get_task

        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        report_db = Path(self.directory.name).resolve() / "reporting.sqlite3"
        _initialize_database(report_db)
        metrics = {
            "schema_version": 1, "run_id": "alice-run", "period_start": "2026-01-01",
            "period_end": "2026-01-01", "workload": "fixture", "model": "fixture-model",
            "test_count": 1, "failure_count": 0, "mean_latency_ms": 3,
            "p95_latency_ms": 3, "token_usage": None,
        }
        _insert_or_get_task(report_db, 1, metrics)
        _insert_or_get_task(report_db, 2, dict(metrics, run_id="bob-run"))
        with sqlite3.connect(report_db) as connection:
            connection.execute("UPDATE a2a_reporting_tasks SET payload_json='{}' WHERE owner_id=2")

        settings = {"A2A_REPORT_OWNER_ID": 1, "A2A_REPORTING_DATABASE": report_db}
        with patch.dict(app.config, settings):
            self.assertIn(b"A2A reporting history", self.client.get("/").data)
            self.assertNotIn(b"A2A reporting history", other.get("/").data)
            headers = {"X-CSRF-Token": self.token(self.client)}
            response = self.client.post(
                "/api/integrity-check", headers=headers, json={"checks": ["reporting_history"]}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["reporting_tasks_checked"], 1)
            self.assertEqual(response.json["issues"], [])
            other_response = other.post(
                "/api/integrity-check",
                headers={"X-CSRF-Token": self.token(other)},
                json={"checks": ["reporting_history"]},
            )
            self.assertEqual(other_response.status_code, 503)
            with sqlite3.connect(report_db) as connection:
                connection.execute(
                    "UPDATE a2a_reporting_tasks SET payload_json='{}' WHERE owner_id=1"
                )
            response = self.client.post(
                "/api/integrity-check", headers=headers, json={"checks": ["reporting_history"]}
            )
            self.assertEqual(response.status_code, 503)

    def test_reporting_integrity_fails_if_not_configured(self):
        self.account(self.client, "alice")
        response = self.client.post(
            "/api/integrity-check",
            headers={"X-CSRF-Token": self.token(self.client)},
            json={"checks": ["reporting_history"]},
        )
        self.assertEqual(response.status_code, 503)

    def test_live_scoreboard_reports_owner_scoped_complete_runs(self):
        from a2a_reporting import _initialize_database, _insert_or_get_task
        from tests.test_a2a_reporting import A2AReportingReceiverTests as Fixtures

        self.assertEqual(self.client.get("/api/stress-scoreboard").status_code, 401)
        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        report_db = Path(self.directory.name).resolve() / "reporting.sqlite3"
        _initialize_database(report_db)
        payload = Fixtures.detailed_metrics()
        payload.update(schema_version=3, run_id="original-run", workload="complete-run")
        _insert_or_get_task(report_db, 1, payload)
        _insert_or_get_task(report_db, 1, Fixtures.metrics("old-aggregate"))
        with patch.dict(app.config, {"A2A_REPORTING_DATABASE": report_db}):
            response = self.client.get("/api/stress-scoreboard")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(len(response.json["runs"]), 1)
            run = response.json["runs"][0]
            self.assertEqual((run["passed"], run["tests"], run["score_percent"]), (0, 1, 0))
            self.assertEqual(run["model"], payload["model"])
            self.assertEqual(self.client.get(run["report_url"]).status_code, 200)
            self.assertEqual(other.get("/api/stress-scoreboard").json["runs"], [])
            next_payload = json.loads(json.dumps(payload))
            next_payload["run_id"] = "next-run"
            next_payload["records"][0]["run_id"] = "next-run"
            next_payload["records"][0]["verdict"]["pass"] = True
            next_payload["failure_count"] = 0
            _insert_or_get_task(report_db, 1, next_payload)
            refreshed = self.client.get("/api/stress-scoreboard").json["runs"]
            self.assertEqual(len(refreshed), 2)
            self.assertEqual(next(row["score_percent"] for row in refreshed if row["run_id"] == "next-run"), 100)
            with sqlite3.connect(report_db) as connection:
                connection.execute("UPDATE a2a_reporting_tasks SET payload_json='not json'")
            self.assertEqual(self.client.get("/api/stress-scoreboard").status_code, 503)

    def test_scoreboard_explains_available_filters(self):
        self.account(self.client, "alice")
        response = self.client.get("/stress-scoreboard")
        self.assertEqual(response.status_code, 200)
        for control in ("source", "model", "difficulty", "language"):
            self.assertIn(('id="scoreboard-%s"' % control).encode(), response.data)
        self.assertIn(b"excluded when either filter is selected", response.data)
        for count in ("visible", "run", "demo"):
            self.assertIn(('id="scoreboard-%s-count"' % count).encode(), response.data)
        self.assertIn(b"not a matched-case comparison", response.data)
        self.assertIn(b'aria-label="Scoreboard pages above results"', response.data)
        self.assertIn(b'aria-label="Scoreboard pages below chart"', response.data)

    def test_live_scoreboard_fails_if_receiver_not_configured(self):
        self.account(self.client, "alice")
        with patch.dict(app.config, {"A2A_REPORTING_DATABASE": None}):
            self.assertEqual(self.client.get("/api/stress-scoreboard").status_code, 503)

    def test_live_scoreboard_includes_only_owned_demo_aggregates(self):
        from a2a_reporting import _initialize_database

        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        report_db = Path(self.directory.name).resolve() / "reporting.sqlite3"
        _initialize_database(report_db)
        header = ",".join(app_module.stress_test_dataset.DEMO_SUMMARY_COLUMNS)
        content = header + "\n2026-12-23,Historical demo,model-a,Easy,Report name,en,2,1,3,66.67\n"
        with app.app_context():
            dataset_id = app_module.create_dataset_record("demo.csv", content, 1)
            db().execute("UPDATE datasets SET stress_demo_scoreboard=1 WHERE id=?", (dataset_id,))
            db().commit()
        with patch.dict(app.config, {"A2A_REPORTING_DATABASE": report_db}):
            response = self.client.get("/api/stress-scoreboard")
            self.assertEqual(response.status_code, 200)
            group = response.json["demo_groups"][0]
            self.assertEqual((group["passed"], group["tests"], group["score_percent"]), (2, 3, 66.67))
            self.assertEqual((group["difficulty"], group["language"]), ("Easy", "en"))
            self.assertEqual(self.client.get(group["report_url"]).status_code, 200)
            self.assertEqual(other.get("/api/stress-scoreboard").json["demo_groups"], [])
            with app.app_context():
                db().execute("UPDATE datasets SET content=? WHERE id=?", (content.replace(",2,1,3,", ",2,2,3,"), dataset_id))
                db().commit()
            self.assertEqual(self.client.get("/api/stress-scoreboard").status_code, 503)

    def test_demo_scoreboard_source_migration_preserves_owner(self):
        self.account(self.client, "alice")
        with app.app_context():
            dataset_id = app_module.create_dataset_record("demo.csv", "value\n1\n", 1)
            db().execute("CREATE TABLE stress_demo_scoreboard_sources (dataset_id INTEGER, owner_id INTEGER)")
            db().execute("INSERT INTO stress_demo_scoreboard_sources VALUES (?, ?)", (dataset_id, 1))
            db().commit()
        init_db()
        with app.app_context():
            self.assertEqual(db().execute(
                "SELECT stress_demo_scoreboard FROM datasets WHERE id=?", (dataset_id,)
            ).fetchone()[0], 1)
            self.assertIsNone(db().execute(
                "SELECT 1 FROM sqlite_master WHERE name='stress_demo_scoreboard_sources'"
            ).fetchone())

    def test_mysql_integrity_reads_only_owned_datasets_and_fails_closed(self):
        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        with app.app_context():
            connection = db()
            connection.executemany(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (?, 'mysql fixture', 'name\\nvalue\\n', 'mysql', ?)",
                [(1, "a" * 32), (2, "b" * 32)],
            )
            connection.commit()
        headers = {"X-CSRF-Token": self.token(self.client)}
        checks = {"checks": ["dataset_tables", "mysql_datasets"]}
        with patch("app.mysql_storage.read", return_value="name\nvalue\n") as reader:
            response = self.client.post("/api/integrity-check", headers=headers, json=checks)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["mysql_datasets_checked"], 1)
            self.assertEqual(response.json["mysql_datasets_unchecked"], 0)
            reader.assert_called_once_with(app.config["MYSQL_INSTANCE"], "a" * 32)
        with patch("app.mysql_storage.read", return_value="name,amount\ninvalid\n"):
            response = self.client.post("/api/integrity-check", headers=headers, json=checks)
            self.assertEqual(response.status_code, 503)

    def test_mysql_integrity_fails_if_storage_unavailable(self):
        from cliosight_app.data import mysql_storage

        self.account(self.client, "alice")
        with app.app_context():
            db().execute(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (1, 'mysql fixture', 'name\\nvalue\\n', 'mysql', ?)", ("a" * 32,)
            )
            db().commit()
        with patch("app.mysql_storage.read", side_effect=mysql_storage.MySQLStorageError("unavailable")):
            response = self.client.post(
                "/api/integrity-check",
                headers={"X-CSRF-Token": self.token(self.client)},
                json={"checks": ["mysql_datasets"]},
            )
            self.assertEqual(response.status_code, 503)

    def test_mysql_integrity_does_not_read_shared_storage_key(self):
        self.account(self.client, "alice")
        other = app.test_client()
        self.account(other, "bob")
        with app.app_context():
            db().executemany(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (?, 'mysql fixture', 'name\\nvalue\\n', 'mysql', ?)",
                [(1, "a" * 32), (2, "a" * 32)],
            )
            db().commit()
        with patch("app.mysql_storage.read") as reader:
            response = self.client.post(
                "/api/integrity-check",
                headers={"X-CSRF-Token": self.token(self.client)},
                json={"checks": ["dataset_tables", "mysql_datasets"]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["mysql_datasets_checked"], 0)
        self.assertEqual(response.json["mysql_datasets_unchecked"], 1)
        self.assertIn("1 owned MySQL dataset(s) have shared storage keys and were not read.",
                      response.json["issues"])
        reader.assert_not_called()

    @patch("app.jupyter_admin.managed_process", new=lambda root: 123)
    def test_demo_notebook_has_jupyter_only_authentication(self):
        self.account(self.client, "alice")
        path = "/notebooks/automation_demo.ipynb"
        opened = self.post(self.client, path + "/open")
        self.assertIn(b"http://localhost:8889/lab/tree/notebooks/automation_demo.ipynb", opened.data)
        self.assertNotIn(b"Notebook password", self.client.get("/").data)
        self.assertEqual(self.post(self.client, "/notebooks/unknown.ipynb/open").status_code, 404)
        download = path + "/download"
        self.assertIn(f'href="{download}">Download</a>'.encode(), self.client.get("/").data)
        with self.client.get(download) as response:
            self.assertEqual(response.data, (Path(__file__).resolve().parents[1] / "notebooks" / "automation_demo.ipynb").read_bytes())
            self.assertIn("attachment; filename=automation_demo.ipynb", response.headers["Content-Disposition"])
        self.assertEqual(self.client.get("/notebooks/unknown.ipynb/download").status_code, 404)
        with patch.dict("app.SECURITY", {"HOSTED": True}):
            self.assertEqual(self.client.get(download).status_code, 404)

    def test_remove_demo_only_from_own_list_without_affecting_quota(self):
        self.account(self.client, "alice")
        name = "automation_demo.ipynb"
        path = f"/notebooks/demos/{name}/hide"
        with patch("app.ROOT", Path(self.directory.name).resolve()) as root:
            original = root / "notebooks" / name
            original.parent.mkdir()
            original.write_bytes(b"unchanged")
            with patch('cliosight_app.notebooks.notebook_storage.MAX_NOTEBOOKS', 1):
                self.assertIn(f'action="{path}"'.encode(), self.client.get("/").data)
                self.assertEqual(self.client.post(path).status_code, 400)
                self.assertEqual(self.post(self.client, "/notebooks/demos/unknown.ipynb/hide").status_code, 404)
                with patch.dict("app.SECURITY", {"HOSTED": True}):
                    self.assertEqual(self.post(self.client, path).status_code, 404)
                self.assertIn(b"(0/1)", self.client.get("/").data)
                self.assertEqual(self.post(self.client, "/notebooks/create", {"name": "New"}).status_code, 200)
                removed = self.post(self.client, path)
                self.assertIn(b"(1/1)", removed.data)
                self.assertNotIn(name.encode(), self.client.get("/").data)
                self.assertEqual(self.post(self.client, "/notebooks/create", {"name": "Extra"}).status_code, 409)
                other = app.test_client()
                self.account(other, "bob")
                self.assertIn(name.encode(), other.get("/").data)
                self.assertEqual(original.read_bytes(), b"unchanged")

    def test_jupyter_password_requires_primary_account_password(self):
        self.account(self.client, "primary")
        self.assertIn(b"Change JupyterLab password", self.client.get("/").data)
        other = app.test_client()
        self.account(other, "secondary")
        with patch("app.jupyter_admin.set_password_and_restart") as restart:
            forbidden = self.post(other, "/admin/jupyter-password", {
                "account_password": "password123", "new_jupyter_password": "new-password",
                "confirm_jupyter_password": "new-password"})
            self.assertEqual(forbidden.status_code, 403)
            restart.assert_not_called()
            wrong = self.post(self.client, "/admin/jupyter-password", {
                "account_password": "wrong-password", "new_jupyter_password": "new-password",
                "confirm_jupyter_password": "new-password"})
            self.assertEqual(wrong.status_code, 403)
            restart.assert_not_called()
            changed = self.post(self.client, "/admin/jupyter-password", {
                "account_password": "password123", "new_jupyter_password": "unique-jupyter-secret",
                "confirm_jupyter_password": "unique-jupyter-secret"})
            self.assertEqual(changed.status_code, 200)
            restart.assert_called_once_with("unique-jupyter-secret", Path(__file__).resolve().parents[1])
            self.assertNotIn(b"unique-jupyter-secret", changed.data)

    @patch("app.jupyter_admin.managed_process", new=lambda root: 123)
    def test_private_notebook_source_and_replacement(self):
        self.account(self.client, "alice")
        doc = nbformat.v4.new_notebook(metadata={"language_info": {"name": "python"}, "extra": 1},
            cells=[nbformat.v4.new_markdown_cell("<b>raw text</b>"),
                   nbformat.v4.new_code_cell("raise Exception()", execution_count=2,
                       metadata={"extra": 1}, outputs=[nbformat.v4.new_output(
                           "stream", name="stdout", text="old output")])])
        def upload():
            return {"file": (io.BytesIO(json.dumps(doc).encode()), "demo.ipynb")}

        home = self.post(self.client, "/notebooks", upload())
        self.assertIn(b"(1/10)", home.data)
        self.assertIn(b'/notebooks/automation_demo.ipynb/open', home.data)
        self.assertIn(b'target="_blank"', home.data)
        item, = self.client.get("/api/notebooks").json["notebooks"]
        path = f"/api/notebooks/{item['id']}"
        self.assertIn(f'href="{path}/download">Download</a>'.encode(), home.data)
        page = self.client.get(f"/notebooks/{item['id']}")
        self.assertIn(b"&lt;b&gt;raw text&lt;/b&gt;", page.data)
        self.assertNotIn(b"old output", page.data)
        open_path = f"/notebooks/{item['id']}/open"
        with patch("app.ROOT", Path(self.directory.name).resolve()) as root:
            self.assertEqual(self.post(self.client, f"/notebooks/0{item['id']}/open").status_code, 404)
            opened = self.post(self.client, open_path)
            copy, = root.glob("notebook-work/*/*.ipynb")
            self.assertIn(("http://localhost:8889/lab/tree/" + copy.relative_to(root).as_posix()).encode(),
                          opened.data)
            self.assertEqual(copy.read_bytes(), self.client.get(path).data)
            copy.write_text("Local edits")
            self.post(self.client, open_path)
            self.assertEqual(copy.read_text(), "Local edits")
        with patch.dict("app.SECURITY", {"HOSTED": True}):
            self.assertNotIn(b"localhost:8888", self.client.get("/").data)
            self.assertEqual(self.post(self.client, open_path).status_code, 404)
        download = self.client.get(path + "/download")
        self.assertEqual(len(download.data), item["size_bytes"])
        self.assertIn("attachment", download.headers["Content-Disposition"])
        saved = self.client.get(path).json
        nbformat.validate(saved)
        self.assertEqual(saved, json.loads(download.data))
        self.assertEqual(list(saved["metadata"]), ["kernelspec"])
        code = saved["cells"][1]
        self.assertEqual((code["metadata"], code["execution_count"], code["outputs"]), ({}, None, []))
        self.assertEqual(code["source"], "raise Exception()")
        other = app.test_client()
        self.account(other, "bob")
        headers = {"X-CSRF-Token": self.token(other)}
        self.assertEqual(other.get("/api/notebooks").json["notebooks"], [])
        self.assertEqual(self.post(other, open_path).status_code, 404)
        for response in (other.get(path), other.get(path + "/download"),
                         other.put(path, headers=headers, data=upload()), other.delete(path, headers=headers)):
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 400)
        self.assertEqual(self.client.get(path).json, saved)
        delete_path = f"/notebooks/{item['id']}/delete"
        self.assertIn(f'action="{delete_path}"'.encode(), home.data)
        self.assertEqual(self.post(other, delete_path).status_code, 404)
        self.assertEqual(self.client.post(delete_path).status_code, 400)
        deleted = self.post(self.client, delete_path)
        self.assertIn(b"Notebook deleted.", deleted.data)
        self.assertIn(b"(0/10)", deleted.data)
        self.assertNotIn(b"Delete the stored notebook?", deleted.data)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(copy.read_text(), "Local edits")

    @patch("app.jupyter_admin.managed_process", new=lambda root: 123)
    def test_create_blank_python_notebook_and_open_working_copy(self):
        self.account(self.client, "alice")
        path = "/notebooks/create"
        self.assertEqual(self.client.post(path, data={"name": "Missing token"}).status_code, 400)
        for name in ("  ", ".ipynb", "folder/name", "x" * 175):
            self.assertEqual(self.post(self.client, path, {"name": name}).status_code, 400)
        with patch("app.ROOT", Path(self.directory.name).resolve()) as root:
            opened = self.post(self.client, path, {"name": " Analysis "})
            copy, = root.glob("notebook-work/*/*.ipynb")
            self.assertIn(("http://localhost:8889/lab/tree/" + copy.relative_to(root).as_posix()).encode(),
                          opened.data)
            item, = self.client.get("/api/notebooks").json["notebooks"]
            self.assertEqual(item["name"], "Analysis.ipynb")
            self.assertEqual(copy.read_bytes(), self.client.get(f"/api/notebooks/{item['id']}/download").data)
            doc = nbformat.read(copy, as_version=4)
            nbformat.validate(doc)
            self.assertEqual(doc.metadata.kernelspec.name, "python3")
            cell, = doc.cells
            self.assertEqual((cell.cell_type, cell.source, cell.outputs, cell.execution_count),
                             ("code", "", [], None))
            self.assertIn(b"(1/10)", self.client.get("/").data)
        self.assertIn(b"(1/10)", self.client.get("/").data)
        with patch.dict("app.SECURITY", {"HOSTED": True}):
            home = self.post(self.client, path, {"name": "Hosted.ipynb"})
            self.assertIn(b"Hosted.ipynb", home.data)
            self.assertNotIn(b".ipynb.ipynb", home.data)
            self.assertNotIn(b"localhost:8888", home.data)
            self.assertIn(b"(2/10)", home.data)

    def test_managed_lab_must_be_verified_before_signin_or_open(self):
        self.account(self.client, "alice")
        with patch("app.jupyter_admin.managed_process", return_value=None):
            self.assertEqual(self.client.get("/notebooks/lab").status_code, 503)
            self.assertEqual(self.post(self.client, "/notebooks/automation_demo.ipynb/open").status_code, 503)
            created = self.post(self.client, "/notebooks/create", {"name": "Offline"})
            self.assertIn(b"Notebook created, but managed JupyterLab is unavailable", created.data)
            self.assertEqual(len(self.client.get("/api/notebooks").json["notebooks"]), 1)
        with patch("app.jupyter_admin.managed_process", return_value=123):
            response = self.client.get("/notebooks/lab")
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers["Location"], "http://localhost:8889/lab/tree/")

    def test_notebook_verification_is_owner_scoped_and_csrf_protected(self):
        self.account(self.client, "alice")
        doc = nbformat.v4.new_notebook(
            metadata={"language_info": {"name": "python"}},
            cells=[nbformat.v4.new_code_cell("return 1")],
        )
        response = self.post(self.client, "/api/notebooks", {
            "file": (io.BytesIO(json.dumps(doc).encode()), "syntax.ipynb"),
        })
        notebook_id = response.json["id"]
        path = f"/api/notebooks/{notebook_id}/verify"

        self.assertEqual(self.client.post(path).status_code, 400)
        checked = self.client.post(path, headers={"X-CSRF-Token": self.token(self.client)})
        self.assertEqual(checked.status_code, 200)
        result = checked.get_json()
        self.assertFalse(result["valid"])
        self.assertEqual(result["checked_cells"], 1)
        self.assertEqual(result["syntax_errors"][0]["cell"], 1)
        self.assertIn("return", result["syntax_errors"][0]["message"])
        self.assertEqual(result["scope"], "python_syntax_and_approved_api_policy")
        self.assertEqual(result["policy_violations"], [])
        self.assertFalse(result["execution_performed"])

        page = self.post(self.client, f"/notebooks/{notebook_id}/verify")
        self.assertIn(b"Static verification findings", page.data)
        self.assertIn(b"No code was executed", page.data)

        other = app.test_client()
        self.account(other, "bob")
        forbidden = other.post(
            path, headers={"X-CSRF-Token": self.token(other)})
        self.assertEqual(forbidden.status_code, 404)

    def test_notebook_limits_and_recovery(self):
        self.account(self.client, "alice")
        page = self.client.get("/")
        self.assertIn(b"(0/10)", page.data)
        self.assertIn(b"demos excluded", page.data)
        self.assertNotRegex(page.data, rb'aria-controls="new-notebook"[^>]*disabled')
        for demo in ("automation_demo.ipynb", "cliosight_methods_demo.ipynb",
                     "finance_collections_demo.ipynb"):
            self.assertIn(demo.encode(), page.data)
        headers = {"X-CSRF-Token": self.token(self.client)}
        def save(data, path="/api/notebooks", method="POST", name="demo.ipynb"):
            return self.client.open(path, method=method, headers=headers,
                                    data={"file": (io.BytesIO(data), name)})

        doc = {"nbformat": 4, "nbformat_minor": 4, "metadata": {"language_info": {"name": "python"}},
               "cells": []}
        data = json.dumps(doc).encode()
        self.assertEqual(save(data, name="bad.py").status_code, 400)
        self.assertEqual(save(b"not JSON").status_code, 400)
        cell = {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
                "source": "x" * (50 * 1024)}
        for invalid in ({"metadata": {"language_info": {"name": "R"}}}, {"cells": [None]},
                        {"cells": [dict(cell, source=cell["source"] + "x")]},
                        {"cells": [cell] * 11}, {"cells": [dict(cell, source="")] * 251},
                        {"cells": [{"cell_type": "markdown", "source": "", "metadata": {},
                                    "attachments": {"a": {"text/plain": "data"}}}]}):
            self.assertEqual(save(json.dumps({**doc, **invalid}).encode()).status_code, 400)
        full = data.ljust(5 * 1024 * 1024)
        self.assertEqual(save(full + b" ").status_code, 413)
        first = save(full, name="automation_demo.ipynb")
        self.assertEqual(first.status_code, 201)
        path = f"/api/notebooks/{first.json['id']}"
        with patch('cliosight_app.notebooks.notebook_storage.MAX_STORAGE', first.json["size_bytes"]):
            self.assertEqual(save(data).status_code, 409)
            self.assertEqual(save(data, path, "PUT").status_code, 200)
        for _ in range(9):
            self.assertEqual(save(data).status_code, 201)
        self.assertEqual(save(data).status_code, 409)
        self.assertEqual(self.post(self.client, "/notebooks/create", {"name": "Extra"}).status_code, 409)
        full_page = self.client.get("/")
        self.assertIn(b"(10/10)", full_page.data)
        self.assertRegex(full_page.data, rb'aria-controls="new-notebook"[^>]*disabled')
        exact = json.dumps(dict(doc, cells=[cell] * 10)).encode()
        self.assertEqual(save(exact, path, "PUT").status_code, 200)
        self.assertEqual(save(b"{}", path, "PUT").status_code, 400)
        self.assertEqual(len(self.client.get(path).json["cells"]), 10)
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 204)
        self.assertEqual(save(data).status_code, 201)

    def test_configured_notebook_limits_apply_per_account(self):
        limits = {"count": 4, "file_bytes": 1024, "storage_bytes": 1024 * 1024}
        data = json.dumps({
            "nbformat": 4, "nbformat_minor": 4,
            "metadata": {"language_info": {"name": "python"}}, "cells": [],
        }).encode()
        with patch.dict(app.config, {"NOTEBOOK_LIMITS": limits}):
            self.account(self.client, "alice")
            headers = {"X-CSRF-Token": self.token(self.client)}
            def save(client, headers, content):
                return client.post("/api/notebooks", headers=headers,
                                   data={"file": (io.BytesIO(content), "demo.ipynb")})
            self.assertEqual(save(self.client, headers, data.ljust(1025)).status_code, 413)
            for _ in range(4):
                self.assertEqual(save(self.client, headers, data).status_code, 201)
            self.assertEqual(save(self.client, headers, data).status_code, 409)
            self.assertIn(b"(4/4)", self.client.get("/").data)
            other = app.test_client()
            self.account(other, "bob")
            other_headers = {"X-CSRF-Token": self.token(other)}
            self.assertEqual(save(other, other_headers, data).status_code, 201)

    def test_owner_sql_draft_save_and_discard(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        path = f"/datasets/{dataset_id}"
        response = self.post(self.client, path, {"sql": "UPDATE data SET amount = '30' WHERE name = 'Alice'"})
        self.assertIn(b"working copy", response.data)
        self.assertEqual(self.client.get(f"{path}/download").data, b"name,amount\nAlice,10\nBob,20\n")
        self.assertEqual(self.client.get(f"/api/datasets/{dataset_id}").get_json()["rows"][0], ["Alice", "10"])
        self.post(self.client, f"{path}/save")
        self.assertIn(b"Alice,30", self.client.get(f"{path}/download").data)
        self.post(self.client, path, {"sql": "DELETE FROM data WHERE name = 'Bob'"})
        self.post(self.client, f"{path}/discard")
        self.assertIn(b"Bob,20", self.client.get(f"{path}/download").data)

    def test_prepare_dataset_ui_preserves_source_and_reports_quality(self):
        self.account(self.client, "alice")
        original = b"name,amount\n Alice ,10\nAlice,10\nBob,  \n"
        self.post(self.client, "/datasets", {
            "file": (io.BytesIO(original), "dirty.csv"),
        })
        dataset_id = self.client.get("/api/datasets").get_json()["datasets"][0]["id"]
        response = self.post(self.client, f"/datasets/{dataset_id}/prepare", {
            "name": "Cleaned", "trim": "on", "deduplicate": "on",
            "fill_enabled": "on", "fill_missing": "0", "duplicate_rows": "1", "seed": "1",
        })
        self.assertIn(b"3 input rows, 3 output rows", response.data)
        new_id = self.client.get("/api/datasets").get_json()["datasets"][0]["id"]
        self.assertNotEqual(dataset_id, new_id)
        self.assertEqual(self.client.get(f"/datasets/{dataset_id}/download").data, original)
        data = self.client.get(f"/api/datasets/{new_id}").get_json()
        self.assertEqual(data["rows"], [["Alice", "10"], ["Bob", "0"], ["Alice", "10"]])
        self.assertIn(b"1 exact duplicate rows", response.data)
        self.assertIn(b"amount: 0", response.data)

    def test_prepare_dataset_api_validation_ownership_and_drafts(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        path = f"/api/datasets/{dataset_id}/prepare"
        headers = {"X-CSRF-Token": self.token(self.client)}
        response = self.client.post(path, headers=headers, json={
            "name": "Sample", "options": {"duplicate_rows": 2, "seed": 3},
        })
        self.assertEqual(response.status_code, 201)
        result = response.get_json()
        self.assertEqual(result["summary"]["before"]["rows"], 2)
        self.assertEqual(result["summary"]["after"]["rows"], 4)
        self.assertEqual(result["summary"]["after"]["duplicate_rows"], 2)
        for options in ({"duplicate_rows": -1}, {"duplicate_rows": True},
                        {"trim": "yes"}, {"fill_missing": ""}, {"unknown": True},
                        {"duplicate_rows": 100000}):
            self.assertEqual(self.client.post(path, headers=headers, json={
                "name": "Invalid", "options": options,
            }).status_code, 400)
        self.assertEqual(self.client.post(path, json={"name": "No token"}).status_code, 400)
        other = app.test_client()
        self.account(other, "bob")
        self.assertEqual(other.post(path, headers={"X-CSRF-Token": self.token(other)},
                                    json={"name": "Not mine"}).status_code, 404)
        self.post(self.client, f"/datasets/{dataset_id}", {"sql": "UPDATE data SET amount = '30'"})
        response = self.client.post(path, headers=headers, json={"name": "Draft"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Save or discard", response.get_json()["error"])

    def test_api_reports_record_sql_and_legacy_reports_are_explained(self):
        self.account(self.client, "alice")
        headers = {"X-CSRF-Token": self.token(self.client)}
        created = self.client.post("/api/reports", headers=headers, json={
            "name": "From pandas", "columns": ["n"], "rows": [["1"], ["2"]],
        }).get_json()
        page = self.client.get(f"/reports/{created['id']}").data
        self.assertIn(b">SELECT * FROM data</textarea>", page)
        self.assertNotIn(b"No SQL was recorded", page)
        self.assertIn(b"<code>SELECT * FROM data</code>", self.client.get("/").data)

        with app.app_context():
            db().execute("UPDATE reports SET saved_sql = NULL WHERE id = ?", (created["id"],))
            db().execute("INSERT INTO reports (owner_id, name, content) VALUES (1, 'Orphan', 'n\\n9\\n')")
            db().commit()
            orphan = db().execute("SELECT id FROM reports WHERE name = 'Orphan'").fetchone()[0]
        init_db()
        with app.app_context():
            saved = dict(db().execute("SELECT id, saved_sql FROM reports").fetchall())
        self.assertEqual(saved[created["id"]], "SELECT * FROM data")
        self.assertIsNone(saved[orphan])
        self.assertIn(b"No SQL was recorded", self.client.get(f"/reports/{orphan}").data)

    def test_report_query_reruns_against_source_numerically(self):
        self.account(self.client, "alice")
        self.post(self.client, "/datasets", {
            "file": (io.BytesIO(b"unit_price,product\n8,Notebook\n320,Tablet\n750,Laptop\n"), "prices.csv"),
        })
        dataset_id = self.client.get("/api/datasets").get_json()["datasets"][0]["id"]
        self.post(self.client, f"/datasets/{dataset_id}/reports", {
            "report_name": "Prices", "sql": "SELECT * FROM data",
        })
        with app.app_context():
            report_id = db().execute("SELECT id FROM reports WHERE name = 'Prices'").fetchone()[0]
        response = self.post(self.client, f"/reports/{report_id}", {
            "sql": "SELECT * FROM data where unit_price > 300",
        })
        self.assertIn(b"Report updated from its source dataset", response.data)
        self.assertIn(b"Laptop", response.data)
        self.assertNotIn(b"Notebook", self.client.get(f"/reports/{report_id}/download").data)
        self.assertIn(b"750", self.client.get(f"/reports/{report_id}/download").data)

    def test_prepare_empty_dataset_cannot_resample(self):
        with self.assertRaisesRegex(ValueError, "empty dataset"):
            prepare_rows(["name"], [], {"duplicate_rows": 1})
        rows, summary = prepare_rows(["name"], [], {})
        self.assertEqual(rows, [])
        self.assertEqual(summary["after"]["rows"], 0)

    def test_ml_prepare_api_and_ui_create_separate_datasets(self):
        self.account(self.client, "alice")
        original = b"value,label\n" + b"".join(f"{i},{'A' if i < 7 else 'B'}\n".encode() for i in range(10))
        self.post(self.client, "/datasets", {"file": (io.BytesIO(original), "ml.csv")})
        dataset_id = self.client.get("/api/datasets").get_json()["datasets"][0]["id"]
        path = f"/api/datasets/{dataset_id}/ml-prepare"
        headers = {"X-CSRF-Token": self.token(self.client)}
        response = self.client.post(path, headers=headers, json={
            "name": "ML", "options": {"numeric_columns": ["value"], "scaling": "minmax"},
        })
        self.assertEqual(response.status_code, 201)
        data = response.get_json()
        self.assertEqual(data["summary"]["rows"], {"train": 7, "validation": 1, "test": 2})
        for part in ("train", "validation", "test"):
            new_id = data["datasets"][part]["id"]
            self.assertEqual(len(self.client.get(f"/api/datasets/{new_id}").get_json()["rows"]),
                             data["summary"]["rows"][part])
        self.assertEqual(self.client.get(f"/datasets/{dataset_id}/download").data, original)
        before = len(self.client.get("/api/datasets").get_json()["datasets"])
        invalid = self.client.post(path, headers=headers, json={"name": "Bad", "options": {"balance": True}})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(len(self.client.get("/api/datasets").get_json()["datasets"]), before)
        other = app.test_client()
        self.account(other, "bob")
        self.assertEqual(other.post(path, headers={"X-CSRF-Token": self.token(other)},
                                    json={"name": "Other"}).status_code, 404)
        self.assertEqual(self.client.post(path, json={"name": "No token"}).status_code, 400)
        self.post(self.client, f"/datasets/{dataset_id}", {"sql": "UPDATE data SET value = '30'"})
        draft = self.client.post(path, headers=headers, json={"name": "Draft"})
        self.assertEqual(draft.status_code, 400)
        self.assertIn("Save or discard", draft.get_json()["error"])
        self.post(self.client, f"/datasets/{dataset_id}/discard")
        response = self.post(self.client, f"/datasets/{dataset_id}/ml-prepare", {
            "name": "UI", "train_percent": "70", "validation_percent": "15", "ml_seed": "0",
        })
        self.assertIn(b"Prepared ML datasets", response.data)
        self.assertIn(b"Training dataset", response.data)

    def test_public_sharing_sql_is_optional_read_only_and_revocable(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        path = f"/datasets/{dataset_id}"
        owner_page = self.post(self.client, f"{path}/share")
        self.assertIn(b"Copy link", owner_page.data)
        self.assertLess(owner_page.data.index(b'id="sql"'), owner_page.data.index(b"Data preview"))
        with app.app_context():
            token = db().execute("SELECT share_token FROM datasets WHERE id = ?", (dataset_id,)).fetchone()[0]
        public = app.test_client()
        public_path = f"/public/{token}"
        self.assertEqual(public.get(public_path).status_code, 200)
        self.assertEqual(public.get(f"{public_path}/download").status_code, 200)
        self.assertEqual(self.post(public, public_path, {"sql": "SELECT * FROM data"}).status_code, 403)
        self.post(self.client, f"{path}/share", {"allow_sql": "on"})
        public_page = public.get(public_path)
        self.assertLess(public_page.data.index(b'id="sql"'), public_page.data.index(b"<table>"))
        response = self.post(public, public_path, {"sql": "SELECT name FROM data WHERE name = 'Alice'"})
        self.assertIn(b'<td><div class="table-cell">Alice</div>', response.data)
        response = self.post(public, public_path, {"sql": "DELETE FROM data"})
        self.assertIn(b"SQL error", response.data)
        response = self.post(public, public_path, {"sql": "ATTACH DATABASE '/tmp/private' AS other"})
        self.assertIn(b"SQL error", response.data)
        response = self.post(public, public_path, {"sql": "SELECT * FROM sqlite_master"})
        self.assertIn(b"SQL error", response.data)
        self.assertIn(b"Bob,20", public.get(f"{public_path}/download").data)
        self.post(self.client, f"{path}/unshare")
        self.assertEqual(public.get(public_path).status_code, 404)

    def test_ownership_csrf_and_report_link_validation(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        self.assertEqual(self.client.post(f"/datasets/{dataset_id}/delete").status_code, 400)
        other = app.test_client()
        self.account(other, "bob")
        self.assertEqual(other.get(f"/datasets/{dataset_id}").status_code, 404)
        self.assertEqual(other.get(f"/api/datasets/{dataset_id}").status_code, 404)
        self.assertEqual(self.post(other, f"/datasets/{dataset_id}/delete").status_code, 404)
        response = self.post(other, "/reports", {"name": "Bad", "url": "javascript:alert(1)"})
        self.assertIn(b"valid HTTP(S) URL", response.data)
        response = self.post(other, "/reports", {"name": "Report", "url": "https://example.com/report"})
        self.assertIn(b"https://example.com/report", response.data)

    def test_csv_errors_and_sql_result_limit(self):
        self.account(self.client, "alice")
        response = self.post(self.client, "/datasets", {
            "file": (io.BytesIO(b"name,name\none,two\n"), "bad.csv"),
        })
        self.assertIn(b"headers must be unique", response.data)
        headers, rows, truncated, _ = query_csv("value\n" + "".join(f"{i}\n" for i in range(501)),
                                               "SELECT * FROM data")
        self.assertEqual(headers, ["value"])
        self.assertEqual(len(rows), 500)
        self.assertTrue(truncated)
        with self.assertRaises(ValueError):
            query_csv("value\none\n", "SELECT load_extension('example')")

    def test_import_public_report_creates_independent_complete_copy(self):
        self.account(self.client, "alice")
        rows = [[str(value)] for value in range(700)]
        created = self.client.post("/api/reports", headers={"X-CSRF-Token": self.token(self.client)}, json={
            "name": "Original report", "columns": ["value"], "rows": rows,
        }).get_json()
        original_path = f"/reports/{created['id']}"
        self.post(self.client, f"{original_path}/share")
        self.client.put(f"/api/datasets/{created['dataset_id']}",
                        headers={"X-CSRF-Token": self.token(self.client)},
                        json={"columns": ["value"], "rows": [["Changed source"]]})
        with app.app_context():
            token = db().execute("SELECT share_token FROM reports WHERE id = ?",
                                 (created["id"],)).fetchone()[0]

        other = app.test_client()
        self.account(other, "bob")
        self.assertIn(b"Add a report", other.get("/").data)
        response = self.post(other, "/reports/import", {
            "name": "My saved copy", "url": f"http://localhost/public/reports/{token}",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Report copy saved", response.data)
        copied = other.get("/api/reports").get_json()["reports"]
        self.assertEqual(len(copied), 1)
        copied = copied[0]
        self.assertEqual(copied["name"], "My saved copy")
        self.assertNotEqual(copied["id"], created["id"])
        self.assertNotEqual(copied["source_dataset_id"], created["dataset_id"])
        self.assertEqual(copied["saved_sql"], "SELECT * FROM data")
        with app.app_context():
            item = db().execute("SELECT * FROM reports WHERE id = ?", (copied["id"],)).fetchone()
            self.assertIsNone(item["share_token"])
            self.assertFalse(item["allow_public_sql"])
        self.assertEqual(other.get(f"/api/reports/{copied['id']}").get_json()["rows"], rows)
        self.assertEqual(other.get(f"/api/datasets/{copied['source_dataset_id']}").get_json()["rows"], rows)

        self.post(self.client, f"{original_path}/unshare")
        self.post(self.client, f"{original_path}/delete")
        self.post(self.client, f"/datasets/{created['dataset_id']}/delete")
        self.assertEqual(other.get(f"/api/reports/{copied['id']}").get_json()["rows"], rows)
        self.assertIn(b"699", other.get(f"/reports/{copied['id']}/download").data)
        response = self.post(other, f"/reports/{copied['id']}", {
            "sql": "SELECT value FROM data WHERE value = '699'",
        })
        self.assertIn(b"Report updated from its source dataset", response.data)
        self.assertEqual(other.get(f"/api/reports/{copied['id']}").get_json()["rows"], [["699"]])

    def test_import_public_report_rejects_invalid_private_and_revoked_urls(self):
        self.account(self.client, "alice")
        created = self.client.post("/api/reports", headers={"X-CSRF-Token": self.token(self.client)}, json={
            "name": "Original", "columns": ["value"], "rows": [["one"]],
        }).get_json()
        self.post(self.client, f"/reports/{created['id']}/share")
        with app.app_context():
            token = db().execute("SELECT share_token FROM reports WHERE id = ?",
                                 (created["id"],)).fetchone()[0]
        valid_url = f"http://localhost/public/reports/{token}"
        urls = [
            "javascript:alert(1)", "/public/reports/" + token,
            "https://example.com/public/reports/" + token,
            "http://localhost:bad/public/reports/" + token,
            "http://user:password@localhost/public/reports/" + token,
            f"http://localhost/reports/{created['id']}",
            valid_url + "?download=1", valid_url + "#data", valid_url + ";extra",
            "http://localhost/public/reports/missing",
        ]
        other = app.test_client()
        self.account(other, "bob")
        for url in urls:
            with self.subTest(url=url):
                response = self.post(other, "/reports/import", {"name": "Invalid copy", "url": url})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(other.get("/api/reports").get_json()["reports"], [])
        for name in (" ", "x" * 201):
            self.post(other, "/reports/import", {"name": name, "url": valid_url})
            self.assertEqual(other.get("/api/reports").get_json()["reports"], [])
        self.assertEqual(other.post("/reports/import", data={"name": "Copy", "url": valid_url}).status_code, 400)
        self.post(self.client, f"/reports/{created['id']}/unshare")
        response = self.post(other, "/reports/import", {"name": "Revoked copy", "url": valid_url})
        self.assertIn(b"unavailable", response.data)
        self.assertEqual(other.get("/api/datasets").get_json()["datasets"], [])
        self.assertEqual(other.get("/api/reports").get_json()["reports"], [])
        anonymous = app.test_client()
        response = anonymous.post("/reports/import", headers={"X-CSRF-Token": self.token(anonymous)},
                                  data={"name": "Copy", "url": valid_url})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")

    def test_import_public_report_enforces_copy_row_limit(self):
        self.account(self.client, "alice")
        with app.app_context():
            owner_id = db().execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0]
            db().execute(
                "INSERT INTO reports (owner_id, name, content, share_token) VALUES (?, ?, ?, ?)",
                (owner_id, "Oversized legacy report", "value\n" + "one\n" * 100001, "oversized"),
            )
            db().commit()
        response = self.post(self.client, "/reports/import", {
            "name": "Copy", "url": "http://localhost/public/reports/oversized",
        })
        self.assertIn(b"100,000", response.data)
        self.assertEqual(len(self.client.get("/api/reports").get_json()["reports"]), 1)
        self.assertEqual(self.client.get("/api/datasets").get_json()["datasets"], [])

    def test_create_snapshot_report_from_imported_database_and_share(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        with app.app_context():
            rows = db().execute(f'SELECT name, amount FROM "dataset_{dataset_id}"').fetchall()
            self.assertEqual([tuple(row) for row in rows], [("Alice", "10"), ("Bob", "20")])

        dataset_path = f"/datasets/{dataset_id}"
        response = self.post(self.client, f"{dataset_path}/reports", {
            "report_name": "Alice report", "sql": "SELECT name, amount FROM data WHERE name = 'Alice'",
        })
        self.assertIn(b"Report snapshot created", response.data)
        with app.app_context():
            report_id, saved_sql = db().execute(
                "SELECT id, saved_sql FROM reports WHERE name = ?", ("Alice report",)
            ).fetchone()
        self.assertEqual(saved_sql, "SELECT name, amount FROM data WHERE name = 'Alice'")
        report_path = f"/reports/{report_id}"
        self.assertIn(b"Alice report", self.client.get("/").data)
        self.assertIn(b"Source database: SQLite", self.client.get(report_path).data)
        self.assertIn(b"Alice,10", self.client.get(f"{report_path}/download").data)

        self.post(self.client, dataset_path, {"sql": "UPDATE data SET amount = '99'"})
        self.post(self.client, f"{dataset_path}/save")
        self.assertIn(b"Alice,10", self.client.get(f"{report_path}/download").data)
        owner_page = self.post(self.client, f"{report_path}/share", {"allow_sql": "on"})
        self.assertIn(b"Copy link", owner_page.data)
        self.assertLess(owner_page.data.index(b'id="sql"'), owner_page.data.index(b"Report data"))
        with app.app_context():
            token = db().execute("SELECT share_token FROM reports WHERE id = ?", (report_id,)).fetchone()[0]
        visitor = app.test_client()
        public_path = f"/public/reports/{token}"
        public_page = visitor.get(public_path)
        self.assertIn(b"Alice", public_page.data)
        self.assertLess(public_page.data.index(b'id="sql"'), public_page.data.index(b"<table>"))
        self.assertNotIn(b"Bob", visitor.get(f"{public_path}/download").data)
        self.assertIn(b"SQL error", self.post(visitor, public_path, {"sql": "DELETE FROM data"}).data)
        self.assertIn(b"Alice", self.post(visitor, public_path, {"sql": "SELECT * FROM data"}).data)
        with app.app_context():
            self.assertEqual(db().execute("SELECT saved_sql FROM reports WHERE id = ?", (report_id,)).fetchone()[0],
                             "SELECT name, amount FROM data WHERE name = 'Alice'")
        changed = self.post(self.client, report_path, {"sql": "SELECT amount FROM data"})
        self.assertIn(b"Report updated from its source dataset", changed.data)
        self.assertIn(b"99", self.client.get(f"{report_path}/download").data)
        self.assertIn(b"SELECT amount FROM data", changed.data)
        self.assertIn(b"SELECT amount FROM data", self.client.get("/").data)
        with app.app_context():
            self.assertEqual(db().execute("SELECT saved_sql FROM reports WHERE id = ?", (report_id,)).fetchone()[0],
                             "SELECT amount FROM data")
        self.assertIn(b"SELECT amount FROM data", self.client.get(report_path).data)
        failed_refresh = self.post(self.client, report_path, {"sql": "SELECT missing FROM data"})
        self.assertIn(b"SQL error", failed_refresh.data)
        self.assertIn(b"SELECT amount FROM data", self.client.get("/").data)
        self.assertIn(b"99", self.client.get(f"{report_path}/download").data)
        other = self.post(self.client, f"{dataset_path}/reports", {
            "report_name": "Bob report", "sql": "SELECT name FROM data WHERE name = 'Bob'",
        })
        self.assertIn(b"Report snapshot created", other.data)
        self.assertIn(b"SELECT name FROM data WHERE name = &#39;Bob&#39;", self.client.get("/").data)
        self.assertIn(b"SELECT amount FROM data", self.client.get("/").data)

        other = app.test_client()
        self.account(other, "bob")
        self.assertEqual(other.get(report_path).status_code, 404)
        self.assertEqual(self.post(other, f"{report_path}/delete").status_code, 404)
        self.post(self.client, f"{dataset_path}/delete")
        self.assertIn(b"Source database: SQLite", self.client.get(report_path).data)
        self.assertIn(b"99", self.client.get(f"{report_path}/download").data)
        self.assertNotIn(b"Alice,10", self.client.get(f"{report_path}/download").data)
        self.post(self.client, f"{report_path}/unshare")
        self.assertEqual(visitor.get(public_path).status_code, 404)
        self.post(self.client, f"{report_path}/delete")
        self.assertEqual(self.client.get(report_path).status_code, 404)

    def test_workspace_header_links_to_sections_from_other_pages(self):
        self.account(self.client, "alice")
        home = self.client.get("/").get_data(as_text=True)
        automation = self.client.get("/automation").get_data(as_text=True)
        for section in ("reports", "data-integrity", "database-export", "notebooks"):
            self.assertIn(f'id="{section}"', home)
            for page in (home, automation):
                self.assertIn(f'href="/#{section}"', page)
        self.assertIn('href="/automation"', home)
        self.assertNotIn("Manage automation", home)
        for page in (home, automation):
            self.assertLess(page.index('<div class="header-actions">'),
                            page.index('<nav class="header-nav"'))
            self.assertIn('<span title="alice">alice</span>', page)
            navigation = page.split('<nav class="header-nav"', 1)[1].split("</nav>", 1)[0]
            self.assertIn('href="/project-overview"', navigation)
            self.assertIn('class="button header-sdk-button"', navigation)
            self.assertIn('href="/python-sdk"', navigation)
            for link in navigation.split("<a ")[1:]:
                self.assertIn('<svg viewBox="0 0 24 24" aria-hidden="true">', link)

    def test_genai_workspace_access_requires_configured_owner(self):
        from unittest.mock import patch

        self.assertEqual(self.client.get("/api/genai-access").status_code, 401)
        self.account(self.client, "alice")
        with self.client.session_transaction() as state:
            owner_id = state["user_id"]
        other = app.test_client()
        self.account(other, "bob")
        with patch.dict(app.config, {"GENAI_UI_OWNER_ID": None}):
            self.assertEqual(self.client.get("/api/genai-access").status_code, 503)
        with patch.dict(app.config, {"GENAI_UI_OWNER_ID": owner_id}):
            self.assertEqual(self.client.get("/api/genai-access").get_json(), {"allowed": True})
            self.assertEqual(other.get("/api/genai-access").status_code, 403)
            self.assertIn(b'class="button secondary header-genai-link" href="http://127.0.0.1:8765/"',
                          self.client.get("/").data)
            self.assertNotIn(b'href="http://127.0.0.1:8765/"', other.get("/").data)
            self.post(self.client, "/logout")
            self.assertEqual(self.client.get("/api/genai-access").status_code, 401)

    def test_localhost_browser_sign_in_uses_genai_loopback_session(self):
        headers = {"Accept": "text/html"}
        with patch.dict(app_module.SECURITY, {"HOSTED": False}), \
                patch.dict(app.config, {"SESSION_COOKIE_SECURE": False, "GENAI_UI_OWNER_ID": 1}):
            response = self.client.get("/login?next=%2Freports%3Fid%3D1%26x%3D2", base_url="http://localhost:5000",
                                       headers=headers)
            self.assertEqual(response.status_code, 302)
            location = urlsplit(response.headers["Location"])
            self.assertEqual((location.scheme, location.netloc, location.path),
                             ("http", "127.0.0.1:5000", "/login"))
            self.assertEqual(parse_qs(location.query), {"next": ["/reports?id=1&x=2"]})
            self.assertNotIn("Set-Cookie", response.headers)
            home = self.client.get("/", base_url="http://localhost:5000", headers=headers)
            self.assertEqual(home.headers["Location"], "http://127.0.0.1:5000/")

            base = "http://127.0.0.1:5000"
            csrf = self.client.get("/api/session", base_url=base).get_json()["csrf_token"]
            registration = self.client.post("/register", base_url=base, data={
                "username": "alice", "password": "password123", "csrf_token": csrf,
            })
            self.assertEqual(registration.status_code, 302)
            csrf = self.client.get("/api/session", base_url=base).get_json()["csrf_token"]
            login = self.client.post("/login", base_url=base, data={
                "username": "alice", "password": "password123", "csrf_token": csrf,
            })
            self.assertEqual(login.status_code, 302)
            self.assertEqual(self.client.get("/api/genai-access", base_url=base).get_json(), {"allowed": True})
            self.assertIn(b'href="http://127.0.0.1:8765/"', self.client.get("/", base_url=base).data)

    def test_localhost_canonical_redirect_does_not_change_api_or_hosted_requests(self):
        with patch.dict(app_module.SECURITY, {"HOSTED": False}), \
                patch.dict(app.config, {"SESSION_COOKIE_SECURE": False}):
            self.assertEqual(self.client.get("/api/session", base_url="http://localhost:5000",
                                             headers={"Accept": "text/html"}).status_code, 200)
            self.assertEqual(self.client.get("/login", base_url="http://localhost:5000",
                                             headers={"Accept": "*/*"}).status_code, 200)
            self.assertEqual(self.client.get("/login", base_url="http://127.0.0.1:5000",
                                             headers={"Accept": "text/html"}).status_code, 200)
            self.assertEqual(self.client.get("/login", base_url="http://localhost:5001",
                                             headers={"Accept": "text/html"}).status_code, 200)
            self.assertEqual(self.client.post("/login", base_url="http://localhost:5000").status_code, 400)
            self.assertEqual(self.client.get("/login", base_url="https://localhost:5000",
                                             headers={"Accept": "text/html"}).status_code, 200)
            self.assertEqual(self.client.get("/login", base_url="http://localhost:5000",
                                             headers={"Accept": "text/html"},
                                             environ_overrides={"REMOTE_ADDR": "203.0.113.1"}).status_code, 200)
        with patch.dict(app_module.SECURITY, {"HOSTED": True}):
            self.assertEqual(self.client.get("/login", base_url="http://localhost:5000",
                                             headers={"Accept": "text/html"}).status_code, 200)
        with patch.dict(app.config, {"SESSION_COOKIE_SECURE": True}):
            self.assertEqual(self.client.get("/login", base_url="http://localhost:5000",
                                             headers={"Accept": "text/html"}).status_code, 200)

    def test_theme_toggle_is_available_on_signed_in_and_sign_in_pages(self):
        sign_in = self.client.get("/login").get_data(as_text=True)
        self.account(self.client, "alice")
        for page in (sign_in, self.client.get("/").get_data(as_text=True)):
            self.assertIn('src="/static/theme.js"', page)
            self.assertIn('id="theme-toggle"', page)
            self.assertIn('aria-pressed="false"', page)

    def test_unified_report_list_has_default_sql_database_and_actions(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("<th>Name</th><th>Saved SQL</th><th>Status</th><th>Database</th><th>Actions</th>", page)
        self.assertIn("SELECT * FROM data", page)
        self.assertIn(f'href="/datasets/{dataset_id}" target="_blank"', page)
        self.assertIn(f'href="/datasets/{dataset_id}#sharing"', page)
        self.assertIn(f'href="/datasets/{dataset_id}/download"', page)
        self.assertIn(f'action="/datasets/{dataset_id}/delete"', page)
        self.assertNotIn("<h2>CSV datasets</h2>", page)

    def test_existing_report_database_backfill_stays_owner_scoped(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        other = app.test_client()
        self.account(other, "bob")
        other_dataset_id = self.upload(other)
        with app.app_context():
            conn = db()
            alice = conn.execute("SELECT id FROM users WHERE username='alice'").fetchone()[0]
            mysql_id = conn.execute(
                "INSERT INTO datasets (owner_id, name, content, storage_backend, storage_key) "
                "VALUES (?, ?, ?, 'mysql', ?)",
                (alice, "mysql.csv", "value\n3\n", "a" * 32),
            ).lastrowid
            conn.executemany(
                "INSERT INTO reports (owner_id, source_dataset_id, name, content) VALUES (?, ?, ?, ?)",
                [(alice, dataset_id, "Own", "value\n1\n"),
                 (alice, other_dataset_id, "Cross-owner", "value\n2\n"),
                 (alice, mysql_id, "MySQL report", "value\n3\n")],
            )
            conn.commit()
        init_db()
        with app.app_context():
            rows = db().execute(
                "SELECT name, source_backend FROM reports WHERE owner_id=?", (alice,)
            ).fetchall()
        self.assertEqual({row["name"]: row["source_backend"] for row in rows},
                         {"Own": "sqlite", "Cross-owner": None, "MySQL report": "mysql"})
        with app.app_context():
            report_id = db().execute("SELECT id FROM reports WHERE name='MySQL report'").fetchone()[0]
        self.assertIn(b"Source database: MySQL", self.client.get(f"/reports/{report_id}").data)

    def test_report_errors_and_complete_results(self):
        self.account(self.client, "alice")
        values = "value\n" + "".join(f"{i}\n" for i in range(700))
        self.post(self.client, "/datasets", {"file": (io.BytesIO(values.encode()), "many.csv")})
        dataset_id = self.client.get("/api/datasets").get_json()["datasets"][0]["id"]
        path = f"/datasets/{dataset_id}"
        create = f"{path}/reports"
        response = self.post(self.client, create, {"report_name": "Bad", "sql": "DELETE FROM data"})
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"SQL error", response.data)
        response = self.post(self.client, create, {"report_name": "Bad", "sql": "SELECT value, value FROM data"})
        self.assertIn(b"unique", response.data)
        self.post(self.client, path, {"sql": "UPDATE data SET value = 'changed' WHERE value = '0'"})
        response = self.post(self.client, create, {"report_name": "Bad", "sql": "SELECT * FROM data"})
        self.assertIn(b"Save or discard", response.data)
        self.post(self.client, f"{path}/discard")
        response = self.post(self.client, create, {"report_name": "All rows", "sql": "SELECT * FROM data"})
        self.assertIn(b"Report snapshot created", response.data)
        with app.app_context():
            content = db().execute("SELECT content FROM reports WHERE name = 'All rows'").fetchone()[0]
            self.assertEqual(len(content.splitlines()), 701)

    def test_existing_datasets_are_migrated_without_losing_links(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        self.post(self.client, "/reports", {"name": "Old link", "url": "https://example.com/report"})
        with app.app_context():
            db().execute(f'DROP TABLE "dataset_{dataset_id}"')
            db().commit()
        init_db()
        with app.app_context():
            self.assertEqual(db().execute(f'SELECT COUNT(*) FROM "dataset_{dataset_id}"').fetchone()[0], 2)
        self.assertIn(b"Old link", self.client.get("/").data)

    def test_api_validation_and_owner_isolation(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        csrf = self.token(self.client)
        headers = {"X-CSRF-Token": csrf}
        response = self.client.post("/api/reports", headers=headers, json={
            "name": "Bad", "database_id": "postgres", "columns": ["x"], "rows": [["a"]],
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("sqlite", response.get_json()["error"])
        response = self.client.post("/api/reports", headers=headers, json={
            "name": "Bad", "columns": ["x"], "rows": [["a", "b"]],
        })
        self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/reports", headers=headers, data="{", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.get_json())
        self.assertEqual(self.client.put(f"/api/datasets/{dataset_id}", json={
            "columns": ["name", "amount"], "rows": [["A", "1"]],
        }).status_code, 400)
        other = app.test_client()
        self.account(other, "bob")
        response = other.put(f"/api/datasets/{dataset_id}", headers={"X-CSRF-Token": self.token(other)}, json={
            "columns": ["name", "amount"], "rows": [["A", "1"]],
        })
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(f"/api/datasets/{dataset_id}").get_json()["rows"][0], ["Alice", "10"])

        with patch("app.store_dataset_table", side_effect=sqlite3.OperationalError("storage failure")):
            with self.assertRaises(sqlite3.OperationalError):
                self.client.post("/api/reports", headers=headers, json={
                    "name": "Failed", "columns": ["name"], "rows": [["Alice"]],
                })
        with app.app_context():
            self.assertEqual(db().execute("SELECT COUNT(*) FROM datasets").fetchone()[0], 1)
            self.assertEqual(db().execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)

        original_instance = app.config["MYSQL_INSTANCE"]
        app.config["MYSQL_INSTANCE"] = self.directory.name
        try:
            response = self.client.post("/api/reports", headers=headers, json={
                "name": "Unavailable", "database_id": "mysql", "columns": ["name"], "rows": [["Alice"]],
            })
            self.assertEqual(response.status_code, 503)
            self.assertIn("MySQL", response.get_json()["error"])
            with app.app_context():
                self.assertEqual(db().execute("SELECT COUNT(*) FROM datasets").fetchone()[0], 1)
                self.assertEqual(db().execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)
        finally:
            app.config["MYSQL_INSTANCE"] = original_instance

    def test_python_client_over_http(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        server = make_server("127.0.0.1", 0, app)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            client = CliosightClient(f"http://127.0.0.1:{server.server_port}")
            client.login("alice", "password123")
            self.assertEqual(client.session_info()["username"], "alice")
            self.assertEqual(client.datasets()[0]["id"], dataset_id)
            self.assertEqual(
                client.check_integrity(["dataset_tables"])["checks_performed"],
                ["dataset_tables"],
            )
            created_backup = client.create_account_backup()
            backup_id = created_backup["backup"]["id"]
            self.assertTrue(created_backup["verification"]["valid"])
            self.assertEqual(client.account_backups()[0]["id"], backup_id)
            self.assertEqual(client.read_account_backup(backup_id)["backup"]["id"], backup_id)
            self.assertTrue(client.verify_account_backup(backup_id)["verification"]["valid"])
            downloaded = client.download_account_backup(backup_id)
            self.assertEqual(
                account_backup.verify_account_backup(downloaded)["scope"],
                "registered_account_database_data",
            )
            demo = Path(__file__).parent.parent / "notebooks" / "automation_demo.ipynb"
            notebook_id = client.upload_notebook(demo)["id"]
            self.assertEqual(client.list_notebooks()[0]["id"], notebook_id)
            verification = client.verify_notebook(notebook_id)
            self.assertEqual(verification["id"], notebook_id)
            self.assertTrue(verification["valid"])
            self.assertFalse(verification["execution_performed"])
            client.replace_notebook(notebook_id, demo.with_name("finance_collections_demo.ipynb"))
            self.assertEqual(client.list_notebooks()[0]["name"], "finance_collections_demo.ipynb")
            self.assertEqual(client.read_notebook(notebook_id), json.loads(client.download_notebook(notebook_id)))
            client.delete_notebook(notebook_id)
            self.assertEqual(client.list_notebooks(), [])
            trigger_config = {
                "trigger_definition": {
                    "trigger_type": "update",
                    "trigger_entity": "contacts",
                    "trigger_condition_query": "SELECT ('{{old_row.stage}}' <> '{{new_row.stage}}') AS 'condition'",
                    "trigger_action_query": (
                        "INSERT INTO contacts_scd (email, stage, start_datetime) "
                        "VALUES ('{{new_row.email}}', '{{new_row.stage}}', '{{current_datetime}}')"
                    ),
                    "label": "Contact stage change",
                }
            }
            with patch("app.generate_config_draft", return_value={
                "kind": "trigger", "config": trigger_config,
                "model": "fixture:1b", "review_required": True,
            }):
                draft = client.generate_automation_draft(
                    "trigger", "Record contact stage changes."
                )
            self.assertTrue(draft["review_required"])
            self.assertEqual(client.automation_configs(), [])
            saved_config = client.create_automation_config(
                "trigger", "Contact stage change", trigger_config
            )
            self.assertEqual(saved_config["kind"], "trigger")
            self.assertEqual(client.automation_configs("trigger")[0]["id"], saved_config["id"])
            updated_config = client.update_automation_config(
                saved_config["id"], "trigger", "Contact stage updates", trigger_config
            )
            self.assertEqual(updated_config["name"], "Contact stage updates")
            self.assertEqual(client.read_automation_config(saved_config["id"])["config"], trigger_config)
            client.delete_automation_config(saved_config["id"])
            self.assertEqual(client.automation_configs(), [])
            self.assertEqual(client.read_dataset(dataset_id).to_dict("records"),
                             [{"name": "Alice", "amount": "10"}, {"name": "Bob", "amount": "20"}])
            created_dataset_id = client.create_dataset(
                "Finance stage output", pd.DataFrame(columns=["invoice_id", "amount"]),
            )
            self.assertEqual(client.read_dataset(created_dataset_id).columns.tolist(),
                             ["invoice_id", "amount"])
            self.assertTrue(client.read_dataset(created_dataset_id).empty)
            self.assertTrue(any(item["name"] == "Finance stage output.csv"
                                for item in client.datasets()))
            with self.assertRaises(ValueError):
                client.create_dataset("../unsafe", pd.DataFrame({"value": [1]}))
            prepared = client.prepare_dataset(dataset_id, "Prepared via client", {"duplicate_rows": 1})
            self.assertEqual(len(client.read_dataset(prepared["id"])), 3)
            self.assertEqual(prepared["summary"]["before"]["rows"], 2)
            client.write_dataset(prepared["id"], pd.DataFrame({
                "name": ["Additional"] * 7, "amount": list(range(7)),
            }), mode="append")
            ml = client.prepare_ml_datasets(prepared["id"], "ML via client")
            self.assertEqual(ml["summary"]["rows"], {"train": 7, "validation": 1, "test": 2})
            self.assertEqual(len(client.read_dataset(ml["datasets"]["train"]["id"])), 7)

            frame = pd.DataFrame({"name": ["Processed", "Missing"], "amount": [9007199254740993, None]})
            frame["amount"] = pd.Series([9007199254740993, None], dtype="Int64")
            created = client.create_report("Processed report", frame)
            self.assertEqual(client.read_report(created["url"]).to_dict("records"), [
                {"name": "Processed", "amount": "9007199254740993"}, {"name": "Missing", "amount": ""},
            ])
            self.assertIn(created["id"], [item["id"] for item in client.reports()])
            self.assertEqual(client.read_dataset(created["dataset_id"]).shape[0], 2)
            result = client.append_report(created["url"], pd.DataFrame({"name": ["New"], "amount": [42]}))
            self.assertEqual(result["rows_added"], 1)
            self.assertEqual(client.read_report(created["id"]).iloc[-1].to_dict(), {"name": "New", "amount": "42"})
            self.assertEqual(client.read_dataset(created["dataset_id"]).shape[0], 2)
            with self.assertRaises(requests.HTTPError):
                client.append_report(created["id"], pd.DataFrame({"different": ["bad"]}))
            self.assertEqual(client.read_report(created["id"]).shape[0], 3)
            with self.assertRaises(ValueError):
                client.read_report("https://example.com/reports/1")

            client.write_dataset(dataset_id, pd.DataFrame({"name": ["Carol"], "amount": [33]}), mode="append")
            self.assertEqual(client.read_dataset(dataset_id).iloc[-1].to_dict(), {"name": "Carol", "amount": "33"})
            self.post(self.client, f"/datasets/{dataset_id}", {"sql": "UPDATE data SET amount = '99'"})
            with self.assertRaises(requests.HTTPError) as conflict:
                client.write_dataset(dataset_id, pd.DataFrame({"name": ["X"], "amount": [1]}))
            self.assertEqual(conflict.exception.response.status_code, 409)
            self.post(self.client, f"/datasets/{dataset_id}/discard")
            client.write_dataset(dataset_id, pd.DataFrame({"name": ["X"], "amount": [1]}))
            self.assertEqual(client.read_dataset(dataset_id).to_dict("records"), [{"name": "X", "amount": "1"}])

            self.post(self.client, f"/reports/{created['id']}/share")
            with app.app_context():
                token = db().execute("SELECT share_token FROM reports WHERE id = ?", (created["id"],)).fetchone()[0]
            public_client = CliosightClient(f"http://127.0.0.1:{server.server_port}")
            self.assertEqual(public_client.read_report(
                f"http://127.0.0.1:{server.server_port}/public/reports/{token}").shape[0], 3)
            with self.assertRaises(ValueError):
                client.delete_report(f"http://127.0.0.1:{server.server_port}/public/reports/{token}")
            client.delete_report(created["url"])
            with self.assertRaises(requests.HTTPError):
                client.read_report(created["id"])
            with self.assertRaises(requests.HTTPError):
                public_client.read_report(f"http://127.0.0.1:{server.server_port}/public/reports/{token}")
            self.assertEqual(client.read_dataset(created["dataset_id"]).shape[0], 2)
            csv_path = Path(self.directory.name) / "client-upload.csv"
            csv_path.write_text("name,amount\nClient,12\n", encoding="utf-8")
            uploaded_id = client.upload_csv(csv_path)
            self.assertEqual(client.read_dataset(uploaded_id).to_dict("records"),
                             [{"name": "Client", "amount": "12"}])
            with self.assertRaises(ValueError):
                client.login("alice", "wrong password")

            cookie_path = str(Path(self.directory.name) / "cookies.txt")
            command = [sys.executable, "cli.py", "--url",
                       f"http://127.0.0.1:{server.server_port}", "--cookies", cookie_path]
            logged_in = subprocess.run(command + ["login", "alice"], input="password123\n",
                                       capture_output=True, text=True, timeout=30)
            self.assertEqual(logged_in.returncode, 0, logged_in.stderr)
            listed = subprocess.run(command + ["list"], capture_output=True, text=True, timeout=30)
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertIn("example.csv", listed.stdout)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_automation_configs_are_validated_and_account_scoped(self):
        self.account(self.client, "alice")
        headers = {"X-CSRF-Token": self.token(self.client)}
        trigger = {
            "trigger_definition": {
                "trigger_type": "update",
                "trigger_entity": "contacts",
                "trigger_condition_query": "SELECT ('{{old_row.stage}}' <> '{{new_row.stage}}') AS 'condition'",
                "trigger_action_query": "INSERT INTO contacts_scd (email) VALUES ('{{new_row.email}}')",
                "label": "Contact stage change",
            }
        }
        saved = self.client.post(
            "/api/automation/configs",
            headers=headers,
            json={"kind": "trigger", "name": "Stage change", "config": trigger},
        )
        self.assertEqual(saved.status_code, 201)
        config_id = saved.get_json()["id"]
        automation_page = self.client.get("/automation").data
        self.assertIn(b"Automation configs", automation_page)
        self.assertIn(b"How automation fits together", automation_page)
        self.assertIn(b"planned, not configurable yet", automation_page)
        self.assertIn(b'<option value="genai_pipeline">GenAI pipeline</option>', automation_page)
        self.assertIn(b'id="draft-source"', automation_page)
        self.assertIn(b"Human-required cases pause for your approval", automation_page)
        self.assertIn(b"Discard changes", automation_page)
        self.assertIn(b"What goes into a job definition?", automation_page)
        self.assertIn(b"prepare_ml_splits", automation_page)
        self.assertIn(b"that small example is complete", automation_page)
        self.assertIn(b"late_payment", automation_page)

        workflow = json.loads(
            (Path(__file__).parent.parent / "examples" / "simple_manual_workflow.json").read_text()
        )
        workflow_response = self.client.post(
            "/api/automation/configs",
            headers=headers,
            json={"kind": "workflow", "name": "Clean report", "config": workflow},
        )
        self.assertEqual(workflow_response.status_code, 201)
        invalid_workflow = json.loads(
            (Path(__file__).parent.parent / "examples" / "simple_manual_workflow.json").read_text()
        )
        invalid_workflow["workflow_definition"]["steps"][0]["job_code"] = "missing"
        rejected_workflow = self.client.post(
            "/api/automation/configs",
            headers=headers,
            json={"kind": "workflow", "name": "Invalid workflow", "config": invalid_workflow},
        )
        self.assertEqual(rejected_workflow.status_code, 400)

        duplicate = self.client.post(
            "/api/automation/configs",
            headers=headers,
            json={"kind": "trigger", "name": "Stage change", "config": trigger},
        )
        self.assertEqual(duplicate.status_code, 409)
        invalid = self.client.post(
            "/api/automation/configs",
            headers=headers,
            json={"kind": "trigger", "name": "Invalid", "config": {
                "trigger_definition": {"trigger_type": "manual"},
            }},
        )
        self.assertEqual(invalid.status_code, 400)
        unsafe_retry = self.client.post(
            "/api/automation/configs",
            headers=headers,
            json={"kind": "job", "name": "Unsafe retry", "config": {
                "job_definition": {
                    "operation": "save_report", "parameters": {"name": "Output"},
                    "max_attempts": 2,
                },
            }},
        )
        self.assertEqual(unsafe_retry.status_code, 400)

        other = app.test_client()
        self.account(other, "bob")
        self.assertEqual(other.get(f"/api/automation/configs/{config_id}").status_code, 404)
        self.assertEqual(other.get("/api/automation/configs").get_json()["configs"], [])
        other_headers = {"X-CSRF-Token": self.token(other)}
        self.assertEqual(other.delete(
            f"/api/automation/configs/{config_id}", headers=other_headers,
        ).status_code, 404)

        with patch("app.generate_config_draft", return_value={
            "kind": "trigger", "config": trigger, "model": "fixture:1b",
            "review_required": True,
        }):
            draft = self.client.post(
                "/api/automation/drafts",
                headers=headers,
                json={"kind": "trigger", "prompt": "Record contact stage changes."},
            )
        self.assertEqual(draft.status_code, 200)
        self.assertTrue(draft.get_json()["review_required"])
        self.assertEqual(len(self.client.get("/api/automation/configs").get_json()["configs"]), 2)


if __name__ == "__main__":
    unittest.main()
