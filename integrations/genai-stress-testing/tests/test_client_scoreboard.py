import copy
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from cliosight import harness, web
from cliosight.sdk import GenAIStressClient, build_scoreboard


def records(run_id="a" * 32, model="ollama:sample"):
    return [{
        "run_id": run_id, "rule_id": "fee", "lang": language, "kind": kind,
        "target": model, "completed_at": "2026-12-22T09:00:00+05:30",
        "latency_ms": 100, "case_fingerprint": str(index + 1) * 64,
        "rule_difficulty": "easy", "verification": {"method": "test"},
        "case_spec": {"rule_difficulty": "easy"},
        "verdict": {"pass": index != 0, "detail": "test"},
    } for index, (language, kind) in enumerate(
        (("en", "answer"), ("en", "code"), ("hi", "answer"), ("hi", "code"))
    )]


class ScoreboardTests(unittest.TestCase):
    def test_response_weighting_breakdowns_and_provenance(self):
        first = records()
        second = records("b" * 32, "ollama:other")
        for record in second:
            record["verdict"]["pass"] = True
            record["completed_at"] = "2026-12-23T09:00:00+05:30"
        result = build_scoreboard([first, second])
        overall = result[0]
        self.assertEqual((overall["passed"], overall["completed"], overall["score_percent"]), (7, 8, 87.5))
        self.assertEqual(overall["coverage"], "unknown")
        self.assertIsNone(overall["expected"])
        self.assertEqual(len([row for row in result if row["row_type"] == "daily_model"]), 2)
        details = [row for row in result if row["row_type"] == "response"]
        self.assertEqual(json.loads(details[0]["record_json"]), first[0])

    def test_original_plan_marks_missing_and_infrastructure_incomplete(self):
        run = records()
        run[1]["verdict"] = {"pass": False, "detail": "Docker CLI not found; disabled"}
        plan = [(row["rule_id"], row["lang"], row["kind"]) for row in run]
        result = build_scoreboard([run[:2]], expected_cases={"a" * 32: plan})
        self.assertEqual((result[0]["passed"], result[0]["completed"], result[0]["incomplete"]), (0, 1, 3))
        self.assertEqual(result[0]["score_percent"], 0)
        self.assertEqual(result[0]["expected"], 4)
        empty = build_scoreboard([[run[1]]])
        self.assertIsNone(empty[0]["score_percent"])
        self.assertEqual(empty[0]["incomplete"], 1)

    def test_duplicates_invalid_verdicts_and_case_plans_raise(self):
        run = records()
        broken = copy.deepcopy(run)
        broken[0]["verdict"]["pass"] = "false"
        for runs, plans in (
            ([run, run], None), ([run + [run[0]]], None), ([broken], None),
            ([run], {}), ([run], {"a" * 32: [("fee", "en", "answer")]}),
        ):
            with self.subTest(plans=plans), self.assertRaises(ValueError):
                build_scoreboard(runs, expected_cases=plans)


class ClientApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.previous_app = web.APP
        web.APP = web.App()
        web.APP.history = str(Path(self.temporary.name) / "history")
        self.auth = patch.object(web, "authorize", return_value=200)
        self.auth.start()
        self.httpd = web.serve("127.0.0.1", 0, block=False, load_config=False)
        self.client = GenAIStressClient("http://127.0.0.1:%s" % self.httpd.server_address[1])

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.auth.stop()
        web.APP = self.previous_app
        self.temporary.cleanup()

    def test_client_reads_archived_records_and_builds_scoreboard(self):
        run = records()
        harness.archive_run(run, web.APP.history)
        self.assertEqual(self.client.runs()[0]["run_id"], "a" * 32)
        saved = self.client.read_run("a" * 32)
        self.assertEqual(saved, run)
        self.assertEqual(self.client.scoreboard([saved])[0]["score_percent"], 75)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.client.read_run("c" * 32)
        self.assertEqual(caught.exception.code, 404)

    def test_client_rejects_nonlocal_endpoints_and_arbitrary_paths(self):
        for url in ("https://example.com", "http://127.0.0.1/path", "http://user:pass@localhost"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                GenAIStressClient(url)
        with self.assertRaises(ValueError):
            self.client.read_run("../results")
        self.assertEqual(self.client.runs(), [])

    def test_sdk_documentation_and_notebook_download(self):
        with self.client._http.open(self.client.base_url + "/") as response:
            main_page = response.read().decode()
        self.assertIn('id="theme-toggle"', main_page)
        self.assertIn('aria-pressed="false"', main_page)
        self.assertIn('href="/python-sdk">Python SDK Docs</a>', main_page)
        with self.client._http.open(self.client.base_url + "/python-sdk") as response:
            page = response.read().decode()
        self.assertIn("GenAIStressClient", page)
        self.assertIn("CliosightClient", page)
        with self.client._http.open(self.client.base_url + "/python-sdk/scoreboard.ipynb") as response:
            notebook = json.load(response)
            self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(notebook["nbformat"], 4)


if __name__ == "__main__":
    unittest.main()
