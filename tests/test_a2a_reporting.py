"""Focused tests for the standalone A2A reporting receiver."""
import hashlib
import importlib.util
import json
import socket
import stat
import sys
import threading
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from flask import Flask
from werkzeug.serving import make_server

from a2a_reporting import (
    MetricsValidationError,
    baseline_report_label,
    register_a2a_reporting,
    validate_metrics,
)


TOKEN_A = "report-submit-only-token-" + "a" * 24
TOKEN_B = "other-owner-submit-token-" + "b" * 24


def sender_module():
    sender_path = (
        Path(__file__).resolve().parents[1]
        / "integrations"
        / "genai-stress-testing"
        / "cliosight"
        / "reporting.py"
    )
    spec = importlib.util.spec_from_file_location("stress_reporting_client", sender_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class A2AReportingReceiverTests(unittest.TestCase):
    def setUp(self):
        self.database = Path(__file__).resolve().parent / (
            ".a2a-reporting-%s.sqlite3" % uuid.uuid4().hex
        )
        self.app = self.make_app(self.database, TOKEN_A, 41)
        self.client = self.app.test_client()

    def tearDown(self):
        for suffix in ("", "-journal", "-wal", "-shm"):
            path = Path(str(self.database) + suffix)
            if path.exists():
                path.unlink()

    @staticmethod
    def make_app(database, token, owner_id):
        app = Flask("a2a-reporting-test")
        register_a2a_reporting(
            app,
            database_path=database,
            submit_token=token,
            owner_id=owner_id,
            public_base_url="http://127.0.0.1:8765",
        )
        return app

    @staticmethod
    def metrics(run_id="demo-2026-12-14"):
        return {
            "schema_version": 1,
            "run_id": run_id,
            "period_start": "2026-12-14",
            "period_end": "2026-12-14",
            "workload": "late-fee-en",
            "model": "ollama:aya-expanse:8b",
            "test_count": 12,
            "failure_count": 3,
            "mean_latency_ms": 125.5,
            "p95_latency_ms": 250,
            "token_usage": None,
        }

    @staticmethod
    def detailed_metrics():
        spec = {
            "rule": "Fee is 100.", "prompt": "Calculate fee.", "system": "Write code.",
            "checks": [{"args": [1], "expected": 100}], "function_name": "fee",
            "temperature": 0.0, "seed": 0,
        }
        fingerprint = hashlib.sha256(json.dumps(spec, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        record = {
            "run_id": "original-run", "rule_id": "fee", "lang": "en", "kind": "code",
            "target": "ollama:aya-expanse:8b", "completed_at": "2026-12-14T12:00:00+00:00",
            "latency_ms": 125.5, "case_fingerprint": fingerprint, "case_spec": spec,
            "prompt": spec["prompt"], "system": spec["system"], "response": "def fee(x): return 0",
            "temperature": 0.0, "seed": 0,
            "verdict": {"pass": False, "detail": "0/1 passed", "failed_tests": [
                {"args": [1], "expected": 100, "actual": 0},
            ]},
        }
        key = ["original-run", "fee", "en", "code", record["target"], fingerprint, "2026-12-14"]
        group_hash = hashlib.sha256(json.dumps(key, ensure_ascii=True).encode()).hexdigest()
        metrics = A2AReportingReceiverTests.metrics("run:" + group_hash)
        metrics.update({
            "schema_version": 2, "workload": "fee:en:code:" + fingerprint[:16],
            "test_count": 1, "failure_count": 1, "p95_latency_ms": 125.5,
            "records": [record],
        })
        return metrics

    @staticmethod
    def rpc(method, params, request_id="request-1"):
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }

    def send(self, body, token=TOKEN_A, client=None, **headers):
        request_headers = {
            "Authorization": "Bearer " + token,
            "A2A-Version": "1.0",
            "Content-Type": "application/json",
        }
        request_headers.update(headers)
        return (client or self.client).post(
            "/a2a",
            data=body if isinstance(body, bytes) else json.dumps(body),
            headers=request_headers,
        )

    def submit_metrics(self, payload, request_id):
        response = self.send(self.rpc("SendMessage", {
            "message": {
                "messageId": "message-" + request_id,
                "role": "ROLE_USER",
                "parts": [{"data": payload, "mediaType": "application/json"}],
                "metadata": {"cliosight.skill_id": "stress-test-reporting"},
            }
        }, request_id))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()["result"]["task"]

    def daily_metrics(self, run_id, day, **overrides):
        payload = self.metrics(run_id)
        payload["period_start"] = day
        payload["period_end"] = day
        payload.update(overrides)
        return payload

    def test_agent_card_declares_a2a_10_jsonrpc_reporting_and_bearer(self):
        response = self.client.get("/.well-known/agent-card.json")
        card = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content_type, "application/json")
        self.assertEqual(card["supportedInterfaces"][0]["protocolBinding"], "JSONRPC")
        self.assertEqual(card["supportedInterfaces"][0]["protocolVersion"], "1.0")
        self.assertEqual(card["supportedInterfaces"][0]["url"], "http://127.0.0.1:8765/a2a")
        self.assertEqual(card["skills"][0]["id"], "stress-test-reporting")
        self.assertEqual(
            card["securityRequirements"][0]["schemes"]["reportBearer"]["list"], []
        )

    def test_authenticated_submit_returns_completed_task_and_null_artifact_value(self):
        response = self.send(self.rpc("SendMessage", {
            "message": {
                "messageId": "message-1",
                "role": "ROLE_USER",
                "parts": [{
                    "data": self.metrics(),
                    "mediaType": "application/json",
                }],
                "metadata": {"cliosight.skill_id": "stress-test-reporting"},
            }
        }))
        result = response.get_json()["result"]["task"]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(result["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertEqual(result["contextId"], result["id"])
        artifact = result["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Token usage: unavailable", artifact)
        self.assertNotIn("Token usage: 0", artifact)
        self.assertIn("Mean target-call wall time: 125.5 ms", artifact)
        self.assertEqual(
            response.headers["Cache-Control"],
            "no-store",
        )

    def test_detailed_run_is_stored_retrievable_and_checked_against_metrics(self):
        payload = self.detailed_metrics()
        task = self.submit_metrics(payload, "details")
        self.assertEqual(task["artifacts"][1]["parts"][0]["data"]["records"], payload["records"])
        fetched = self.send(self.rpc("GetTask", {"id": task["id"]})).get_json()["result"]["task"]
        self.assertEqual(fetched["artifacts"], task["artifacts"])
        payload["records"][0]["case_spec"]["checks"][0]["expected"] = 200
        response = self.send(self.rpc("SendMessage", {
            "message": {"messageId": "tampered", "role": "ROLE_USER",
                        "parts": [{"data": payload, "mediaType": "application/json"}],
                        "metadata": {"cliosight.skill_id": "stress-test-reporting"}},
        })).get_json()
        self.assertEqual(response["error"]["code"], -32602)
        self.assertEqual(stat.S_IMODE(self.database.stat().st_mode), 0o600)

    def test_large_detailed_request_is_preserved_and_requests_remain_bounded(self):
        payload = self.detailed_metrics()
        payload["records"][0]["response"] = "x" * 330_000
        task = self.submit_metrics(payload, "large-details")
        self.assertEqual(task["artifacts"][1]["parts"][0]["data"]["records"], payload["records"])
        oversized = self.send(b" " * (1_048_576 + 1)).get_json()
        self.assertEqual(oversized["error"]["code"], -32600)
        self.assertIn("exceeds limit", oversized["error"]["message"])

    def test_baseline_artifact_includes_split(self):
        payload = self.detailed_metrics()
        record = payload["records"][0]
        record["case_spec"].update(baseline_tag="baseline-creation", baseline_split="held-out")
        record["case_fingerprint"] = hashlib.sha256(
            json.dumps(record["case_spec"], sort_keys=True, ensure_ascii=True).encode()
        ).hexdigest()
        payload.update(schema_version=3, run_id=record["run_id"], workload="complete-run")
        task = self.submit_metrics(payload, "baseline")
        self.assertTrue(task["artifacts"][0]["parts"][0]["text"].startswith(
            "# Baseline - Held-out - GenAI stress-test report\n"
        ))

    def test_pmjay_baseline_labels_are_distinct_and_not_mixed(self):
        payload = self.detailed_metrics()
        record = payload["records"][0]
        record["case_spec"].update(baseline_tag="baseline-creation", baseline_split="held-out",
                                   baseline_domain="pmjay-senior")
        self.assertEqual(baseline_report_label(payload), "Baseline - PM-JAY - Held-out")
        mixed = json.loads(json.dumps(payload))
        mixed["records"].append(json.loads(json.dumps(record)))
        mixed["records"][1]["case_spec"].pop("baseline_domain")
        self.assertIsNone(baseline_report_label(mixed))
        record["case_spec"]["baseline_domain"] = "unknown"
        self.assertIsNone(baseline_report_label(payload))

    def test_human_loyalty_labels_require_matching_tiers(self):
        payload = self.detailed_metrics()
        record = payload["records"][0]
        record["case_spec"].update(baseline_tag="baseline-creation", baseline_split="development",
                                   baseline_domain="loyalty-human", baseline_tier="hard")
        self.assertEqual(baseline_report_label(payload), "Baseline - Loyalty Human - Hard - Development")
        second = json.loads(json.dumps(record))
        payload["records"].append(second)
        second["case_spec"]["baseline_tier"] = "medium"
        self.assertIsNone(baseline_report_label(payload))
        second["case_spec"]["baseline_tier"] = "hard"
        record["case_spec"].pop("baseline_tier")
        self.assertIsNone(baseline_report_label(payload))

    def test_early_calendar_dates_report_unavailable_history(self):
        task = self.submit_metrics(
            self.daily_metrics("earliest", "0001-01-01"), "earliest"
        )
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Previous UTC day: unavailable", artifact)
        self.assertIn("Preceding seven UTC days: unavailable", artifact)
        task = self.submit_metrics(
            self.daily_metrics("second-day", "0001-01-02"), "second-day"
        )
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Previous UTC day (0001-01-01):", artifact)
        self.assertIn("Preceding seven UTC days: unavailable", artifact)

    def test_zero_tests_do_not_report_measured_latency(self):
        task = self.submit_metrics(
            self.daily_metrics(
                "zero-tests", "2026-12-14", test_count=0, failure_count=0,
                mean_latency_ms=0, p95_latency_ms=0,
            ),
            "zero-tests",
        )
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Mean target-call wall time: unavailable", artifact)
        self.assertIn("P95 target-call wall time: unavailable", artifact)

    def test_idempotency_same_metrics_and_conflict_for_changed_metrics(self):
        message = {
            "message": {
                "messageId": "message-1",
                "role": "ROLE_USER",
                "parts": [{"data": self.metrics(), "mediaType": "application/json"}],
                "metadata": {"cliosight.skill_id": "stress-test-reporting"},
            }
        }
        first = self.send(self.rpc("SendMessage", message)).get_json()["result"]["task"]
        second = self.send(self.rpc("SendMessage", message, "request-2")).get_json()["result"]["task"]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["artifacts"], second["artifacts"])

        changed = self.metrics()
        changed["failure_count"] = 4
        message["message"]["parts"][0]["data"] = changed
        conflict = self.send(self.rpc("SendMessage", message, "request-3")).get_json()
        self.assertEqual(conflict["error"]["code"], -32602)
        self.assertEqual(conflict["id"], "request-3")

    def test_comparison_uses_only_exact_workload_model_on_previous_utc_day(self):
        matching = self.daily_metrics(
            "prior-matching",
            "2026-12-13",
            mean_latency_ms=100,
            p95_latency_ms=200,
            token_usage=80,
        )
        self.submit_metrics(matching, "prior-matching")
        wrong_workload = self.daily_metrics(
            "prior-other-workload", "2026-12-13", workload="another-workload"
        )
        self.submit_metrics(wrong_workload, "prior-other-workload")
        wrong_model = self.daily_metrics(
            "prior-other-model", "2026-12-13", model="other-model"
        )
        self.submit_metrics(wrong_model, "prior-other-model")

        current = self.daily_metrics(
            "current-run", "2026-12-14", token_usage=100
        )
        task = self.submit_metrics(current, "current-run")
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Previous UTC day (2026-12-13)", artifact)
        self.assertIn("Mean latency: 125.5 ms vs 100 ms (delta +25.5 ms)", artifact)
        self.assertIn("P95 latency: 250 ms vs 200 ms (delta +50 ms)", artifact)
        self.assertIn("Preceding seven UTC days (2026-12-07 to 2026-12-13): unavailable", artifact)
        self.assertIn("matching daily coverage 1/7", artifact)

    def test_complete_seven_day_baseline_uses_weighted_mean_and_never_averages_p95(self):
        for offset in range(7, 0, -1):
            day = date(2026, 12, 14) - timedelta(days=offset)
            payload = self.daily_metrics(
                "history-%d" % offset,
                day.isoformat(),
                test_count=10,
                failure_count=1,
                mean_latency_ms=100 + offset,
                p95_latency_ms=200 + offset,
                token_usage=50 + offset,
            )
            self.submit_metrics(payload, "history-%d" % offset)

        current = self.daily_metrics(
            "current-comparison",
            "2026-12-14",
            test_count=12,
            failure_count=3,
            mean_latency_ms=125.5,
            p95_latency_ms=250,
            token_usage=70,
        )
        task = self.submit_metrics(current, "current-comparison")
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Average daily test count: 12 vs 10 (delta +2)", artifact)
        self.assertIn("Failure rate: 25% vs 10% (delta +15 percentage points)", artifact)
        self.assertIn("Test-weighted mean latency: 125.5 ms vs 104 ms (delta +21.5 ms)", artifact)
        self.assertIn("P95 latency: unavailable (daily P95 values cannot be combined", artifact)
        self.assertNotIn("P95 latency: 250 ms vs 203", artifact)
        self.assertIn("Average daily token usage: 70 vs 54 (delta +16)", artifact)

    def test_missing_and_nondaily_history_is_reported_unavailable_not_zero(self):
        for offset in range(2, 8):
            day = date(2026, 12, 14) - timedelta(days=offset)
            self.submit_metrics(
                self.daily_metrics("partial-%d" % offset, day.isoformat()),
                "partial-%d" % offset,
            )
        ranged_history = self.metrics("ranged-history")
        ranged_history["period_start"] = "2026-12-12"
        ranged_history["period_end"] = "2026-12-13"
        self.submit_metrics(ranged_history, "ranged-history")

        current = self.daily_metrics("partial-current", "2026-12-14")
        task = self.submit_metrics(current, "partial-current")
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Previous UTC day (2026-12-13): unavailable", artifact)
        self.assertIn("matching daily coverage 6/7", artifact)
        self.assertNotIn("coverage 0/7", artifact)

        range_metrics = self.metrics("range-current")
        range_metrics["period_start"] = "2026-12-13"
        range_metrics["period_end"] = "2026-12-14"
        range_task = self.submit_metrics(range_metrics, "range-current")
        range_artifact = range_task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Historical comparison (UTC)", range_artifact)
        self.assertIn("unavailable (current report is not a single UTC day)", range_artifact)

    def test_zero_test_days_do_not_make_zero_rates_or_latency_comparisons(self):
        empty_previous = self.daily_metrics(
            "empty-previous",
            "2026-12-13",
            test_count=0,
            failure_count=0,
            mean_latency_ms=0,
            p95_latency_ms=0,
        )
        self.submit_metrics(empty_previous, "empty-previous")
        empty_current = self.daily_metrics(
            "empty-current",
            "2026-12-14",
            test_count=0,
            failure_count=0,
            mean_latency_ms=0,
            p95_latency_ms=0,
        )
        task = self.submit_metrics(empty_current, "empty-current")
        artifact = task["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Failure rate: unavailable", artifact)
        self.assertIn("Mean latency: unavailable", artifact)
        self.assertIn("P95 latency: unavailable", artifact)
        self.assertNotIn("vs 0 ms", artifact)

    def test_owner_task_limit_fails_closed_without_deleting_and_keeps_retries_idempotent(self):
        with patch("a2a_reporting.MAX_TASKS_PER_OWNER", 2):
            first_metrics = self.metrics("capacity-first")
            second_metrics = self.metrics("capacity-second")
            first = self.submit_metrics(first_metrics, "capacity-first")
            second = self.submit_metrics(second_metrics, "capacity-second")

            retry = self.submit_metrics(first_metrics, "capacity-retry")
            self.assertEqual(retry["id"], first["id"])
            self.assertEqual(retry["artifacts"], first["artifacts"])

            third_metrics = self.metrics("capacity-third")
            third_message = {
                "message": {
                    "messageId": "message-capacity-third",
                    "role": "ROLE_USER",
                    "parts": [{"data": third_metrics, "mediaType": "application/json"}],
                    "metadata": {"cliosight.skill_id": "stress-test-reporting"},
                }
            }
            rejected = self.send(
                self.rpc("SendMessage", third_message, "capacity-third")
            ).get_json()["error"]
            self.assertEqual(rejected["code"], -32000)
            self.assertIn("capacity", rejected["message"].lower())

            for existing in (first, second):
                fetched = self.send(
                    self.rpc("GetTask", {"id": existing["id"]})
                ).get_json()["result"]["task"]
                self.assertEqual(fetched["artifacts"], existing["artifacts"])

            owner_b_app = self.make_app(self.database, TOKEN_B, 42)
            owner_b_client = owner_b_app.test_client()
            owner_b_message = {
                "message": {
                    "messageId": "message-owner-b",
                    "role": "ROLE_USER",
                    "parts": [{
                        "data": self.metrics("capacity-owner-b"),
                        "mediaType": "application/json",
                    }],
                    "metadata": {"cliosight.skill_id": "stress-test-reporting"},
                }
            }
            owner_b_response = self.send(
                self.rpc("SendMessage", owner_b_message, "capacity-owner-b"),
                token=TOKEN_B,
                client=owner_b_client,
            )
            self.assertIn("task", owner_b_response.get_json()["result"])

    def test_idempotent_retry_keeps_original_comparison_artifact(self):
        prior = self.daily_metrics(
            "snapshot-prior", "2026-12-13", mean_latency_ms=90
        )
        prior_task = self.submit_metrics(prior, "snapshot-prior")
        prior_artifact = prior_task["artifacts"][0]["parts"][0]["text"]

        current = self.daily_metrics("snapshot-current", "2026-12-14")
        first = self.submit_metrics(current, "snapshot-current")
        original_artifact = first["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Mean latency: 125.5 ms vs 90 ms", original_artifact)

        later_prior = self.daily_metrics(
            "snapshot-prior-later", "2026-12-13", mean_latency_ms=40
        )
        self.submit_metrics(later_prior, "snapshot-prior-later")
        later_current = self.daily_metrics("snapshot-current-later", "2026-12-14")
        later_artifact = self.submit_metrics(
            later_current, "snapshot-current-later"
        )["artifacts"][0]["parts"][0]["text"]
        self.assertIn("Mean latency: 125.5 ms vs 40 ms", later_artifact)

        retry = self.submit_metrics(current, "snapshot-current-retry")
        self.assertEqual(retry["id"], first["id"])
        self.assertEqual(retry["artifacts"][0]["parts"][0]["text"], original_artifact)
        stored_prior = self.send(
            self.rpc("GetTask", {"id": prior_task["id"]})
        ).get_json()["result"]["task"]
        self.assertEqual(stored_prior["artifacts"][0]["parts"][0]["text"], prior_artifact)

    def test_token_owner_scope_and_loopback_are_enforced(self):
        with self.subTest("missing token"):
            response = self.client.post(
                "/a2a",
                json=self.rpc("GetTask", {"id": "missing"}),
                headers={"A2A-Version": "1.0"},
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

        foreign = self.client.post(
            "/a2a",
            json=self.rpc("GetTask", {"id": "missing"}),
            headers={
                "Authorization": "Bearer " + TOKEN_A,
                "A2A-Version": "1.0",
                "X-Forwarded-For": "127.0.0.1",
            },
            environ_base={"REMOTE_ADDR": "198.51.100.10"},
        )
        self.assertEqual(foreign.status_code, 403)

        spoofed = self.client.post(
            "/a2a",
            json=self.rpc("GetTask", {"id": "missing"}),
            headers={
                "Authorization": "Bearer " + TOKEN_A,
                "A2A-Version": "1.0",
                "X-Forwarded-Host": "127.0.0.1",
            },
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )
        self.assertEqual(spoofed.status_code, 403)

        owner_b_app = self.make_app(self.database, TOKEN_B, 42)
        owner_b_client = owner_b_app.test_client()
        message = {
            "message": {
                "messageId": "message-b",
                "role": "ROLE_USER",
                "parts": [{"data": self.metrics(), "mediaType": "application/json"}],
                "metadata": {"cliosight.skill_id": "stress-test-reporting"},
            }
        }
        task_a = self.send(self.rpc("SendMessage", message)).get_json()["result"]["task"]
        task_b_response = self.send(
            self.rpc("SendMessage", message, "request-b"),
            token=TOKEN_B,
            client=owner_b_client,
        )
        task_b = task_b_response.get_json()["result"]["task"]
        self.assertNotEqual(task_a["id"], task_b["id"])
        hidden = owner_b_client.post(
            "/a2a",
            json=self.rpc("GetTask", {"id": task_a["id"]}),
            headers={"Authorization": "Bearer " + TOKEN_B, "A2A-Version": "1.0"},
        ).get_json()
        self.assertEqual(hidden["error"]["code"], -32001)

    def test_schema_version_headers_and_untrusted_inputs_fail_closed(self):
        self.assertEqual(
            self.send(
                self.rpc("GetTask", {"id": "missing"}),
                **{"A2A-Version": "0.3"},
            ).get_json()["error"]["code"],
            -32009,
        )
        bad = self.metrics()
        bad["failure_count"] = 13
        with self.assertRaises(MetricsValidationError):
            validate_metrics(bad)
        bad = self.metrics()
        bad["run_id"] = "../../etc/passwd"
        with self.assertRaises(MetricsValidationError):
            validate_metrics(bad)
        bad = self.metrics()
        bad["token_usage"] = True
        with self.assertRaises(MetricsValidationError):
            validate_metrics(bad)

        duplicate_json = (
            b'{"jsonrpc":"2.0","id":"x","id":"y","method":"GetTask","params":{"id":"x"}}'
        )
        self.assertEqual(
            self.send(duplicate_json).get_json()["error"]["code"],
            -32700,
        )
        oversized = b" " * (16_384 + 1)
        self.assertEqual(
            self.send(oversized).get_json()["error"]["code"],
            -32600,
        )

    def test_rejects_weak_tokens_non_loopback_origins_and_shared_db_permissions(self):
        with self.assertRaises(ValueError):
            self.make_app(self.database, "weak", 5)
        with self.assertRaises(ValueError):
            register_a2a_reporting(
                Flask("bad-origin"),
                database_path=self.database,
                submit_token=TOKEN_A,
                owner_id=41,
                public_base_url="http://example.com",
            )

    def test_stress_sender_interoperates_against_disposable_receiver_database(self):
        sender = sender_module()
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        base_url = "http://127.0.0.1:%d" % port
        integration_database = Path(__file__).resolve().parent / (
            ".a2a-reporting-sender-%s.sqlite3" % uuid.uuid4().hex
        )
        integration_app = Flask("a2a-reporting-sender-test")
        register_a2a_reporting(
            integration_app,
            database_path=integration_database,
            submit_token=TOKEN_A,
            owner_id=88,
            public_base_url=base_url,
        )
        server = make_server("127.0.0.1", port, integration_app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            response = sender.send_report(
                self.metrics(),
                base_url + "/.well-known/agent-card.json",
                TOKEN_A,
            )
            task = response["task"]
            self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
            self.assertIn("Token usage: unavailable", task["artifacts"][0]["parts"][0]["text"])
            detailed = self.detailed_metrics()
            project = str(Path(__file__).resolve().parents[1] / "integrations" / "genai-stress-testing")
            with patch.object(sys, "path", [project] + sys.path):
                from cliosight import metrics
                detailed = metrics.build_documents(detailed["records"], include_details=True)[0]
            detailed_task = sender.send_report(detailed, base_url + "/.well-known/agent-card.json", TOKEN_A)["task"]
            self.assertEqual(detailed_task["artifacts"][1]["parts"][0]["data"]["records"], detailed["records"])

            get_task = {
                "jsonrpc": "2.0",
                "id": "retrieve-1",
                "method": "GetTask",
                "params": {"id": task["id"]},
            }
            request = Request(
                base_url + "/a2a",
                data=json.dumps(get_task).encode("utf-8"),
                headers={
                    "Authorization": "Bearer " + TOKEN_A,
                    "A2A-Version": "1.0",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urlopen(request, timeout=5) as result:
                retrieved = json.loads(result.read().decode("utf-8"))
            self.assertEqual(retrieved["result"]["task"]["id"], task["id"])
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
            for suffix in ("", "-journal", "-wal", "-shm"):
                path = Path(str(integration_database) + suffix)
                if path.exists():
                    path.unlink()


if __name__ == "__main__":
    unittest.main()
