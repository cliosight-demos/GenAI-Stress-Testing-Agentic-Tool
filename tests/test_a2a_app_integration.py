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

    def test_submissions_create_daily_queryable_datasets_and_retry_safely(self):
        code = """
import json
import os
import app
import a2a_reporting
from tests.test_a2a_reporting import A2AReportingReceiverTests as Fixtures
app.init_db()
with app.app.app_context():
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'hash')")
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (2, 'other', 'hash')")
    app.db().commit()
client = app.app.test_client()
auth_headers = {'Authorization': 'Bearer ' + os.environ['CLIOSIGHT_A2A_REPORT_TOKEN'], 'A2A-Version': '1.0'}
def submit(payload):
    body = {'jsonrpc': '2.0', 'id': 'r', 'method': 'SendMessage', 'params': {'message': {
        'messageId': 'm', 'role': 'ROLE_USER',
        'parts': [{'data': payload, 'mediaType': 'application/json'}],
        'metadata': {'cliosight.skill_id': 'stress-test-reporting'}}}}
    return client.post('/a2a', json=body, headers=auth_headers).get_json()
detail = Fixtures.detailed_metrics()
assert 'result' in submit(detail)
assert 'result' in submit(detail)
aggregate = Fixtures.metrics('aggregate')
assert 'result' in submit(aggregate)
next_day = Fixtures.metrics('next-day')
next_day.update(period_start='2026-12-15', period_end='2026-12-15')
assert 'result' in submit(next_day)
with app.app.app_context():
    datasets = app.db().execute('SELECT * FROM datasets WHERE owner_id=1 ORDER BY name').fetchall()
    assert len(datasets) == 2
    first = datasets[0]
    headers, rows = app.parse_csv(first['content'])
    assert len(rows) == 2
    records = [dict(zip(headers, row)) for row in rows]
    detailed = next(row for row in records if row['row_type'] == 'test')
    assert detailed['rule'] == 'Fee is 100.'
    assert json.loads(detailed['checks_json'])[0]['expected'] == 100
    assert json.loads(detailed['verdict_json'])['pass'] is False
    assert detailed['response'] == 'def fee(x): return 0'
    assert any(row['row_type'] == 'aggregate' for row in records)
    _, result, _, _ = app.query_dataset(first, "SELECT rule_id, language, passed FROM data WHERE row_type = 'test'")
    assert result == [('fee', 'en', 'false')]
    app.db().execute('UPDATE datasets SET draft=content WHERE id=?', (first['id'],))
    app.db().commit()
blocked = Fixtures.metrics('blocked')
assert 'error' in submit(blocked)
with app.app.app_context():
    app.db().execute('UPDATE datasets SET draft=NULL WHERE id=?', (first['id'],))
    app.db().commit()
assert 'result' in submit(blocked)
with app.app.app_context():
    a2a_reporting._insert_or_get_task(os.environ['CLIOSIGHT_A2A_REPORTING_DATABASE'], 1,
                                      Fixtures.metrics('historical'))
    assert app.backfill_stress_test_reports(1) == 5
    assert app.backfill_stress_test_reports(1) == 5
    rows = app.parse_csv(app.db().execute('SELECT content FROM datasets WHERE id=?', (first['id'],)).fetchone()[0])[1]
    assert len(rows) == 4
    assert app.db().execute('SELECT COUNT(*) FROM datasets WHERE owner_id=2').fetchone()[0] == 0
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_report_pages_require_login_and_are_owner_scoped(self):
        code = """
import json
import os
import sqlite3
import app
app.init_db()
with app.app.app_context():
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'hash')")
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (2, 'other', 'hash')")
    app.db().commit()
payload = {'schema_version': 2, 'workload': 'fee:en:code', 'model': 'mock:mock',
           'test_count': 1, 'failure_count': 1, 'records': [{
               'lang': 'en', 'kind': 'code', 'prompt': '<script>bad</script>',
               'response': 'return 0', 'case_spec': {'rule': 'Fee is 100.', 'checks': [{'expected': 100}]},
               'verdict': {'pass': False, 'actual': 0}}]}
payload['records'].append({
    'lang': 'hi', 'kind': 'answer', 'prompt': 'Question', 'system': 'Check every boundary',
    'response': 'Answer', 'target': 'ollama:example', 'latency_ms': 12.5,
    'temperature': 0, 'seed': 0, 'case_fingerprint': 'fingerprint',
    'verification': {'verifier': 'ollama:phi4'},
    'case_spec': {'rule': 'Rule', 'checks': ['Fact']}, 'verdict': {'pass': True},
})
with sqlite3.connect(os.environ['CLIOSIGHT_A2A_REPORTING_DATABASE']) as connection:
    connection.execute('INSERT INTO a2a_reporting_tasks VALUES (?, ?, ?, ?, ?, ?)',
                       ('task-1', 1, 'run-1', json.dumps(payload), 'summary', '2026-12-19'))
client = app.app.test_client()
assert client.get('/stress-reports').status_code == 302
with client.session_transaction() as session:
    session['user_id'] = 1
    session['username'] = 'owner'
listing = client.get('/stress-reports')
assert listing.status_code == 200 and b'fee:en:code' in listing.data
home = client.get('/')
assert home.status_code == 200 and b'View GenAI stress-test reports' not in home.data
detail = client.get('/stress-reports/task-1')
assert detail.status_code == 200 and b'Fee is 100.' in detail.data
assert b'&lt;script&gt;' in detail.data and b'<script>bad</script>' not in detail.data
assert b'Check every boundary' in detail.data and b'ollama:phi4' in detail.data
assert b'Target latency: 12.5 ms' in detail.data and b'Verification configuration was not recorded.' in detail.data
with client.session_transaction() as session:
    session['user_id'] = 2
assert b'fee:en:code' not in client.get('/stress-reports').data
assert b'fee:en:code' not in client.get('/').data
assert client.get('/stress-reports/task-1').status_code == 404
os.rename(os.environ['CLIOSIGHT_A2A_REPORTING_DATABASE'],
          os.environ['CLIOSIGHT_A2A_REPORTING_DATABASE'] + '.offline')
home = client.get('/')
assert home.status_code == 200
assert client.get('/stress-reports').status_code == 503
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_complete_run_creates_one_local_day_dataset_and_one_report(self):
        code = """
import copy
import os
import app
from tests.test_a2a_reporting import A2AReportingReceiverTests as Fixtures
app.init_db()
with app.app.app_context():
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'hash')")
    app.db().commit()
payload = Fixtures.detailed_metrics()
first = payload['records'][0]
first['completed_at'] = '2026-12-14T23:55:00+05:30'
second = copy.deepcopy(first)
second.update(lang='hi', completed_at='2026-12-15T00:15:00+05:30', latency_ms=200.0,
              verdict={'pass': True})
payload.update(schema_version=3, run_id=first['run_id'], workload='complete-run',
               period_start='2026-12-15', period_end='2026-12-15', records=[first, second],
               test_count=2, failure_count=1, mean_latency_ms=162.75, p95_latency_ms=200.0)
client = app.app.test_client()
headers = {'Authorization': 'Bearer ' + os.environ['CLIOSIGHT_A2A_REPORT_TOKEN'], 'A2A-Version': '1.0'}
def submit(data):
    return client.post('/a2a', headers=headers, json={'jsonrpc': '2.0', 'id': 'r',
        'method': 'SendMessage', 'params': {'message': {'messageId': 'm', 'role': 'ROLE_USER',
        'parts': [{'data': data, 'mediaType': 'application/json'}],
        'metadata': {'cliosight.skill_id': 'stress-test-reporting'}}}}).get_json()
assert 'result' in submit(payload)
assert 'result' in submit(payload)
bad = copy.deepcopy(payload)
bad['run_id'] = 'different-run'
assert 'error' in submit(bad)
with app.app.app_context():
    datasets = app.db().execute('SELECT * FROM datasets WHERE owner_id=1').fetchall()
    reports = app.db().execute('SELECT * FROM reports WHERE owner_id=1').fetchall()
    assert len(datasets) == len(reports) == 1
    dataset, report = datasets[0], reports[0]
    assert dataset['name'] == 'GenAI stress test results - 2026-12-15.csv'
    assert report['stress_run_id'] == 'original-run'
    assert report['name'] == 'GenAI stress test run - Unspecified - ollama:aya-expanse:8b - 2026-12-15T00:15:00+05:30'
    assert report['source_dataset_id'] == dataset['id']
    assert len(app.parse_csv(report['content'])[1]) == 2
    _, rows, truncated, _ = app.query_dataset(dataset, report['saved_sql'])
    assert len(rows) == 2 and not truncated
    app.db().execute("UPDATE reports SET name='My report' WHERE id=?", (report['id'],))
    app.db().commit()
assert 'result' in submit(payload)
with app.app.app_context():
    assert app.db().execute('SELECT name FROM reports WHERE owner_id=1').fetchone()[0] == 'My report'
    app.db().execute("UPDATE reports SET content='modified' WHERE id=?", (report['id'],))
    app.db().commit()
assert 'error' in submit(payload)
with app.app.app_context():
    app.db().execute("DELETE FROM reports WHERE owner_id=1 AND stress_run_id='original-run'")
    app.db().commit()
assert 'result' in submit(payload)
with app.app.app_context():
    assert app.db().execute('SELECT COUNT(*) FROM reports WHERE owner_id=1').fetchone()[0] == 1
    dataset = app.db().execute('SELECT * FROM datasets WHERE owner_id=1').fetchone()
    assert len(app.parse_csv(dataset['content'])[1]) == 2
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_report_name_retains_long_model_and_respects_name_limit(self):
        code = """
import app
import a2a_reporting
from tests.test_a2a_reporting import A2AReportingReceiverTests as Fixtures
app.init_db()
payload = Fixtures.detailed_metrics()
model = 'm' * 100
run_id = 'r' * 100
payload['records'][0].update(run_id=run_id, target=model)
payload.update(schema_version=3, run_id=run_id, model=model, workload='complete-run',
               period_start='2026-12-14', period_end='2026-12-14')
payload = a2a_reporting.validate_report(payload)
with app.app.app_context():
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'hash')")
    app.db().commit()
    app.import_stress_test_report(1, payload)
    report = app.db().execute('SELECT name, stress_run_id FROM reports WHERE owner_id=1').fetchone()
    assert model in report['name']
    assert '2026-12-14T12:00:00+00:00' in report['name']
    assert run_id not in report['name']
    assert len(report['name']) <= 200
    assert report['stress_run_id'] == run_id
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_report_name_uses_recorded_difficulty(self):
        code = """
import copy
import hashlib
import json
import app
import a2a_reporting
from tests.test_a2a_reporting import A2AReportingReceiverTests as Fixtures
payload = Fixtures.detailed_metrics()
record = payload['records'][0]
record['rule_difficulty'] = 'easy'
record['case_spec']['rule_difficulty'] = 'easy'
record['case_fingerprint'] = hashlib.sha256(json.dumps(
    record['case_spec'], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
payload.update(schema_version=3, run_id=record['run_id'], workload='complete-run')
payload = a2a_reporting.validate_report(payload)
assert app.stress_run_report_name(payload) == (
    'GenAI stress test run - Easy - ollama:aya-expanse:8b - 2026-12-14T12:00:00+00:00')
mixed = copy.deepcopy(payload)
mixed['records'].append(dict(mixed['records'][0], rule_difficulty='hard'))
assert ' - Mixed - ' in app.stress_run_report_name(mixed)
bad = copy.deepcopy(payload)
bad['records'][0]['rule_difficulty'] = 'hard'
try:
    a2a_reporting.validate_report(bad)
except a2a_reporting.MetricsValidationError:
    pass
else:
    raise AssertionError('Mismatched difficulty was accepted')
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_mock_stress_run_automatically_reaches_isolated_receiver(self):
        code = """
import os
import socket
import sys
import threading
from pathlib import Path
from unittest.mock import patch
from werkzeug.serving import make_server
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
os.environ['CLIOSIGHT_A2A_PUBLIC_BASE_URL'] = 'http://127.0.0.1:%d' % port
os.environ['CLIOSIGHT_A2A_AGENT_CARD_URL'] = os.environ['CLIOSIGHT_A2A_PUBLIC_BASE_URL'] + '/.well-known/agent-card.json'
os.environ['CLIOSIGHT_AUTO_REPORT'] = '1'
sys.path.insert(0, str(Path.cwd() / 'integrations/genai-stress-testing'))
import app
from cliosight import harness
app.init_db()
with app.app.app_context():
    app.db().execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'hash')")
    app.db().commit()
server = make_server('127.0.0.1', port, app.app)
thread = threading.Thread(target=server.serve_forever)
thread.start()
os.chdir(os.environ['CLIOSIGHT_INSTANCE'])
try:
    item = {'reviewed': True, 'rule_id': 'synthetic', 'rule_difficulty': 'easy', 'rule_text': 'Answer 1.',
            'facts': ['Answer 1.'], 'questions': {'en': 'Answer?', 'hi': 'Answer?'}}
    with patch.object(harness, 'role_config', return_value=('mock', 'target')), \\
            patch.object(harness, 'complete', return_value='1'), \\
            patch.object(harness.verify_answer, 'verify', return_value={'pass': True}):
        records = harness.run([item], kinds=('answer',), langs=('en', 'hi'))
    archive = harness.save_run(records, 'runs/results.json')
    assert Path(archive).is_file()
    with app.app.app_context():
        dataset = app.db().execute('SELECT * FROM datasets WHERE owner_id=1').fetchone()
        report = app.db().execute('SELECT * FROM reports WHERE owner_id=1').fetchone()
        assert report['stress_run_id'] == records[0]['run_id']
        assert ' - Easy - ' in report['name']
        assert len(app.parse_csv(dataset['content'])[1]) == 2
        assert len(app.parse_csv(report['content'])[1]) == 2
finally:
    server.shutdown()
    thread.join()
"""
        result = self.run_app(code)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
