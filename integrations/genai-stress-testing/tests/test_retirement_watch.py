import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cliosight import retirement_watch as watch


TABLE = """<h2 id="model-retirement-history">History</h2><table>
<tr><th>Model name</th><th>Retirement date</th><th>Suggested alternative</th></tr>
<tr><td>GPT-6 Luna<sup>1</sup></td><td>2027-02-01</td><td>New model</td></tr>
</table>"""


class RetirementWatchTests(unittest.TestCase):
    def test_published_table_and_unrecognized_page(self):
        retired = watch.parse_retirements(TABLE)
        self.assertEqual(retired["gpt6luna"]["date"], "2027-02-01")
        with self.assertRaises(watch.RetirementError):
            watch.parse_retirements("<html>Unavailable</html>")

    def test_weekly_alert_without_model_calls_and_error_retry(self):
        start = datetime(2027, 1, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            monitored = {"gpt-6-luna": ["easy preset critic", "saved critic"]}
            with patch.object(watch, "monitored_models", return_value=monitored):
                calls = []

                def fetch():
                    calls.append(True)
                    return watch.parse_retirements(TABLE)

                first = watch.refresh(path, now=start, fetch=fetch)
                self.assertEqual(first["alerts"][0]["locations"], monitored["gpt-6-luna"])
                self.assertEqual(first["alerts"][0]["alternative"], "New model")
                watch.refresh(path, now=start + timedelta(days=6), fetch=fetch)
                self.assertEqual(len(calls), 1)
                with patch.object(watch, "monitored_models", side_effect=ValueError("bad configuration")):
                    failed = watch.refresh(path, now=start + timedelta(days=7), fetch=fetch)
                self.assertEqual(failed["status"], "error")
                self.assertEqual(failed["alerts"], first["alerts"])
                watch.refresh(path, now=start + timedelta(days=7, minutes=59), fetch=fetch)
                self.assertEqual(len(calls), 2)
                recovered = watch.refresh(path, now=start + timedelta(days=7, hours=1), fetch=fetch)
                self.assertEqual(recovered["status"], "ok")
                self.assertEqual(len(calls), 3)

    def test_inventory_covers_presets_saved_panels_and_fixed_reviewers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            static = root / "cliosight/static"
            static.mkdir(parents=True)
            roles = {
                "adversary": ["copilot", "mai-code-2-flash"],
                "critic": ["copilot", "gpt-6-luna"],
                "verifier": ["copilot", "claude-haiku-5.5"],
                "dispute": ["off", "off"],
                "target": ["ollama", "local"],
            }
            defaults = {tier: roles for tier in ("easy", "medium", "hard")}
            (static / "index.html").write_text(
                '<script id="level-defaults" type="application/json">' +
                json.dumps(defaults) + "</script>", encoding="utf-8")
            runs = root / "runs"
            runs.mkdir()
            saved = {role: {"provider": value[0], "model": value[1]}
                     for role, value in roles.items()}
            saved["target"] = {"provider": "copilot", "model": "auto"}
            (runs / "ui_config.json").write_text(json.dumps(saved), encoding="utf-8")
            with patch.object(watch.baseline, "reviewer_profiles",
                              return_value={"easy": ["grok-4.7"]}):
                result = watch.monitored_models(root)
            self.assertIn("easy preset critic", result["gpt-6-luna"])
            self.assertIn("saved critic", result["gpt-6-luna"])
            self.assertIn("easy baseline reviewer", result["grok-4.7"])
            self.assertIn("preflight reviewer", result[watch.preflight.REVIEWER])
            self.assertIn("role evidence committee", result[watch.role_committee.MODELS[0]])
            self.assertIn("saved target", result["auto"])


if __name__ == "__main__":
    unittest.main()
