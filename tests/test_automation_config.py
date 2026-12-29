import json
import os
import unittest
from unittest.mock import MagicMock, patch

from cliosight_app.automation.automation_config import DraftGenerationError, generate_config_draft, validate_config


class AutomationConfigGenerationTests(unittest.TestCase):
    def test_generation_uses_local_model_and_validates_the_returned_config(self):
        config = {
            "trigger_definition": {
                "trigger_type": "update",
                "trigger_entity": "contacts",
                "trigger_condition_query": "SELECT 1 AS condition",
                "trigger_action_query": "INSERT INTO contacts_scd (email) VALUES ('{{new_row.email}}')",
                "label": "Contact stage change",
            }
        }
        tags = MagicMock(status_code=200)
        tags.json.return_value = {"models": [{"name": "fixture:1b"}]}
        generated = MagicMock(status_code=200)
        generated.json.return_value = {
            "done": True,
            "response": json.dumps(config),
        }
        http = MagicMock()
        http.get.return_value = tags
        http.post.return_value = generated

        with patch.dict(os.environ, {"CLIOSIGHT_OLLAMA_MODEL": "fixture:1b"}), \
                patch('cliosight_app.automation.automation_config.requests.Session') as session_factory:
            session_factory.return_value.__enter__.return_value = http
            draft = generate_config_draft("trigger", "Track contact stage changes.")

        self.assertEqual(draft["config"], config)
        self.assertTrue(draft["review_required"])
        self.assertEqual(http.get.call_args.args[0], "http://127.0.0.1:11434/api/tags")
        self.assertEqual(http.post.call_args.args[0], "http://127.0.0.1:11434/api/generate")
        self.assertFalse(http.trust_env)
        self.assertEqual(http.post.call_args.kwargs["json"]["model"], "fixture:1b")

    def test_generation_fails_explicitly_when_model_is_not_installed(self):
        tags = MagicMock(status_code=200)
        tags.json.return_value = {"models": []}
        http = MagicMock()
        http.get.return_value = tags

        with patch.dict(os.environ, {"CLIOSIGHT_OLLAMA_MODEL": "missing:1b"}), \
                patch('cliosight_app.automation.automation_config.requests.Session') as session_factory:
            session_factory.return_value.__enter__.return_value = http
            with self.assertRaisesRegex(DraftGenerationError, "No automatic model downloads"):
                generate_config_draft("trigger", "Track contact stage changes.")

        http.post.assert_not_called()

    def test_job_draft_includes_all_operation_parameters_as_empty_values(self):
        tags = MagicMock(status_code=200)
        tags.json.return_value = {"models": [{"name": "fixture:1b"}]}
        generated = MagicMock(status_code=200)
        generated.json.return_value = {
            "done": True,
            "response": json.dumps({
                "job_definition": {
                    "operation": "prepare_ml_splits",
                    "parameters": {"target_column": "status"},
                },
            }),
        }
        http = MagicMock()
        http.get.return_value = tags
        http.post.return_value = generated

        with patch.dict(os.environ, {"CLIOSIGHT_OLLAMA_MODEL": "fixture:1b"}), \
                patch('cliosight_app.automation.automation_config.requests.Session') as session_factory:
            session_factory.return_value.__enter__.return_value = http
            draft = generate_config_draft("job", "Prepare machine-learning splits.")

        definition = draft["config"]["job_definition"]
        self.assertEqual(definition["max_attempts"], 1)
        self.assertEqual(definition["parameters"], {
            "target_column": "",
            "numeric_columns": [],
            "categorical_columns": [],
            "train_percent": None,
            "validation_percent": None,
            "seed": None,
            "imputation": "",
            "scaling": "",
            "balance": False,
        })
        with self.assertRaises(ValueError):
            validate_config("job", draft["config"])


if __name__ == "__main__":
    unittest.main()
