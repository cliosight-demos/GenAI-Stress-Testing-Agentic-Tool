"""Model choices and the local UI API. Offline only."""
import json
import io
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from unittest.mock import Mock, patch

from cliosight import adversary, harness, models, web
from cliosight.client import GenAIStressClient
from cliosight.llm import DEFAULTS, role_config


class ModelChoices(unittest.TestCase):
    def setUp(self):
        self.env = {key: os.environ.get(key) for key in (
            "ADVERSARY_PROVIDER", "ADVERSARY_MODEL", "CRITIC_PROVIDER", "CRITIC_MODEL",
            "VERIFIER_PROVIDER", "VERIFIER_MODEL", "DISPUTE_PROVIDER", "DISPUTE_MODEL",
            "TARGET_PROVIDER", "TARGET_MODEL", "GEMINI_API_KEY"
        )}

    def tearDown(self):
        for key, value in self.env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_project_defaults_are_listed(self):
        listed = {
            "adversary": {(c["provider"], c["model"]) for c in models.ADVERSARY_CHOICES},
            "verifier": {(c["provider"], c["model"]) for c in models.VERIFIER_CHOICES},
        }
        listed["critic"] = {(c["provider"], c["model"]) for c in models.CRITIC_CHOICES}
        self.assertIn(DEFAULTS["adversary"], listed["adversary"])
        self.assertIn(DEFAULTS["critic"], listed["critic"])
        self.assertIn(DEFAULTS["verifier"], listed["verifier"])
        self.assertIn(("mock", "mock"), listed["adversary"])
        self.assertIn(("mock", "mock"), listed["verifier"])
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(role_config("target"), ("ollama", "aya-expanse:8b"))
            self.assertEqual(role_config("dispute"), ("off", "off"))
            for role in ("adversary", "critic", "verifier"):
                self.assertEqual(role_config(role)[0], "ollama")

    def test_apply_sets_env_and_rejects_unknown_provider(self):
        applied = models.apply_config({
            "adversary": {"provider": "copilot", "model": "gemini-4-neon"},
            "verifier": {"provider": "ollama", "model": "phi4"},
        })
        self.assertEqual(applied["adversary"]["model"], "gemini-4-neon")
        self.assertEqual(os.environ["VERIFIER_MODEL"], "phi4")
        with self.assertRaises(models.ConfigError):
            models.apply_selection("adversary", "cohere", "command-r")
        with self.assertRaises(models.ConfigError):
            models.apply_selection("verifier", "ollama", "not a model")
        os.environ["DISPUTE_PROVIDER"] = "anthropic"
        self.assertEqual(models.apply_selection("dispute", "off", "off")["provider"], "off")
        self.assertEqual(os.environ["DISPUTE_PROVIDER"], "off")
        self.assertEqual(role_config("dispute"), ("off", "off"))

    def test_copilot_auto_is_available_for_every_role(self):
        for role, choices in models.CHOICES.items():
            with self.subTest(role=role):
                self.assertIn(("copilot", "auto"), {
                    (choice["provider"], choice["model"]) for choice in choices
                })
        self.assertEqual(
            models.validate_selection("target", "copilot", "auto"),
            ("copilot", "auto"),
        )

    def test_local_phi4_verifier_can_be_selected_from_the_ui_choices(self):
        choice = next(choice for choice in models.public_config()["verifier"]["choices"]
                      if choice["provider"] == "ollama" and choice["model"] == "phi4")
        models.apply_selection("verifier", choice["provider"], choice["model"])
        self.assertEqual(role_config("verifier"), ("ollama", "phi4"))

    def test_local_qwen3_target_can_be_selected_from_the_ui_choices(self):
        choice = next(choice for choice in models.public_config()["target"]["choices"]
                      if choice["provider"] == "ollama" and choice["model"] == "qwen3:8b")
        models.apply_selection("target", choice["provider"], choice["model"])
        self.assertEqual(role_config("target"), ("ollama", "qwen3:8b"))

    def test_local_qwen36_target_is_supported(self):
        self.assertEqual(models.validate_selection("target", "ollama", "qwen3.6:27b"),
                         ("ollama", "qwen3.6:27b"))

    def test_named_copilot_targets_can_be_selected_from_the_ui_choices(self):
        choices = {(choice["provider"], choice["model"])
                   for choice in models.public_config()["target"]["choices"]}
        for model in ("gemini-4-hydrogen", "gemini-4-neon", "claude-sonnet-5.5"):
            with self.subTest(model=model):
                self.assertIn(("copilot", model), choices)
                models.apply_selection("target", "copilot", model)
                self.assertEqual(role_config("target"), ("copilot", model))

    def test_saved_config_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ui_config.json")
            models.save_config({
                "adversary": {"provider": "mock", "model": "mock"},
                "verifier": {"provider": "mock", "model": "mock"},
            }, path)
            os.environ["ADVERSARY_MODEL"] = "gemini-2.5-pro"
            models.load_saved_config(path)
            self.assertEqual(os.environ["ADVERSARY_PROVIDER"], "mock")
            self.assertEqual(os.environ["ADVERSARY_MODEL"], "mock")

    def test_target_round_trip_and_old_configs(self):
        config = {
            "adversary": {"provider": "mock", "model": "mock"},
            "verifier": {"provider": "mock", "model": "mock"},
            "target": {"provider": "ollama", "model": "aya-expanse:8b"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ui_config.json")
            models.save_config(config, path)
            os.environ["TARGET_PROVIDER"] = "mock"
            os.environ["TARGET_MODEL"] = "mock"
            models.load_saved_config(path)
            self.assertEqual(role_config("target"), ("ollama", "aya-expanse:8b"))
            del config["target"]
            models.save_config(config, path)
            os.environ["TARGET_PROVIDER"] = "mock"
            os.environ["TARGET_MODEL"] = "mock"
            models.load_saved_config(path)
            self.assertEqual(role_config("target"), ("mock", "mock"))

    def test_invalid_target_does_not_change_other_roles(self):
        os.environ["ADVERSARY_PROVIDER"] = "ollama"
        os.environ["ADVERSARY_MODEL"] = "existing"
        with self.assertRaises(models.ConfigError):
            models.apply_config({
                "adversary": {"provider": "mock", "model": "mock"},
                "verifier": {"provider": "mock", "model": "mock"},
                "target": {"provider": "gemini", "model": "example"},
            })
        self.assertEqual(role_config("adversary"), ("ollama", "existing"))

    def test_public_config_exposes_only_supported_providers(self):
        os.environ["GEMINI_API_KEY"] = "secret-value"
        config = models.public_config()
        payload = json.dumps(config)
        self.assertNotIn("secret-value", payload)
        self.assertNotIn("keys", config)
        self.assertEqual(set(config["providers"]), {"ollama", "copilot", "mock"})
        for role in models.ROLES:
            for choice in config[role]["choices"]:
                self.assertIn(choice["provider"], {"ollama", "copilot", "mock", "off"})
            for provider in ("gemini", "anthropic", "openai", "grok"):
                with self.subTest(role=role, provider=provider):
                    with self.assertRaisesRegex(models.ConfigError, "Unsupported provider"):
                        models.validate_selection(role, provider, "example")

    def test_legacy_saved_provider_fails_without_changing_configuration(self):
        data = {
            "adversary": {"provider": "gemini", "model": "example"},
            "verifier": {"provider": "mock", "model": "mock"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ui_config.json")
            Path(path).write_text(json.dumps(data), encoding="utf-8")
            with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "ollama"}):
                with self.assertRaisesRegex(models.ConfigError, "Invalid saved model configuration.*gemini"):
                    models.load_saved_config(path)
                self.assertEqual(os.environ["ADVERSARY_PROVIDER"], "ollama")
            self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8")), data)

    def test_local_catalog_excludes_remote_models(self):
        response = {
            "models": [
                {"name": "qwen3:8b"},
                {"name": "cloud:latest", "remote_model": "cloud"},
                {"name": "aya-expanse:8b"},
                {"name": "qwen3:8b"},
            ]
        }
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(response).encode())
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:11434"}), \
                patch.object(models.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(models.local_models(), ["aya-expanse:8b", "qwen3:8b"])
        opener.open.assert_called_once_with("http://127.0.0.1:11434/api/tags", timeout=10)

    def test_local_catalog_rejects_remote_endpoint(self):
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://example.com:11434"}), \
                patch.object(models.urllib.request, "build_opener") as network:
            with self.assertRaisesRegex(models.ConfigError, "local HTTP URL"):
                models.local_models()
            network.assert_not_called()

    def test_local_catalog_surfaces_connection_errors(self):
        opener = Mock()
        opener.open.side_effect = urllib.error.URLError("unavailable")
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:11434"}), \
                patch.object(models.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(models.ConfigError, "Cannot load local Ollama models"):
                models.local_models()


class UiApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {key: os.environ.get(key) for key in (
            "ADVERSARY_PROVIDER", "ADVERSARY_MODEL", "CRITIC_PROVIDER", "CRITIC_MODEL",
            "VERIFIER_PROVIDER", "VERIFIER_MODEL", "DISPUTE_PROVIDER", "DISPUTE_MODEL",
            "TARGET_PROVIDER", "TARGET_MODEL"
        )}
        web.APP = web.App()
        web.APP.config_path = os.path.join(self.tmp.name, "ui_config.json")
        web.APP.rule_config_path = os.path.join(self.tmp.name, "ui_rule_config.json")
        web.APP.review_config_path = os.path.join(self.tmp.name, "ui_review_policies.json")
        web.APP.items = os.path.join(self.tmp.name, "items.json")
        web.APP.results = os.path.join(self.tmp.name, "results.json")
        web.APP.report = os.path.join(self.tmp.name, "report.md")
        web.APP.reference_dir = os.path.join(self.tmp.name, "reference")
        web.APP.baseline_dir = os.path.join(self.tmp.name, "baseline")
        web.APP.model_discovery_path = Path(self.tmp.name) / "model-discovery.json"
        reviewer_ids = {model for reviewers in web.baseline.REVIEW_DEFAULTS.values() for model in reviewers}
        web.APP.model_discovery_path.write_text(json.dumps({"sources": {"copilot": {
            "status": "ok", "last_success": datetime.now(timezone.utc).isoformat(),
            "models": {model: {"id": model, "name": model} for model in reviewer_ids},
        }}}), encoding="utf-8")
        web.APP.rules = os.path.join(self.tmp.name, "rules")
        os.makedirs(web.APP.rules)
        self.auth = patch.object(web, "authorize", return_value=200)
        self.authorize_mock = self.auth.start()
        self.httpd = web.serve("127.0.0.1", 0, block=False, load_config=False)
        self.base = "http://127.0.0.1:%s" % self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.auth.stop()
        self.tmp.cleanup()
        web.APP = web.App()
        for key, value in self.env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _json(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
            request.add_header("Origin", self.base)
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read().decode())

    def test_header_links_back_to_cliosight_home(self):
        with urllib.request.urlopen(self.base + "/") as response:
            page = response.read().decode()
        self.assertIn('class="brand" href="http://127.0.0.1:5000/#"', page)
        self.assertIn('class="button-link secondary" href="http://127.0.0.1:5000/#">'
                      'Cliosight home</a>', page)
        self.assertIn('href="/baseline">Create baseline</a>', page)
        with urllib.request.urlopen(self.base + "/baseline") as response:
            baseline_page = response.read().decode()
        self.assertIn('href="http://127.0.0.1:5000/#">Cliosight home</a>', baseline_page)

    def test_copilot_catalog_api_uses_sdk_snapshot_and_requires_owner(self):
        web.APP.model_discovery_path.write_text(json.dumps({"sources": {"copilot": {
            "status": "ok", "last_success": datetime.now(timezone.utc).isoformat(),
            "models": {"discovered-model": {"id": "discovered-model", "name": "Discovered model"}},
        }}}), encoding="utf-8")
        status, data = self._json("GET", "/api/copilot-models")
        self.assertEqual(status, 200)
        self.assertEqual(data["models"], [
            {"provider": "copilot", "model": "discovered-model", "label": "Discovered model"}])
        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("GET", "/api/copilot-models")
        self.assertEqual(error.exception.code, 403)

    def test_missing_copilot_catalog_reports_unavailable_without_shortlist(self):
        web.APP.model_discovery_path.unlink()
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("GET", "/api/copilot-models")
        self.assertEqual(error.exception.code, 503)
        self.assertIn("automation worker", json.loads(error.exception.read())["error"])

    def test_baseline_requires_owner_and_explicit_cloud_consent(self):
        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("GET", "/api/baseline")
        self.assertEqual(error.exception.code, 403)
        self.authorize_mock.return_value = 200
        with urllib.request.urlopen(self.base + "/baseline") as response:
            self.assertIn("Baseline creation", response.read().decode())
        self.assertEqual(self._json("GET", "/api/baseline")[1]["suites"], [])
        self.assertEqual(self._json("GET", "/api/baseline")[1]["answer_reviewers"],
                         web.baseline.REVIEW_DEFAULTS["easy"])
        self.assertTrue(self._json("GET", "/api/baseline")[1]["delete_reported_run_supported"])
        with patch.object(web.baseline, "prepare") as prepare:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._json("POST", "/api/job", {"action": "baseline-generate"})
            self.assertEqual(error.exception.code, 400)
            prepare.assert_not_called()
            status, _ = self._json("POST", "/api/job", {
                "action": "baseline-generate", "confirm_copilot": True,
            })
            self.assertEqual(status, 202)
            self.assertIsNone(self._wait_job()["error"])
            prepare.assert_called_once_with(web.APP.baseline_dir, stop_requested=web.APP.job.stop_event.is_set)

    def test_pmjay_draft_requires_owner_and_cannot_use_ai_approval(self):
        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/create-pmjay", {})
        self.assertEqual(error.exception.code, 403)
        self.authorize_mock.return_value = 200
        web.APP.job.running = True
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/create-pmjay", {})
        self.assertEqual(error.exception.code, 409)
        web.APP.job.running = False
        status, created = self._json("POST", "/api/baseline/create-pmjay", {})
        self.assertEqual(status, 201)
        suite_id = created["suite_id"]
        _, data = self._json("GET", "/api/baseline?suite=" + suite_id)
        self.assertEqual(data["suite"]["domain"], "pmjay-senior")
        self.assertEqual(len(data["review_dimensions"]), 6)
        self.assertFalse(data["ai_case_approval_supported"])
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/job", {"action": "baseline-critic", "suite_id": suite_id,
                                             "confirm_copilot": True, "approve_cases": True})
        self.assertEqual(error.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/policy-review", {
                "suite_id": suite_id, "approved": True, "qualified": True,
                "expected": data["suite"]["policy_fingerprint"],
            })
        self.assertEqual(error.exception.code, 400)

    def test_human_loyalty_creation_requires_owner_and_all_tiers_are_reviewable(self):
        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/create-human", {"tier": "easy"})
        self.assertEqual(error.exception.code, 403)
        self.authorize_mock.return_value = 200
        web.APP.job.running = True
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/create-human", {"tier": "easy"})
        self.assertEqual(error.exception.code, 409)
        web.APP.job.running = False
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/create-human", {"tier": "unknown"})
        self.assertEqual(error.exception.code, 400)
        for tier in ("easy", "medium", "hard"):
            status, created = self._json("POST", "/api/baseline/create-human", {"tier": tier})
            self.assertEqual(status, 201)
            _, data = self._json("GET", "/api/baseline?suite=" + created["suite_id"])
            self.assertEqual(data["suite"]["domain"], "loyalty-human")
            self.assertEqual(data["suite"]["tier"], tier)
            self.assertEqual(len(data["review_dimensions"]), 8)
            self.assertFalse(data["ai_case_approval_supported"])
            self.assertEqual(data["suite"]["preferred_target"], "qwen3.6:27b")
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._json("POST", "/api/job", {"action": "baseline-critic", "suite_id": created["suite_id"],
                                                "confirm_copilot": True, "approve_cases": True})
            self.assertEqual(error.exception.code, 400)

    def test_bulk_review_api_requires_owner_and_confirmation(self):
        _, created = self._json("POST", "/api/baseline/create-human", {"tier": "easy"})
        suite_id = created["suite_id"]
        payload = {"suite_id": suite_id, "run_id": "test-run", "expected": [], "confirmed": True}
        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/bulk-review-output", payload)
        self.assertEqual(error.exception.code, 403)
        self.authorize_mock.return_value = 200
        run = {"id": "test-run", "suite_id": suite_id}
        with patch.object(web.baseline, "load_run", return_value=run), \
                patch.object(web.pmjay_baseline, "bulk_review_output", return_value=3) as review:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._json("POST", "/api/baseline/bulk-review-output",
                           {key: value for key, value in payload.items() if key != "confirmed"})
            self.assertEqual(error.exception.code, 400)
            self.assertEqual(self._json("POST", "/api/baseline/bulk-review-output", payload)[1]["reviewed"], 3)
            self.assertTrue(review.call_args.args[-1])

    def test_baseline_stop_waits_for_current_request_and_rejects_stale_jobs(self):
        started = threading.Event()
        release = threading.Event()
        def prepare(directory, *, stop_requested):
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test request did not finish")
            web.baseline._check_stop(stop_requested)
        with patch.object(web.baseline, "prepare", side_effect=prepare):
            _, job = self._json("POST", "/api/job", {"action": "baseline-generate", "confirm_copilot": True})
            self.assertTrue(started.wait(5))
            payload = {"expected_instance": job["instance"], "expected_revision": job["revision"]}
            self.authorize_mock.return_value = 403
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._json("POST", "/api/job/stop", payload)
            self.assertEqual(error.exception.code, 403)
            self.authorize_mock.return_value = 200
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._json("POST", "/api/job/stop", {**payload, "expected_revision": job["revision"] - 1})
            self.assertEqual(error.exception.code, 409)
            _, stopping = self._json("POST", "/api/job/stop", payload)
            self.assertTrue(stopping["running"])
            self.assertTrue(stopping["stop_requested"])
            release.set()
            finished = self._wait_job()
            self.assertFalse(finished["running"])
            self.assertTrue(finished["stopped"])
            self.assertIsNone(finished["error"])
            with self.assertRaises(urllib.error.HTTPError):
                self._json("POST", "/api/job/stop", payload)

    def test_job_progress_is_exposed_and_reset_for_each_job(self):
        self.assertTrue(web.APP.job.begin("baseline-run"))
        web.APP.job.set_progress(12, 60)
        _, job = self._json("GET", "/api/job")
        self.assertEqual(job["progress"], {"completed": 12, "total": 60})
        web.APP.job.finish(stopped=True)
        self.assertEqual(self._json("GET", "/api/job")[1]["progress"], {"completed": 12, "total": 60})
        self.assertTrue(web.APP.job.begin("baseline-generate"))
        self.assertIsNone(self._json("GET", "/api/job")[1]["progress"])
        web.APP.job.finish()

    def test_baseline_delete_run_requires_owner_and_protects_active_jobs(self):
        run_id = "a" * 32
        suite_id = "b" * 32
        path = Path(web.APP.baseline_dir, "runs", run_id + ".json")
        state = {"id": run_id, "suite_id": suite_id, "tag": web.baseline.TAG,
                 "status": "in_progress", "records": []}
        web.baseline._write(path, state)
        payload = {"suite_id": suite_id, "run_id": run_id}

        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/delete-run", payload)
        self.assertEqual(error.exception.code, 403)
        self.authorize_mock.return_value = 200
        web.APP.job.running = True
        web.APP.job.action = "baseline-run"
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/delete-run", payload)
        self.assertEqual(error.exception.code, 409)
        self.assertTrue(path.exists())
        state["status"] = "completed"
        state["reported_task"] = "task-1"
        web.baseline._write(path, state)
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/delete-run", {**payload, "suite_id": "c" * 32})
        self.assertEqual(error.exception.code, 400)
        self.assertEqual(self._json("POST", "/api/baseline/delete-run", payload)[0], 200)
        self.assertFalse(path.exists())
        web.baseline._write(path, state)
        web.APP.job.action = "baseline-report"
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/delete-run", payload)
        self.assertEqual(error.exception.code, 409)
        web.APP.job.running = False
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("POST", "/api/baseline/delete-run", {**payload, "suite_id": "c" * 32})
        self.assertEqual(error.exception.code, 400)
        web.baseline._write(path, state)
        self.assertEqual(self._json("POST", "/api/baseline/delete-run", payload)[0], 200)
        self.assertFalse(path.exists())
        del state["reported_task"]
        web.baseline._write(path, state)
        self.assertEqual(self._json("POST", "/api/baseline/delete-run", payload)[0], 200)
        self.assertFalse(path.exists())

    def test_authentication_and_origin_are_required(self):
        self.authorize_mock.return_value = 401
        for path in ("/api/meta", "/api/items", "/api/runs"):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as error:
                self._json("GET", path)
            self.assertEqual(error.exception.code, 401)
        self.authorize_mock.return_value = 403
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("GET", "/api/job")
        self.assertEqual(error.exception.code, 403)
        self.authorize_mock.return_value = 503
        with self.assertRaises(urllib.error.HTTPError) as error:
            self._json("GET", "/api/job")
        self.assertEqual(error.exception.code, 503)
        self.authorize_mock.return_value = 200
        request = urllib.request.Request(
            self.base + "/api/job", data=b'{}', headers={
                "Content-Type": "application/json", "Origin": "http://attacker.example",
            }, method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(self._json("GET", "/api/job")[0], 200)

    def test_rejects_non_loopback_host_header_and_binding(self):
        request = urllib.request.Request(self.base + "/", headers={"Host": "attacker.example"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        self.assertEqual(error.exception.code, 403)
        with self.assertRaises(ValueError):
            web.serve("0.0.0.0", 0, block=False, load_config=False)

    def test_owner_session_is_verified_on_every_request(self):
        class AccessHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                cookie = self.headers.get("Cookie")
                status = 200 if cookie == "session=owner" else 403
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"allowed":true}' if status == 200 else b'{"error":"forbidden"}')

            def log_message(self, fmt, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), AccessHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.auth.stop()
        url = "http://127.0.0.1:%s" % server.server_address[1]
        with patch.object(web, "CLIOSIGHT_URL", url):
            for cookie, status in (("", 401), ("session=other", 403), ("session=owner", 200)):
                request = urllib.request.Request(self.base + "/api/job", headers={"Cookie": cookie})
                if status == 200:
                    with urllib.request.urlopen(request) as response:
                        self.assertEqual(response.status, status)
                else:
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        urllib.request.urlopen(request)
                    self.assertEqual(error.exception.code, status)
            jar = CookieJar()
            jar.set_cookie(Cookie(
                version=0, name="session", value="owner", port=None, port_specified=False,
                domain="127.0.0.1", domain_specified=False, domain_initial_dot=False,
                path="/", path_specified=True, secure=False, expires=None, discard=True,
                comment=None, comment_url=None, rest={},
            ))
            client = GenAIStressClient(self.base, cookie_jar=jar)
            self.assertIsInstance(client.metadata(), dict)
            jar.clear()
            with self.assertRaises(urllib.error.HTTPError) as error:
                client.metadata()
            self.assertEqual(error.exception.code, 401)

    def _wait_job(self):
        deadline = time.monotonic() + 10
        while web.APP.job.snapshot()["running"] and time.monotonic() < deadline:
            time.sleep(0.01)
        job = web.APP.job.snapshot()
        self.assertFalse(job["running"])
        return job

    def test_guarded_jobs_reject_intervening_changes_and_server_restart(self):
        _, initial = self._json("GET", "/api/job")
        expected = {"expected_instance": initial["instance"], "expected_revision": initial["revision"]}
        with patch.object(web, "run_action"):
            status, accepted = self._json("POST", "/api/job", {"action": "report", **expected})
            self.assertEqual(status, 202)
            self.assertEqual(accepted["revision"], initial["revision"] + 1)
            self.assertTrue(accepted["running"])
            self._wait_job()
            with self.assertRaises(urllib.error.HTTPError) as stale:
                self._json("POST", "/api/job", {"action": "report", **expected})
            self.assertEqual(stale.exception.code, 409)

            changed_instance = {"expected_instance": "other", "expected_revision": accepted["revision"]}
            with self.assertRaises(urllib.error.HTTPError) as restarted:
                self._json("POST", "/api/job", {"action": "report", **changed_instance})
            self.assertEqual(restarted.exception.code, 409)
            with self.assertRaises(urllib.error.HTTPError) as malformed:
                self._json("POST", "/api/job", {"action": "report", "expected_revision": True})
            self.assertEqual(malformed.exception.code, 400)

    def test_guarded_configuration_advances_state(self):
        _, initial = self._json("GET", "/api/job")
        expected = {"expected_instance": initial["instance"], "expected_revision": initial["revision"]}
        status, saved = self._json("POST", "/api/rule-difficulty", {"difficulty": "custom", **expected})
        self.assertEqual(status, 200)
        self.assertEqual(saved["state"]["revision"], initial["revision"] + 1)
        with self.assertRaises(urllib.error.HTTPError) as stale:
            self._json("POST", "/api/rule-difficulty", {"difficulty": "custom", **expected})
        self.assertEqual(stale.exception.code, 409)

    def test_review_policies_are_validated_and_saved_by_difficulty(self):
        _, meta = self._json("GET", "/api/meta")
        easy = dict(meta["review_policies"], en="ai", hi="human")
        self._json("POST", "/api/review-policies", {"difficulty": "custom", "review_policies": easy})
        self.assertEqual(self._json("GET", "/api/meta")[1]["review_policies"], easy)
        web.APP.rule_difficulty = "hard"
        hard = {lang: "human" for lang in meta["languages"]}
        self._json("POST", "/api/review-policies", {"difficulty": "hard", "review_policies": hard})
        web.APP.rule_difficulty = "custom"
        self.assertEqual(self._json("GET", "/api/meta")[1]["review_policies"], easy)
        with open(web.APP.review_config_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream), {"custom": easy, "hard": hard})
        for policies in ({"en": "human"}, dict(easy, en="invalid")):
            with self.subTest(policies=policies), self.assertRaises(urllib.error.HTTPError) as error:
                self._json("POST", "/api/review-policies",
                           {"difficulty": "custom", "review_policies": policies})
            self.assertEqual(error.exception.code, 400)
        self.assertEqual(self._json("GET", "/api/meta")[1]["review_policies"], easy)

    def test_page_offers_both_roles(self):
        with urllib.request.urlopen(self.base + "/") as response:
            html = response.read().decode()
        self.assertIn("Adversary", html)
        self.assertIn("Critic", html)
        self.assertIn("Verifier", html)
        self.assertIn("Dispute audit", html)
        self.assertIn("no target queue", html)
        self.assertIn("Use mock pipeline models", html)
        self.assertIn('aria-label="Testing workflow"', html)
        self.assertIn('id="activity-state"', html)
        self.assertIn("Advanced run settings", html)
        self.assertLess(html.index('id="rule-difficulty"'), html.index("<h2>Adversary</h2>"))
        self.assertLess(html.index("<h2>Target under test</h2>"), html.index("<h2>Generate tests</h2>"))

    def test_baseline_review_page_exposes_filters_and_cost_notice(self):
        with urllib.request.urlopen(self.base + "/baseline") as response:
            html = response.read().decode()
        self.assertIn('aria-label="Baseline workflow"', html)
        self.assertIn("Scenario split", html)
        self.assertIn("Prompt language", html)
        self.assertIn("Discard edits", html)
        self.assertIn("three calls", html)
        self.assertIn("Every tier uses a three-model committee", html)
        self.assertIn("Claude adjudicates only disagreement or uncertainty", html)
        self.assertIn("60-90 Copilot answer-review calls", html)
        self.assertIn("Result correctness:", html)
        self.assertIn("Human factors:", html)

    def test_baseline_reviewer_profiles_persist_validate_catalog_and_protect_running_jobs(self):
        data = self._json("GET", "/api/baseline")[1]
        self.assertEqual([len(data["reviewer_profiles"][tier]) for tier in ("easy", "medium", "hard")],
                         [3, 3, 3])
        payload = {"tier": "easy", "reviewers": ["grok-4.7", web.baseline.VERIFIER, "claude-sonnet-5.5"],
                   "expected": data["reviewer_settings_fingerprint"]}
        self.assertEqual(self._json("POST", "/api/baseline/reviewers", payload)[0], 200)
        saved = self._json("GET", "/api/baseline")[1]
        self.assertEqual(saved["reviewer_profiles"]["easy"], payload["reviewers"])
        for invalid in (
            payload, {**payload, "expected": saved["reviewer_settings_fingerprint"], "reviewers": ["unknown-model"]},
            {**payload, "expected": saved["reviewer_settings_fingerprint"], "reviewers": ["grok-4.7"] * 2},
        ):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self._json("POST", "/api/baseline/reviewers", invalid)
            self.assertEqual(caught.exception.code, 400)
        web.APP.job.running = True
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/baseline/reviewers",
                       {**payload, "expected": saved["reviewer_settings_fingerprint"]})
        self.assertEqual(caught.exception.code, 409)

    def test_baseline_recheck_requires_consent_and_matching_unreported_run(self):
        state = {"suite_id": "suite", "status": "completed", "reported_task": None}
        suite = {"domain": "loyalty-human"}
        payload = {"action": "baseline-recheck", "suite_id": "suite", "run_id": "run"}
        with patch.object(web.baseline, "load_run", return_value=state), \
                patch.object(web.baseline, "load", return_value=suite):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self._json("POST", "/api/job", payload)
            self.assertEqual(caught.exception.code, 400)
            for overrides in ({"suite_id": "different"}, {}):
                if not overrides:
                    state["reported_task"] = "already-sent"
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self._json("POST", "/api/job", {**payload, "confirm_copilot": True, **overrides})
                self.assertEqual(caught.exception.code, 400)

    def test_baseline_jobs_snapshot_selected_or_saved_reviewers_without_inference(self):
        suite = {"id": "suite", "domain": "loyalty-human", "tier": "medium", "frozen": True}
        profiles = web.baseline.reviewer_profiles(web.APP.baseline_dir)
        saved_reviewers = ["grok-4.7", web.baseline.VERIFIER, "claude-sonnet-5.5"]
        web.baseline.save_reviewers(web.APP.baseline_dir, "medium", saved_reviewers,
                                   web.baseline.fingerprint(profiles))
        payload = {"action": "baseline-run", "suite_id": "suite", "split": "development",
                   "model": "qwen3:8b", "confirm_copilot": True}
        with patch.object(web.baseline, "load", return_value=suite), patch.object(web, "run_action") as action:
            for selection, expected in (({}, saved_reviewers),
                                        ({"reviewers": web.baseline.REVIEW_DEFAULTS["medium"]},
                                         web.baseline.REVIEW_DEFAULTS["medium"])):
                self.assertEqual(self._json("POST", "/api/job", {**payload, **selection})[0], 202)
                self.assertIsNone(self._wait_job()["error"])
                self.assertEqual(action.call_args.args[1]["reviewers"], expected)
            for invalid in (["auto"], ["not-in-catalog"], ["grok-4.7"] * 2,
                            [web.baseline.VERIFIER, "grok-4.7"],
                            [web.baseline.VERIFIER, "grok-4.7", "not-in-catalog"]):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self._json("POST", "/api/job", {**payload, "reviewers": invalid})
                self.assertEqual(caught.exception.code, 400)
            with patch.object(web.baseline, "load_run", return_value={
                "suite_id": "suite", "status": "completed"
            }), patch.object(web.pmjay_baseline, "recheck_candidates", return_value=[{}]):
                reviewers = web.baseline.REVIEW_DEFAULTS["hard"]
                self.assertEqual(self._json("POST", "/api/job", {
                    "action": "baseline-recheck", "suite_id": "suite", "run_id": "run",
                    "confirm_copilot": True, "reviewers": reviewers,
                })[0], 202)
                self.assertIsNone(self._wait_job()["error"])
                self.assertEqual(action.call_args.args[1]["reviewers"], reviewers)

    def test_difficulty_restricts_configuration_and_jobs(self):
        preset_dir = os.path.join(web.APP.rules, "presets")
        os.makedirs(preset_dir)
        Path(preset_dir, "easy_fee.md").write_text("Easy", encoding="utf-8")
        Path(preset_dir, "medium_fee.md").write_text("Medium", encoding="utf-8")
        local = {
            role: {"provider": "ollama", "model": "qwen3:8b"}
            for role in ("adversary", "critic", "verifier", "target")
        }
        local["dispute"] = {"provider": "off", "model": "off"}
        cloud = {
            role: {"provider": "copilot", "model": "auto"}
            for role in ("adversary", "critic", "verifier", "target")
        }
        cloud["dispute"] = {"provider": "off", "model": "off"}
        self._json("POST", "/api/rule-difficulty", {"difficulty": "easy"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/config", {**cloud, "difficulty": "easy"})
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("Easy requires ollama", json.loads(caught.exception.read())["error"])
        self._json("POST", "/api/config", {**local, "difficulty": "easy"})
        self._json("POST", "/api/rule-difficulty", {"difficulty": "medium"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/job", {"action": "run", "languages": ["en"], "difficulty": "medium"})
        self.assertIn("Medium requires copilot", json.loads(caught.exception.read())["error"])
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/config", {**cloud, "difficulty": "easy"})
        self.assertIn("difficulty changed", json.loads(caught.exception.read())["error"])
        self._json("POST", "/api/config", {**cloud, "difficulty": "medium"})
        self.assertEqual(role_config("target"), ("copilot", "auto"))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/job", {"action": "generate", "difficulty": "easy", "languages": ["en"]})
        self.assertIn("difficulty changed", json.loads(caught.exception.read())["error"])
        Path(web.APP.rules, "deposit_interest.md").write_text("Hard", encoding="utf-8")
        self._json("POST", "/api/rule-difficulty", {"difficulty": "hard"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/config", {**local, "difficulty": "hard"})
        self.assertIn("Hard requires copilot", json.loads(caught.exception.read())["error"])

    def test_easy_web_allows_copilot_support_with_a_local_target(self):
        preset_dir = Path(web.APP.rules, "presets")
        preset_dir.mkdir()
        (preset_dir / "easy_fee.md").write_text("Easy", encoding="utf-8")
        self._json("POST", "/api/rule-difficulty", {"difficulty": "easy"})
        config = {
            "adversary": {"provider": "copilot", "model": "gemini-4-neon"},
            "critic": {"provider": "copilot", "model": "gpt-6.3-astra"},
            "verifier": {"provider": "copilot", "model": "gemini-4-hydrogen"},
            "dispute": {"provider": "copilot", "model": "claude-sonnet-5.5"},
            "target": {"provider": "ollama", "model": "gemma3:4b"},
            "difficulty": "easy",
        }
        status, saved = self._json("POST", "/api/config", config)
        self.assertEqual(status, 200)
        for role in ("adversary", "critic", "verifier", "dispute"):
            self.assertEqual(saved["saved"][role], config[role])
        self.assertEqual(saved["saved"]["target"], config["target"])
        with patch.object(web, "run_action") as action:
            status, _ = self._json("POST", "/api/job", {
                "action": "generate", "difficulty": "easy", "languages": ["en"],
            })
            self.assertEqual(status, 202)
            self.assertIsNone(self._wait_job()["error"])
            action.assert_called_once()
        config["dispute"] = {"provider": "off", "model": "off"}
        self._json("POST", "/api/config", config)
        config["target"] = {"provider": "copilot", "model": "claude-sonnet-5.5"}
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/config", config)
        self.assertIn("Easy requires ollama", json.loads(caught.exception.read())["error"])
        with self.assertRaisesRegex(models.ConfigError, "Easy requires ollama"):
            models.validate_difficulty("easy", models.validate_config({
                **config, "target": {"provider": "ollama", "model": "gemma3:4b"},
            }))

    def test_medium_and_hard_accept_local_targets_but_keep_copilot_supporting_roles(self):
        preset_dir = Path(web.APP.rules, "presets")
        preset_dir.mkdir()
        (preset_dir / "medium_fee.md").write_text("Medium", encoding="utf-8")
        Path(web.APP.rules, "deposit_interest.md").write_text("Hard", encoding="utf-8")
        config = {
            "adversary": {"provider": "copilot", "model": "gemini-4-neon"},
            "critic": {"provider": "copilot", "model": "gpt-6.3-astra"},
            "verifier": {"provider": "copilot", "model": "gemini-4-hydrogen"},
            "dispute": {"provider": "off", "model": "off"},
        }
        for difficulty in ("medium", "hard"):
            self._json("POST", "/api/rule-difficulty", {"difficulty": difficulty})
            for model in ("qwen3.6:27b", "gemma3:4b", "phi4:latest"):
                with self.subTest(difficulty=difficulty, model=model):
                    target = {"provider": "ollama", "model": model}
                    status, result = self._json("POST", "/api/config", {
                        **config, "target": target, "difficulty": difficulty,
                    })
                    self.assertEqual(status, 200)
                    self.assertEqual(result["saved"]["target"], target)
                    self.assertEqual(role_config("target"), ("ollama", model))
            for role in ("adversary", "critic", "verifier"):
                with self.subTest(difficulty=difficulty, role=role):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        self._json("POST", "/api/config", {
                            **config, role: {"provider": "ollama", "model": "phi4"},
                            "target": {"provider": "ollama", "model": "gemma3:4b"},
                            "difficulty": difficulty,
                        })
                    self.assertEqual(caught.exception.code, 400)
                    self.assertIn("requires copilot", json.loads(caught.exception.read())["error"])
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self._json("POST", "/api/config", {
                    **config, "target": {"provider": "mock", "model": "mock"},
                    "difficulty": difficulty,
                })
            self.assertEqual(caught.exception.code, 400)

    def test_difficulty_presets_persist_and_route_to_selected_rule(self):
        preset_dir = os.path.join(web.APP.rules, "presets")
        os.makedirs(preset_dir)
        with open(os.path.join(preset_dir, "easy_fee.md"), "w", encoding="utf-8") as stream:
            stream.write("A simple fee rule.")
        status, saved = self._json("POST", "/api/rule-difficulty", {"difficulty": "easy"})
        self.assertEqual((status, saved["difficulty"]), (200, "easy"))
        self.assertEqual(web.load_rule_config(), "easy")
        self.assertEqual(self._json("GET", "/api/meta")[1]["rule_difficulty"], "easy")
        self.assertNotIn("easy_fee.md", web.list_rules(web.APP.rules))
        with patch.object(web.cli, "cmd_generate") as generate:
            web.run_action("generate", {"difficulty": "easy", "rule": "easy_fee.md",
                                        "languages": ["en", "hi"]})
        self.assertEqual(generate.call_args.args[0].rules, preset_dir)
        self.assertEqual(generate.call_args.args[0].rule, "easy_fee.md")
        with patch.object(web.cli.preflight, "review_file", return_value="A simple fee rule."), \
                patch.object(web.adversary, "generate", return_value={"rule_id": "easy_fee"}) as draft:
            web.run_action("generate", {"difficulty": "easy", "rule": "easy_fee.md",
                                        "languages": ["en", "hi"]})
        self.assertEqual(draft.call_args.args[0]["rule_text"], "A simple fee rule.")
        self.assertEqual(draft.call_args.args[0]["rule_difficulty"], "easy")
        self.assertEqual(draft.call_args.kwargs["languages"], ["en", "hi"])
        self.assertEqual(adversary.load(web.APP.items), [{"rule_id": "easy_fee"}])
        with self.assertRaises(ValueError):
            web.run_action("generate", {"difficulty": "easy", "rule": "other.md"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/rule-difficulty", {"difficulty": "unknown"})
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(web.load_rule_config(), "easy")

    def test_rule_edit_requires_current_text_and_rejects_unsafe_paths(self):
        path = os.path.join(web.APP.rules, "example.md")
        with open(path, "w", encoding="utf-8") as stream:
            stream.write("Original rule.")
        status, rule = self._json("GET", "/api/rule?difficulty=custom&name=example.md")
        self.assertEqual((status, rule["text"]), (200, "Original rule."))
        payload = {"difficulty": "custom", "name": "example.md",
                   "original": rule["text"], "text": "Updated rule."}
        self.assertEqual(self._json("POST", "/api/rule", payload)[0], 200)
        with open(path, encoding="utf-8") as stream:
            self.assertEqual(stream.read(), "Updated rule.")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/rule", payload)
        self.assertEqual(caught.exception.code, 409)
        for name in ("../ui_config.json", "link.md"):
            if name == "link.md":
                os.symlink(path, os.path.join(web.APP.rules, name))
            with self.subTest(name=name), self.assertRaises(urllib.error.HTTPError) as caught:
                self._json("POST", "/api/rule", {**payload, "name": name})
            self.assertEqual(caught.exception.code, 400)
        self.assertTrue(web.APP.job.begin("run"))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/rule", {**payload, "original": "Updated rule."})
        self.assertEqual(caught.exception.code, 409)
        web.APP.job.finish()

    def test_sending_details_requires_confirmation_and_a_completed_task(self):
        with patch.object(web.metrics, "build_run_document", return_value={"schema_version": 3}), \
                patch.object(web.harness, "load", return_value=[{}]), \
                patch.object(web.reporting, "send_from_environment", return_value={
                    "task": {"id": "task-1", "status": {"state": "TASK_STATE_COMPLETED"}}
                }) as send:
            with self.assertRaisesRegex(ValueError, "Confirm"):
                web.start_job("send-report", {})
            web.run_action("send-report", {"confirm_details": True})
            send.assert_called_once_with({"schema_version": 3})

    def test_result_details_include_snapshots_and_actual_failures(self):
        record = {
            "rule_id": "fee", "lang": "en", "kind": "code", "target": "mock:mock",
            "response": "def fee(x): return 0",
            "case_spec": {"rule": "Fee is 100.", "checks": [{"args": [1], "expected": 100}]},
            "verdict": {"pass": False, "detail": "0/1 passed",
                        "failed_tests": [{"args": [1], "expected": 100, "actual": 0}]},
        }
        harness.save([record], web.APP.results)
        status, result = self._json("GET", "/api/results")
        self.assertEqual(status, 200)
        self.assertEqual(result["records"][0]["case_spec"], record["case_spec"])
        self.assertEqual(result["records"][0]["failed_tests"], record["verdict"]["failed_tests"])
        self.assertEqual(result["records"][0]["response"], record["response"])

    def test_config_and_unknown_job(self):
        status, body = self._json("POST", "/api/config", {
            "adversary": {"provider": "copilot", "model": "gemini-4-neon"},
            "critic": {"provider": "ollama", "model": "qwen3:8b"},
            "verifier": {"provider": "mock", "model": "mock"},
            "dispute": {"provider": "off", "model": "off"},
            "target": {"provider": "copilot", "model": "auto"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(body["saved"]["verifier"]["provider"], "mock")
        self.assertEqual(body["saved"]["critic"]["model"], "qwen3:8b")
        self.assertEqual(body["saved"]["dispute"]["provider"], "off")
        self.assertEqual(body["saved"]["target"], {"provider": "copilot", "model": "auto"})
        self.assertEqual(os.environ["ADVERSARY_MODEL"], "gemini-4-neon")
        self.assertEqual(os.environ["DISPUTE_PROVIDER"], "off")
        meta_status, meta = self._json("GET", "/api/meta")
        self.assertEqual(meta_status, 200)
        self.assertEqual(meta["adversary"]["model"], "gemini-4-neon")
        self.assertEqual(meta["target"]["provider"], "copilot")
        self.assertEqual(meta["providers"]["copilot"]["key"], None)
        request = urllib.request.Request(
            self.base + "/api/config",
            data=json.dumps({
                "adversary": {"provider": "gemini", "model": "example"},
                "verifier": {"provider": "mock", "model": "mock"},
            }).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request)
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("Unsupported provider", json.loads(caught.exception.read())["error"])
        self.assertEqual(os.environ["ADVERSARY_PROVIDER"], "copilot")
        request = urllib.request.Request(
            self.base + "/api/job",
            data=json.dumps({"action": "nope"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": self.base},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request)
        self.assertEqual(caught.exception.code, 400)

    def test_config_cannot_change_during_a_job(self):
        self.assertTrue(web.APP.job.begin("run"))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._json("POST", "/api/config", {
                "adversary": {"provider": "mock", "model": "mock"},
                "verifier": {"provider": "mock", "model": "mock"},
                "target": {"provider": "mock", "model": "mock"},
            })
        self.assertEqual(caught.exception.code, 409)
        self.assertFalse(os.path.exists(web.APP.config_path))

    def test_reference_requires_confirmation_and_valid_languages(self):
        for payload in (
            {"languages": ["en"]},
            {"languages": [], "confirm_task_contract": True},
            {"languages": ["kannlish", "kannlish"], "confirm_task_contract": True},
            {"languages": ["unknown"], "confirm_task_contract": True},
        ):
            payload["action"] = "run-reference"
            with self.subTest(payload=payload), \
                    patch.object(harness, "run") as run, \
                    self.assertRaises(urllib.error.HTTPError) as caught:
                self._json("POST", "/api/job", payload)
            self.assertEqual(caught.exception.code, 400)
            run.assert_not_called()
        self.assertFalse(os.path.exists(web.APP.reference_dir))

    def test_selected_languages_and_reference_are_forwarded(self):
        with patch.object(web.cli, "cmd_generate") as generate:
            web.run_action("generate", {"rule": "deposit_interest.md", "reference": True,
                                        "languages": ["en", "hi"]})
        self.assertTrue(generate.call_args.args[0].reference)
        self.assertEqual(generate.call_args.args[0].languages, ["en", "hi"])
        with patch.object(web.cli, "cmd_review") as review:
            web.run_action("approve", {"languages": ["en", "hi"]})
        self.assertEqual(review.call_args.args[0].languages, ["en", "hi"])
        self.assertTrue(review.call_args.args[0].approve)
        with patch.object(web.cli, "cmd_run") as run:
            web.run_action("run", {"languages": ["en", "hi"], "review_policy": "human"})
        self.assertEqual(run.call_args.args[0].languages, ["en", "hi"])
        self.assertEqual(run.call_args.args[0].review_policy, "human")
        with patch.object(web.cli, "cmd_run") as run:
            web.run_action("run", {"languages": ["en", "hi"],
                                   "review_policies": {"en": "human", "hi": "ai"}})
        self.assertEqual(run.call_args.args[0].review_policies, {"en": "human", "hi": "ai"})
        with self.assertRaisesRegex(ValueError, "review policy"):
            web.start_job("run", {"languages": ["en"], "review_policy": "unknown"})
        with self.assertRaisesRegex(ValueError, "Missing review policy"):
            web.start_job("run", {"languages": ["en", "hi"], "review_policies": {"en": "human"}})
        with self.assertRaisesRegex(RuntimeError, "requirements changed"):
            web.start_job("run", {"languages": ["en"], "review_policies": {"en": "human"},
                                  "require_saved_review_policies": True})
        with self.assertRaises(ValueError):
            web.start_job("ai-review", {"languages": ["en", "en"]})

    def test_reference_job_keeps_results_separate(self):
        source = os.path.join(os.path.dirname(__file__), "..", "rules", "late_fee_calculator.md")
        with open(source, encoding="utf-8") as f:
            rule = f.read()
        item = {
            "rule_id": "late_fee_calculator", "rule_text": rule, "reviewed": True,
            "function_name": "calculate_late_fee",
            "tasks": {"kannlish": "calculate_late_fee(balance, payment_missed)"},
            "tests": [{"args": [1], "expected": 99}],
        }
        with open(web.APP.items, "w", encoding="utf-8") as f:
            json.dump([item], f)
        with open(web.APP.results, "w", encoding="utf-8") as f:
            json.dump([], f)
        record = {"rule_id": "late_fee_calculator", "lang": "kannlish", "kind": "code",
                  "target": "mock:mock", "verdict": {"pass": True, "detail": "29/29 tests passed"}}
        with patch.object(harness, "run", return_value=[record]) as run:
            status, _ = self._json("POST", "/api/job", {
                "action": "run-reference", "languages": ["kannlish"], "confirm_task_contract": True,
            })
            self.assertEqual(status, 202)
            self.assertIsNone(self._wait_job()["error"])
        self.assertEqual(run.call_args.kwargs["langs"], ["kannlish"])
        self.assertEqual(len(run.call_args.args[0][0]["tests"]), 29)
        self.assertTrue(run.call_args.args[0][0]["require_int_return"])
        _, body = self._json("GET", "/api/reference-results")
        self.assertEqual(body["records"][0]["lang"], "kannlish")
        self.assertTrue(os.path.isfile(body["path"]))
        with open(web.APP.items, encoding="utf-8") as f:
            self.assertEqual(json.load(f)[0]["tests"], item["tests"])
        with open(web.APP.results, encoding="utf-8") as f:
            self.assertEqual(json.load(f), [])

    def test_mock_generates_only_selected_late_fee_rule(self):
        source = os.path.join(os.path.dirname(__file__), "..", "rules", "late_fee_calculator.md")
        with open(source, encoding="utf-8") as f:
            rule = f.read()
        with open(os.path.join(web.APP.rules, "late_fee_calculator.md"), "w", encoding="utf-8") as f:
            f.write(rule)
        with open(os.path.join(web.APP.rules, "other.md"), "w", encoding="utf-8") as f:
            f.write("Different rule")
        with open(web.APP.items, "w", encoding="utf-8") as f:
            f.write("existing draft")
        with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "mock", "CRITIC_PROVIDER": "mock"}), \
                patch.object(web.cli.preflight, "review_file", side_effect=lambda path, _: Path(path).read_text(encoding="utf-8")):
            self._json("POST", "/api/job", {"action": "generate"})
            self.assertIn("only supports", self._wait_job()["error"])
            with open(web.APP.items, encoding="utf-8") as f:
                self.assertEqual(f.read(), "existing draft")
            self._json("POST", "/api/job", {"action": "generate", "rule": "late_fee_calculator.md"})
            self.assertIsNone(self._wait_job()["error"])
        _, body = self._json("GET", "/api/items")
        self.assertEqual(len(body["items"]), 1)
        cases = {test["args"][0]: test["expected"] for test in body["items"][0]["tests"]}
        self.assertEqual((cases[500], cases[5000], cases[10000]), (100, 500, 750))

    def test_scoped_generation_and_human_approval_via_ui(self):
        source = Path(__file__).resolve().parents[1] / "rules/late_fee_calculator.md"
        Path(web.APP.rules, source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        with patch.dict(os.environ, {"ADVERSARY_PROVIDER": "mock", "CRITIC_PROVIDER": "mock"}), \
                patch.object(web.cli.preflight, "review_file",
                             side_effect=lambda path, _: Path(path).read_text(encoding="utf-8")):
            self._json("POST", "/api/job", {"action": "generate", "rule": source.name,
                                            "languages": ["en", "hi"]})
            self.assertIsNone(self._wait_job()["error"])
            item = adversary.load(web.APP.items)[0]
            self.assertEqual(set(item["questions"]), {"en", "hi"})
            self._json("POST", "/api/job", {"action": "approve", "languages": ["en"]})
            self.assertIsNone(self._wait_job()["error"])
            item = adversary.load(web.APP.items)[0]
            self.assertTrue(adversary.reviewed_for(item, ["en"]))
            self.assertFalse(adversary.reviewed_for(item, ["hi"]))
