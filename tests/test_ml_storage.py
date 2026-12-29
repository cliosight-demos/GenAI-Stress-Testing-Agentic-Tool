import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from werkzeug.serving import make_server

from cliosight_app.data import ml_storage
from app import app, init_db
from automation_worker import Worker
from cliosight_client import CliosightClient


class MLClientTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        old_config = dict(app.config)
        self.addCleanup(lambda: app.config.update(old_config))
        app.config.update(TESTING=True, DATABASE=str(Path(self.directory.name) / "ml.sqlite3"))
        init_db()
        for username in ("alice", "bob"):
            account = app.test_client()
            token = account.get("/api/session").json["csrf_token"]
            account.post("/register", data={"username": username, "password": "password123",
                                            "csrf_token": token})
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.client = CliosightClient(base_url)
        self.client.login("alice", "password123")
        self.other = CliosightClient(base_url)
        self.other.login("bob", "password123")
        self.worker = Worker(app.config["DATABASE"], Path(self.directory.name) / "automation", base_url)

    def finish(self, job):
        self.assertEqual(job["status"], "queued")
        self.worker.pass_once()
        return self.client.wait_for_ml_job(job["id"], timeout=1, poll_seconds=0)

    def test_classifier_regressor_prediction_evaluation_and_clustering(self):
        frame = pd.DataFrame({
            "amount": list(range(20)),
            "region": ["north", "south"] * 10,
            "class": ["no", "yes"] * 10,
            "target": [2 * i + 1 for i in range(20)],
        })
        dataset = self.client.create_dataset("Training", frame)
        test = self.client.create_dataset("Test", frame.iloc[:6])
        classifier = self.finish(self.client.train_classifier(
            dataset, "class", ["amount", "region"]))["result"]["model_id"]
        regressor = self.finish(self.client.train_regressor(
            dataset, "target", ["amount", "region"]))["result"]["model_id"]
        predicted = self.finish(self.client.predict(classifier, test))["result"]["predictions"]
        self.assertEqual(predicted, frame["class"].iloc[:6].tolist())
        metrics = self.finish(self.client.evaluate_model(classifier, test, "class"))["result"]
        self.assertEqual(metrics["accuracy"], 1.0)
        regression = self.finish(self.client.predict(regressor, test))["result"]["predictions"]
        self.assertLess(np.mean(np.abs(np.asarray(regression) - frame["target"].iloc[:6])), 1.0)
        metrics = self.finish(self.client.evaluate_model(regressor, test, "target"))["result"]
        self.assertGreater(metrics["r2"], 0.9)
        clusters = self.finish(self.client.cluster(test, ["amount", "region"], 2))["result"]
        self.assertEqual(len(clusters["labels"]), 6)
        self.assertEqual(set(clusters["labels"]), {0, 1})
        self.assertEqual({item["id"] for item in self.client.ml_models()}, {classifier, regressor})

        other_dataset = self.other.create_dataset("Other", frame.iloc[:2])
        with self.assertRaises(requests.HTTPError) as forbidden:
            self.other.predict(classifier, other_dataset)
        self.assertEqual(forbidden.exception.response.status_code, 404)
        self.client.delete_ml_model(classifier)
        with self.assertRaises(requests.HTTPError) as deleted:
            self.client.predict(classifier, test)
        self.assertEqual(deleted.exception.response.status_code, 404)

    def test_snapshot_validation_and_failed_jobs(self):
        dataset = self.client.create_dataset("Numbers", pd.DataFrame({
            "number": ["1", "2", "3"], "label": ["a", "b", "a"],
        }))
        job = self.client.train_classifier(dataset, "label", ["number"])
        self.client.write_dataset(dataset, pd.DataFrame({
            "number": ["bad", "bad", "bad"], "label": ["a", "a", "a"],
        }))
        model_id = self.finish(job)["result"]["model_id"]
        failed = self.client.predict(model_id, dataset)
        self.worker.pass_once()
        with self.assertRaisesRegex(RuntimeError, "must contain numbers"):
            self.client.wait_for_ml_job(failed["id"], timeout=1, poll_seconds=0)
        for action in (
            lambda: self.client.train_classifier(dataset, "label", ["label"]),
            lambda: self.client.cluster(dataset, ["number"], True),
            lambda: self.client.predict(99999, dataset),
        ):
            with self.assertRaises(requests.HTTPError):
                action()
        self.assertEqual(self.other.ml_models(), [])
        with self.assertRaises(requests.HTTPError) as forbidden:
            self.other.read_ml_job(job["id"])
        self.assertEqual(forbidden.exception.response.status_code, 404)

    def test_queue_limit_and_interrupted_recovery(self):
        dataset = self.client.create_dataset("Input", pd.DataFrame({"x": [1, 2], "y": ["a", "b"]}))
        jobs = [self.client.train_classifier(dataset, "y", ["x"]) for _ in range(ml_storage.MAX_ACTIVE)]
        with self.assertRaises(requests.HTTPError) as limit:
            self.client.train_classifier(dataset, "y", ["x"])
        self.assertEqual(limit.exception.response.status_code, 429)
        with self.worker.connect() as connection:
            claimed = ml_storage.claim_job(connection, self.worker.host + ":99999999")
            self.assertEqual(claimed["id"], jobs[0]["id"])
        self.worker.pass_once()
        self.assertEqual(self.client.read_ml_job(jobs[0]["id"])["status"], "succeeded")

    def test_corrupt_model_fails_explicitly(self):
        dataset = self.client.create_dataset("Input", pd.DataFrame({"x": [1, 2], "y": ["a", "b"]}))
        model_id = self.finish(self.client.train_classifier(dataset, "y", ["x"]))["result"]["model_id"]
        with sqlite3.connect(app.config["DATABASE"]) as connection:
            connection.execute("UPDATE ml_models SET model_json=? WHERE id=?", ("{", model_id))
        with self.assertRaises(requests.HTTPError) as invalid:
            self.client.predict(model_id, dataset)
        self.assertEqual(invalid.exception.response.status_code, 503)
        with self.assertRaises(requests.HTTPError) as listing:
            self.client.ml_models()
        self.assertEqual(listing.exception.response.status_code, 503)


class MLModelTests(unittest.TestCase):
    def test_mixed_features_json_roundtrip_and_unknown_categories(self):
        rows = [["1", "north", "no"], ["2", "south", "yes"],
                ["", "north", "no"], ["4", "south", "yes"]]
        model = ml_storage.fit("classifier", rows, ["amount", "region"], "label")
        restored = json.loads(json.dumps(model, allow_nan=False))
        ml_storage.validate_model(restored)
        self.assertEqual(ml_storage.predict(restored, rows), ["no", "yes", "no", "yes"])
        self.assertEqual(len(ml_storage.predict(restored, [["3", "new-region"]])), 1)

    def test_invalid_values_and_cluster_inputs_fail_explicitly(self):
        with self.assertRaisesRegex(ValueError, "non-finite"):
            ml_storage.fit("regressor", [["nan", "1"], ["2", "2"]], ["x"], "y")
        with self.assertRaisesRegex(ValueError, "distinct rows"):
            ml_storage.fit("cluster", [["1"], ["1"]], ["x"], n_clusters=2)
        with self.assertRaisesRegex(ValueError, "2-20"):
            ml_storage.fit("classifier", [["1", "same"], ["2", "same"]], ["x"], "y")
        with self.assertRaisesRegex(ValueError, "format"):
            ml_storage.validate_model({"version": 999, "kind": "classifier"})

    def test_multiclass_roundtrip(self):
        rows = [[label, label] for label in ["a", "b", "c"] * 4]
        model = ml_storage.fit("classifier", rows, ["x"], "y")
        restored = json.loads(json.dumps(model))
        self.assertEqual(ml_storage.predict(restored, rows), [row[1] for row in rows])
        self.assertEqual(set(restored["classes"]), {"a", "b", "c"})

    def test_serialized_job_limit_includes_metadata(self):
        connection = sqlite3.connect(":memory:")
        connection.executescript(ml_storage.SCHEMA)
        with self.assertRaisesRegex(ValueError, "2 MiB"):
            ml_storage.create_job(connection, 1, "cluster", {"rows": "x" * ml_storage.MAX_TABLE_BYTES})
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM ml_jobs").fetchone()[0], 0)
        connection.row_factory = sqlite3.Row
        ml_storage.create_job(connection, 1, "cluster", {})
        connection.commit()
        job = ml_storage.claim_job(connection, "test:1")
        error = ml_storage.finish_job(
            connection, job, result={"labels": "x" * ml_storage.MAX_TABLE_BYTES}
        )
        self.assertIn("2 MiB", error)
        record = connection.execute("SELECT status, result_json, payload_json FROM ml_jobs").fetchone()
        self.assertEqual(tuple(record), ("failed", None, "{}"))

    def test_model_limit_fails_job_without_creating_model(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(ml_storage.SCHEMA)
        model = ml_storage.fit("classifier", [["a", "a"], ["b", "b"]], ["x"], "y")
        connection.executemany(
            "INSERT INTO ml_models (owner_id, kind, model_json, created_at) VALUES (1, 'classifier', ?, ?)",
            [(json.dumps(model), ml_storage.now())] * ml_storage.MAX_MODELS,
        )
        ml_storage.create_job(connection, 1, "train_classifier", {})
        connection.commit()
        job = ml_storage.claim_job(connection, "test:1")
        self.assertIn("50 saved", ml_storage.finish_job(connection, job, model=model))
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM ml_models").fetchone()[0], 50)
        self.assertEqual(connection.execute("SELECT status FROM ml_jobs").fetchone()[0], "failed")
