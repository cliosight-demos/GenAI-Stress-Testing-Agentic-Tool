"""Offline tests for the validated local A2A reporting sender."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cliosight import reporting


TOKEN = "local-reporting-submit-token-" + "x" * 24


class ReportingClient(unittest.TestCase):
    def setUp(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def do_GET(self):
                if self.path != "/.well-known/agent-card.json":
                    self.send_error(404)
                    return
                body = json.dumps(self.server.card).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://example.com/")
                    self.end_headers()
                    return
                if self.path != "/a2a":
                    self.send_error(404)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                self.server.request_headers = dict(self.headers.items())
                self.server.request_body = json.loads(self.rfile.read(length))
                body = json.dumps({
                    "jsonrpc": "2.0",
                    "id": self.server.request_body["id"],
                    "result": {
                        "task": {
                            "id": "task-123",
                            "status": {"state": "TASK_STATE_COMPLETED"},
                        }
                    },
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.request_headers = None
        self.server.request_body = None
        base = "http://127.0.0.1:%s" % self.server.server_address[1]
        self.server.card = {
            "name": "Cliosight",
            "description": "Local reporting agent",
            "version": "1.0.0",
            "supportedInterfaces": [{
                "url": base + "/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }],
            "capabilities": {"streaming": False},
            "defaultInputModes": ["application/json"],
            "defaultOutputModes": ["application/json"],
            "securitySchemes": {
                "reportBearer": {
                    "httpAuthSecurityScheme": {"scheme": "Bearer"}
                }
            },
            "securityRequirements": [{
                "schemes": {"reportBearer": {"list": []}}
            }],
            "skills": [{
                "id": reporting.SKILL_ID,
                "name": "Stress-test reporting",
                "description": "Accept completed stress-test metrics and create a report.",
                "tags": ["reporting"],
                "inputModes": ["application/json"],
                "outputModes": ["application/json"],
            }],
        }
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.card_url = base + "/.well-known/agent-card.json"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    @staticmethod
    def payload():
        return {
            "schema_version": 1,
            "run_id": "daily-2026-12-14",
            "period_start": "2026-12-14",
            "period_end": "2026-12-14",
            "workload": "late-fee-en",
            "model": "ollama:aya-expanse:8b",
            "test_count": 12,
            "failure_count": 3,
            "mean_latency_ms": 125.5,
            "p95_latency_ms": 250,
            "token_usage": 987,
        }

    def test_sends_discovered_a2a_10_jsonrpc_message(self):
        result = reporting.send_report(self.payload(), self.card_url, TOKEN)
        self.assertEqual(result["task"]["id"], "task-123")

        headers = self.server.request_headers
        normalized_headers = {key.lower(): value for key, value in headers.items()}
        self.assertEqual(normalized_headers["a2a-version"], "1.0")
        self.assertEqual(normalized_headers["authorization"], "Bearer " + TOKEN)
        self.assertEqual(normalized_headers["content-type"], "application/json")

        request = self.server.request_body
        self.assertEqual(request["jsonrpc"], "2.0")
        self.assertEqual(request["method"], "SendMessage")
        self.assertEqual(request["params"]["message"]["role"], "ROLE_USER")
        message = request["params"]["message"]
        self.assertEqual(message["metadata"]["cliosight.skill_id"], reporting.SKILL_ID)
        self.assertEqual(message["parts"], [{
            "data": self.payload(),
            "mediaType": "application/json",
        }])

    def test_validates_metrics_and_discovery_before_sending(self):
        invalid = self.payload()
        invalid["failure_count"] = 13
        with self.assertRaises(reporting.ReportingError):
            reporting.send_report(invalid, self.card_url, TOKEN)
        self.assertIsNone(self.server.request_body)

        with self.assertRaises(reporting.ReportingError):
            reporting.send_report(
                self.payload(),
                "http://example.com/.well-known/agent-card.json",
                TOKEN,
            )
        self.assertIsNone(self.server.request_body)

        card = dict(self.server.card)
        card["supportedInterfaces"] = [{
            "url": "http://example.com/a2a",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }]
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_agent_card(card)
        card["supportedInterfaces"][0]["url"] = (
            "http://127.0.0.1:%d/a2a"
            % (self.server.server_address[1] + 1)
        )
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_agent_card(card, self.card_url)
        card["supportedInterfaces"][0]["url"] = "http://127.0.0.1/a2a"
        card["supportedInterfaces"][0]["protocolVersion"] = "0.3"
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_agent_card(card)

    def test_rejects_missing_skill_auth_and_unsafe_redirects(self):
        card = dict(self.server.card)
        card["skills"] = []
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_agent_card(card)

        card = dict(self.server.card)
        card["securityRequirements"] = []
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_agent_card(card)

        redirect_card = dict(self.server.card)
        redirect_card["supportedInterfaces"] = [{
            "url": "http://127.0.0.1:%d/redirect" % self.server.server_address[1],
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }]
        self.server.card = redirect_card
        with self.assertRaises(reporting.ReportingError):
            reporting.send_report(self.payload(), self.card_url, TOKEN)

    def test_validates_payload_edge_cases_and_response_ids(self):
        invalid = self.payload()
        invalid["run_id"] = "../../outside"
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_payload(invalid)
        invalid = self.payload()
        invalid["test_count"] = True
        with self.assertRaises(reporting.ReportingError):
            reporting.validate_payload(invalid)
        with self.assertRaises(reporting.ReportingError):
            reporting._validate_send_response(
                {"jsonrpc": "2.0", "id": "wrong", "result": {"message": {}}},
                "request-id",
            )

    def test_null_token_usage_means_unavailable_and_is_transmitted_as_null(self):
        payload = self.payload()
        payload["token_usage"] = None
        reporting.validate_payload(payload)
        response = reporting.send_report(payload, self.card_url, TOKEN)
        self.assertEqual(response["task"]["id"], "task-123")
        self.assertIsNone(
            self.server.request_body["params"]["message"]["parts"][0]["data"]["token_usage"]
        )

    def test_large_detailed_report_is_sent_without_truncation_and_remains_bounded(self):
        payload = self.payload()
        payload.update(schema_version=3, test_count=1, failure_count=0)
        payload["records"] = [{
            "run_id": payload["run_id"], "target": payload["model"],
            "case_spec": {}, "verdict": {"pass": True}, "response": "x" * 330_000,
        }]
        reporting.send_report(payload, self.card_url, TOKEN)
        sent = self.server.request_body["params"]["message"]["parts"][0]["data"]
        self.assertEqual(sent["records"][0]["response"], payload["records"][0]["response"])
        self.server.request_body = None
        payload["records"][0]["response"] = "x" * (reporting.MAX_PAYLOAD_BYTES + 1)
        with self.assertRaisesRegex(reporting.ReportingError, "request size limit"):
            reporting.send_report(payload, self.card_url, TOKEN)
        self.assertIsNone(self.server.request_body)


if __name__ == "__main__":
    unittest.main()
