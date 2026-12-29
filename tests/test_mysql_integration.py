import io
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight_app.data import mysql_storage
import pandas as pd
from werkzeug.serving import make_server

from app import app, db, init_db
from cliosight_client import CliosightClient


@unittest.skipUnless(os.environ.get("CLIOSIGHT_TEST_MYSQL_INSTANCE"),
                     "Set CLIOSIGHT_TEST_MYSQL_INSTANCE to test a private MySQL instance.")
class MySQLIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.original_config = {key: app.config[key] for key in ("DATABASE", "MYSQL_INSTANCE", "TESTING")}
        app.config.update(
            TESTING=True, DATABASE=str(Path(self.directory.name) / "test.sqlite3"),
            MYSQL_INSTANCE=os.environ["CLIOSIGHT_TEST_MYSQL_INSTANCE"],
        )
        init_db()
        self.client = app.test_client()

    def tearDown(self):
        with app.app_context():
            keys = db().execute("SELECT storage_key FROM datasets WHERE storage_backend = 'mysql'").fetchall()
            for item in keys:
                mysql_storage.remove(app.config["MYSQL_INSTANCE"], item["storage_key"])
        app.config.update(self.original_config)
        self.directory.cleanup()

    @staticmethod
    def token(client):
        return client.get("/api/session").get_json()["csrf_token"]

    def post(self, client, path, values=None):
        values = dict(values or {})
        values["csrf_token"] = self.token(client)
        return client.post(path, data=values, follow_redirects=True)

    def account(self, client, username):
        self.post(client, "/register", {"username": username, "password": "password123"})
        response = self.post(client, "/login", {"username": username, "password": "password123"})
        self.assertIn(b"<h1>Data Analysis</h1>", response.data)

    def upload(self, client):
        response = self.post(client, "/datasets", {
            "database_id": "mysql",
            "file": (io.BytesIO(b"name,amount\nAlice,10\nBob,20\n"), "sales.csv"),
        })
        self.assertIn(b"CSV uploaded", response.data)
        item = client.get("/api/datasets").get_json()["datasets"][0]
        self.assertEqual(item["database_id"], "mysql")
        return item["id"]

    def test_native_sql_drafts_reports_and_cross_dataset_isolation(self):
        self.account(self.client, "alice")
        self.assertIn(b'<option value="mysql">MySQL</option>', self.client.get("/").data)
        dataset_id = self.upload(self.client)
        path = f"/datasets/{dataset_id}"
        response = self.post(self.client, path, {"sql": "SELECT CONCAT(name, '!') AS label FROM data"})
        self.assertIn(b"Alice!", response.data)
        response = self.post(self.client, path, {
            "sql": "UPDATE data SET amount = CONCAT(amount, '0') WHERE name = 'Alice'",
        })
        self.assertIn(b"working copy", response.data)
        self.assertEqual(self.client.get(f"/api/datasets/{dataset_id}").get_json()["rows"][0], ["Alice", "10"])
        response = self.post(self.client, path, {"sql": "SELECT CONCAT(name, amount) AS label FROM data"})
        self.assertIn(b"Alice100", response.data)
        self.post(self.client, f"{path}/save")
        self.assertEqual(self.client.get(f"/api/datasets/{dataset_id}").get_json()["rows"][0], ["Alice", "100"])

        report = self.post(self.client, f"{path}/reports", {
            "report_name": "Native query", "sql": "SELECT CONCAT(name, amount) AS label FROM data",
        })
        self.assertIn(b"Report snapshot created", report.data)
        self.assertIn(b"Alice100", report.data)
        response = self.post(self.client, path, {"sql": "COMMIT"})
        self.assertIn(b"Use a single", response.data)
        response = self.post(self.client, path, {"sql": "SELECT 1; DELETE FROM data"})
        self.assertIn(b"Use a single", response.data)
        response = self.post(self.client, path, {"sql": "SELECT 'unterminated"})
        self.assertIn(b"SQL error", response.data)
        joins = " ".join(f"CROSS JOIN data t{i}" for i in range(1, 10))
        response = self.post(self.client, path, {"sql": f"SELECT t0.name FROM data t0 {joins}"})
        self.assertIn(b"Results limited to 500 rows", response.data)

        other = app.test_client()
        self.account(other, "bob")
        other_id = self.upload(other)
        with app.app_context():
            key = db().execute("SELECT storage_key FROM datasets WHERE id = ?", (other_id,)).fetchone()[0]
        response = self.post(self.client, path, {"sql": f"SELECT * FROM `clio_{key}`.`data`"})
        self.assertIn(b"SQL error", response.data)
        self.assertEqual(other.get(f"/api/datasets/{other_id}").get_json()["rows"][0], ["Alice", "10"])

        self.post(self.client, f"{path}/share", {"allow_sql": "on"})
        with app.app_context():
            token = db().execute("SELECT share_token FROM datasets WHERE id = ?", (dataset_id,)).fetchone()[0]
        visitor = app.test_client()
        response = self.post(visitor, f"/public/{token}", {"sql": "SELECT * FROM data"})
        self.assertIn(b"Alice", response.data)
        response = self.post(visitor, f"/public/{token}", {"sql": "DELETE FROM data"})
        self.assertIn(b"SQL error", response.data)
        self.post(self.client, f"{path}/delete")
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertIn(b"Native query", self.client.get("/").data)

    def test_prepared_copy_uses_mysql_and_preserves_source(self):
        self.account(self.client, "alice")
        dataset_id = self.upload(self.client)
        response = self.client.post(
            f"/api/datasets/{dataset_id}/prepare",
            headers={"X-CSRF-Token": self.token(self.client)},
            json={"name": "Prepared", "options": {"duplicate_rows": 1, "seed": 0}},
        )
        self.assertEqual(response.status_code, 201)
        new_id = response.get_json()["id"]
        datasets = self.client.get("/api/datasets").get_json()["datasets"]
        self.assertEqual(next(item for item in datasets if item["id"] == new_id)["database_id"], "mysql")
        self.assertEqual(len(self.client.get(f"/api/datasets/{new_id}").get_json()["rows"]), 3)
        self.assertEqual(len(self.client.get(f"/api/datasets/{dataset_id}").get_json()["rows"]), 2)

    def test_ml_prepare_mysql_and_cleanup_on_failure(self):
        self.account(self.client, "alice")
        self.post(self.client, "/datasets", {
            "database_id": "mysql",
            "file": (io.BytesIO(b"value\n" + b"".join(f"{i}\n".encode() for i in range(10))), "ml.csv"),
        })
        dataset_id = self.client.get("/api/datasets").get_json()["datasets"][0]["id"]
        path = f"/api/datasets/{dataset_id}/ml-prepare"
        headers = {"X-CSRF-Token": self.token(self.client)}
        response = self.client.post(path, headers=headers, json={"name": "ML"})
        self.assertEqual(response.status_code, 201)
        parts = response.get_json()["datasets"]
        for part in parts.values():
            item = self.client.get(f"/api/datasets/{part['id']}").get_json()
            self.assertEqual(item["database_id"], "mysql")
        original_count = len(self.client.get("/api/datasets").get_json()["datasets"])
        original_create = mysql_storage.create
        created_keys = []

        def fail_third(instance, key, columns, rows):
            if len(created_keys) == 2:
                raise mysql_storage.MySQLStorageError("Simulated failure")
            original_create(instance, key, columns, rows)
            created_keys.append(key)

        with patch('cliosight_app.data.mysql_storage.create', side_effect=fail_third):
            failed = self.client.post(path, headers=headers, json={"name": "Failure"})
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(len(self.client.get("/api/datasets").get_json()["datasets"]), original_count)
        for key in created_keys:
            with self.assertRaises(mysql_storage.MySQLStorageError):
                mysql_storage.read(app.config["MYSQL_INSTANCE"], key)

    def test_api_create_mysql_report_and_update_source(self):
        self.account(self.client, "alice")
        headers = {"X-CSRF-Token": self.token(self.client)}
        response = self.client.post("/api/reports", headers=headers, json={
            "name": "Processed", "database_id": "mysql", "columns": ["name", "amount"],
            "rows": [["Alice", "10"]],
        })
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        created = response.get_json()
        source = self.client.get(f"/api/datasets/{created['dataset_id']}").get_json()
        self.assertEqual(source["database_id"], "mysql")
        with app.app_context():
            key = db().execute("SELECT storage_key FROM datasets WHERE id = ?", (created["dataset_id"],)).fetchone()[0]
            mysql_storage.write(app.config["MYSQL_INSTANCE"], key, ["name", "amount"], [["Alice", "99"]])
        self.assertEqual(self.client.get(f"/api/datasets/{created['dataset_id']}").get_json()["rows"][0],
                         ["Alice", "99"])
        response = self.client.put(f"/api/datasets/{created['dataset_id']}", headers=headers, json={
            "mode": "append", "columns": ["name", "amount"], "rows": [["Bob", "20"]],
        })
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(len(self.client.get(f"/api/datasets/{created['dataset_id']}").get_json()["rows"]), 2)
        self.assertEqual(len(self.client.get(f"/api/reports/{created['id']}").get_json()["rows"]), 1)

    def test_python_client_creates_mysql_data_and_report(self):
        self.account(self.client, "alice")
        server = make_server("127.0.0.1", 0, app)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            client = CliosightClient(f"http://127.0.0.1:{server.server_port}")
            client.login("alice", "password123")
            data = pd.DataFrame({"name": ["A, B", "Mira"], "amount": [10, 20]})
            created = client.create_report("Client report", data, database_id="mysql")
            self.assertEqual(client.read_dataset(created["dataset_id"]).to_dict("records"), [
                {"name": "A, B", "amount": "10"}, {"name": "Mira", "amount": "20"},
            ])
            self.assertEqual(client.read_report(created["url"]).shape[0], 2)
            client.write_dataset(created["dataset_id"], data.head(1), mode="replace")
            self.assertEqual(client.read_dataset(created["dataset_id"]).shape[0], 1)
            self.assertEqual(client.read_report(created["url"]).shape[0], 2)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
