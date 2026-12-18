import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "report-submit-only-token-" + "a" * 24


class A2AAppIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.env = os.environ.copy()
        for key in list(self.env):
            if key.startswith("CLIOSIGHT_A2A_"):
                del self.env[key]
        self.env.update({
            "CLIOSIGHT_INSTANCE": str(root),
            "CLIOSIGHT_A2A_REPORTING_DATABASE": str(root / "reporting.sqlite3"),
            "CLIOSIGHT_A2A_REPORT_TOKEN": TOKEN,
            "CLIOSIGHT_A2A_REPORT_OWNER_ID": "1",
            "CLIOSIGHT_A2A_PUBLIC_BASE_URL": "http://127.0.0.1:5000",
        })

    def run_app(self, code, env=None):
        return subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, env=env or self.env,
            capture_output=True, text=True, timeout=30,
        )

    def test_registered_app_checks_owner_token_and_preserves_csrf(self):
        code = """
import json
import app
app.init_db()
client = app.app.test_client()
card = client.get('/.well-known/agent-card.json')
assert card.status_code == 200
metrics = {
    'schema_version': 1, 'run_id': 'example', 'period_start': '2026-12-14',
    'period_end': '2026-12-14', 'workload': 'fee:en:answer',
    'model': 'ollama:example', 'test_count': 1, 'failure_count': 0,
    'mean_latency_ms': 10, 'p95_latency_ms': 10, 'token_usage': None,
}
message = {'jsonrpc': '2.0', 'id': 'r1', 'method': 'SendMessage', 'params': {
    'message': {'messageId': 'm1', 'role': 'ROLE_USER',
                'parts': [{'data': metrics, 'mediaType': 'application/json'}],
                'metadata': {'cliosight.skill_id': 'stress-test-reporting'}}}}
headers = {'Authorization': 'Bearer ' + __import__('os').environ['CLIOSIGHT_A2A_REPORT_TOKEN'],
           'A2A-Version': '1.0'}
assert client.post('/a2a', json=message, headers=headers).status_code == 503
with app.app.app_context():
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'fixture', 'hash')")
    app.db().commit()
assert client.post('/a2a', json=message, headers={'A2A-Version': '1.0'}).status_code == 401
response = client.post('/a2a', json=message, headers=headers)
assert response.status_code == 200, response.data
assert response.get_json()['result']['task']['status']['state'] == 'TASK_STATE_COMPLETED'
assert client.post('/api/agent/query', json={'goal': 'list'}).status_code == 400
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_partial_configuration_and_shared_database_fail_closed(self):
        env = self.env.copy()
        del env["CLIOSIGHT_A2A_REPORT_TOKEN"]
        result = self.run_app("import app", env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("configured together", result.stderr)
        env = self.env.copy()
        env["CLIOSIGHT_A2A_REPORTING_DATABASE"] = str(Path(self.directory.name) / "app.sqlite3")
        result = self.run_app("import app", env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("separate SQLite database", result.stderr)


if __name__ == "__main__":
    unittest.main()
