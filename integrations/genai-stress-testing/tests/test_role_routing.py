import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cliosight import llm, models, role_routing, web


class RoutingTests(unittest.TestCase):
    def test_setting_persists_and_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "setting.json"
            self.assertTrue(role_routing.enabled(path))
            role_routing.save_enabled(path, False)
            self.assertFalse(role_routing.enabled(path))
            with self.assertRaises(ValueError):
                role_routing.save_enabled(path, "false")
            self.assertFalse(role_routing.enabled(path))

    def test_routing_requires_reviewed_exact_evidence_and_live_versions(self):
        context = {"role": "verifier", "domain": "banking", "business_rule": "rule-v1",
                   "language": "hi", "evaluation": "version-v1"}
        digest_a, digest_b = "a" * 64, "b" * 64
        cases = [{
            "id": str(index), "dimension": "mathematics", "split": "development",
            "reviewed_by": "reviewer",
            "outcomes": [
                {"provider": "ollama", "model": "a", "version": digest_a, "passed": True},
                {"provider": "ollama", "model": "b", "version": digest_b, "passed": False},
            ],
        } for index in range(30)]
        profile = {"context": context, "cases": cases, "required_dimensions": ["mathematics"],
                   "approved_by": "administrator"}
        catalog = Mock(return_value=[{"name": "a", "digest": digest_a},
                                    {"name": "b", "digest": digest_b}])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({"version": 1, "profiles": [profile]}), encoding="utf-8")
            off = role_routing.resolve([context], "ollama", "b", path, False, catalog)
            self.assertFalse(off["selected"])
            catalog.assert_not_called()
            result = role_routing.resolve([context], "ollama", "b", path, True, catalog)
            self.assertFalse(result["selected"])
            self.assertEqual(result["reason"], "Authenticated evidence approval is unavailable")
            catalog.assert_not_called()
            rejected = role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                            verify_approval=lambda _: False)
            self.assertFalse(rejected["selected"])
            catalog.assert_not_called()
            verify = lambda approved: approved == profile
            result = role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                          verify_approval=verify)
            self.assertEqual(result["selection"]["model"], "a")
            self.assertTrue(result["selected"])
            excluded = role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                            excluded=["a:latest"], verify_approval=verify)
            self.assertFalse(excluded["selected"])
            mismatch = role_routing.resolve([{**context, "language": "en"}],
                                            "ollama", "b", path, True, catalog)
            self.assertFalse(mismatch["selected"])
            catalog.return_value.append({"name": "target", "digest": "sha256:" + digest_a})
            same_weights = role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                                excluded=["target"], verify_approval=verify)
            self.assertFalse(same_weights["selected"])
            catalog.return_value[0]["digest"] = "c" * 64
            self.assertFalse(role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                                  verify_approval=verify)["selected"])

    def test_configured_latest_alias_and_conflicting_catalog_entries(self):
        context = {"role": "verifier", "domain": "banking", "business_rule": "rule-v1",
                   "language": "en", "evaluation": "version-v1"}
        digest_a, digest_b = "a" * 64, "b" * 64
        cases = [{
            "id": str(index), "dimension": "accuracy", "split": "development", "reviewed_by": "owner",
            "outcomes": [{"provider": "ollama", "model": "a", "version": digest_a, "passed": True},
                         {"provider": "ollama", "model": "b", "version": digest_b, "passed": False}],
        } for index in range(30)]
        profile = {"context": context, "cases": cases, "required_dimensions": ["accuracy"],
                   "approved_by": "owner"}
        catalog = Mock(return_value=[{"name": "a", "digest": digest_a},
                                    {"name": "b:latest", "digest": digest_b}])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({"version": 1, "profiles": [profile]}), encoding="utf-8")
            verify = lambda approved: approved == profile
            result = role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                          verify_approval=verify)
            self.assertEqual(result["selection"]["model"], "a")
            catalog.return_value.append({"name": "b", "digest": "c" * 64})
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                role_routing.resolve([context], "ollama", "b", path, True, catalog,
                                     verify_approval=verify)

    def test_web_run_freezes_verifier_and_leaves_target_unchanged(self):
        state = web.App()
        observed = []
        choice = {"selected": True, "reason": "reviewed evidence",
                  "selection": {"provider": "ollama", "model": "chosen", "version": "a" * 64}}
        environment = {
            "VERIFIER_PROVIDER": "ollama", "VERIFIER_MODEL": "original",
            "TARGET_PROVIDER": "ollama", "TARGET_MODEL": "target",
            "ADVERSARY_PROVIDER": "ollama", "ADVERSARY_MODEL": "adversary",
            "CRITIC_PROVIDER": "ollama", "CRITIC_MODEL": "critic",
            "DISPUTE_PROVIDER": "off", "DISPUTE_MODEL": "off",
        }

        class ImmediateThread:
            def __init__(self, target, args, **kwargs):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        def action(*args):
            observed.append((models.role_config("verifier"), models.role_config("target"),
                             os.environ.get("VERIFIER_MODEL_DIGEST")))

        route = Mock(return_value=choice)
        with patch.dict(os.environ, environment, clear=True), patch.object(web, "APP", state), \
                patch.object(web.adversary, "load", return_value=[{"rule_text": "rule"}]), \
                patch.object(web, "run_action", side_effect=action), \
                patch.object(web.threading, "Thread", ImmediateThread):
            web.start_job("run", {"languages": ["en"]}, route_verifier=route)
            self.assertEqual(models.role_config("verifier"), ("ollama", "original"))
            self.assertNotIn("VERIFIER_MODEL_DIGEST", os.environ)
        self.assertEqual(observed, [(("ollama", "chosen"), ("ollama", "target"), "a" * 64)])
        self.assertIn("target", route.call_args.args[0]["excluded"])
        self.assertEqual(route.call_args.args[0]["contexts"], [role_routing.verifier_context("rule", "en")])

    def test_pinned_verifier_version_is_checked_around_calls(self):
        environment = {"VERIFIER_PROVIDER": "ollama", "VERIFIER_MODEL": "chosen",
                       "VERIFIER_MODEL_DIGEST": "a" * 64}
        good = [{"name": "chosen", "digest": "a" * 64}]
        bad = [{"name": "chosen", "digest": "b" * 64}]
        complete = Mock(return_value="result")
        with patch.dict(os.environ, environment), \
                patch.object(models, "local_model_entries", side_effect=[good, bad]), \
                patch.dict(llm.PROVIDERS, {"ollama": complete}):
            with self.assertRaisesRegex(llm.LLMError, "no longer available"):
                llm.complete("verifier", "prompt")
        self.assertEqual(complete.call_count, 1)


if __name__ == "__main__":
    unittest.main()
