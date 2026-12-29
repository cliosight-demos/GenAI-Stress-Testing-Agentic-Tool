import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cliosight_app.data import external_api
from automation_jobs import ArtifactStore, execute_job, validate_parameters
from automation import validate_definition
from cliosight_app.automation.automation_config import validate_config


class ExternalApiImportTests(unittest.TestCase):
    def response(self, content, status=200, content_type="application/json"):
        response = Mock()
        response.status_code = status
        response.headers = {"Content-Type": content_type}
        response.iter_content.return_value = [content]
        return response

    @patch('cliosight_app.data.external_api._public_addresses')
    def test_imports_allowlisted_json_and_uses_environment_token(self, public):
        payload = {"data": {"items": [{"name": "Ada", "score": 3}, {"name": "Bo"}]}}
        response = self.response(json.dumps(payload).encode())
        with patch('cliosight_app.data.external_api.requests.get', return_value=response) as get, \
                patch.dict("os.environ", {"PUBLIC_API_TOKEN": "secret"}):
            frame = external_api.fetch_table({
                "url": "https://api.example.com/v1/items", "data_path": "data.items",
                "auth_env": "PUBLIC_API_TOKEN"},
                ["api.example.com"])
        self.assertEqual(list(frame["name"]), ["Ada", "Bo"])
        self.assertEqual(frame.loc[1, "score"], "")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer secret")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    @patch('cliosight_app.data.external_api._public_addresses')
    def test_pagination_stays_on_the_allowlisted_host(self, public):
        first = self.response(json.dumps({
            "items": [{"id": 1}], "next": "https://other.example/items"}).encode())
        with patch('cliosight_app.data.external_api.requests.get', return_value=first):
            with self.assertRaisesRegex(external_api.UnsafeExternalUrl, "not allowlisted"):
                external_api.fetch_table({
                    "url": "https://api.example.com/items", "data_path": "items",
                    "next_path": "next", "pages": 2}, ["api.example.com"])

    def test_rejects_non_https_nonallowlisted_and_private_hosts(self):
        for url in ("http://api.example.com/items", "https://user:pass@api.example.com/items",
                    "https://api.example.com:8443/items"):
            with self.subTest(url=url), self.assertRaises(external_api.UnsafeExternalUrl):
                external_api.validate_url(url, ["api.example.com"])
        with patch('cliosight_app.data.external_api.socket.getaddrinfo', return_value=[
                (2, 1, 6, "", ("127.0.0.1", 0))]):
            with self.assertRaisesRegex(external_api.UnsafeExternalUrl, "public"):
                external_api.validate_url("https://local.example/items", ["local.example"])

    @patch('cliosight_app.data.external_api._public_addresses')
    def test_rejects_oversize_non_json_and_excess_rows(self, public):
        with patch('cliosight_app.data.external_api.requests.get',
                   return_value=self.response(b"x" * (external_api.MAX_RESPONSE_BYTES + 1))):
            with self.assertRaisesRegex(ValueError, "5 MiB"):
                external_api.fetch_table({
                    "url": "https://api.example.com/items"}, ["api.example.com"])
        with patch('cliosight_app.data.external_api.requests.get',
                   return_value=self.response(b"<html>", content_type="text/html")):
            with self.assertRaisesRegex(ValueError, "must be JSON"):
                external_api.fetch_table({
                    "url": "https://api.example.com/items"}, ["api.example.com"])
        with patch('cliosight_app.data.external_api.requests.get',
                   return_value=self.response(json.dumps([{}, {}]).encode())):
            with self.assertRaisesRegex(ValueError, "row limit"):
                external_api.fetch_table({
                    "url": "https://api.example.com/items", "max_rows": 1},
                    ["api.example.com"])

    def test_operation_schema_and_artifact_output(self):
        parameters = {"url": "https://api.example.com/items", "pages": 2, "max_rows": 10}
        validate_parameters("import_external_api", parameters)
        with tempfile.TemporaryDirectory() as directory:
            store = ArtifactStore(Path(directory))
            with patch('cliosight_app.data.external_api.fetch_table', return_value=__import__("pandas").DataFrame(
                    [{"id": 1}])) as fetch, patch.dict("app.app.config",
                                                       {"EXTERNAL_API_HOSTS": ("api.example.com",)}):
                result = execute_job("import_external_api", {}, parameters, store,
                                     Mock(), "import", "run")
            self.assertEqual(store.read_table(result["table"]).to_dict("records"), [{"id": "1"}])
            fetch.assert_called_once_with(parameters, ("api.example.com",))

    def test_auth_environment_name_and_retry_limits_are_schema_validated(self):
        with self.assertRaises(Exception):
            validate_parameters("import_external_api", {
                "url": "https://api.example.com/items", "auth_env": "lowercase"})
        with self.assertRaises(Exception):
            validate_parameters("import_external_api", {
                "url": "file:///tmp/data.json"})

    def test_example_workflow_is_validated_as_a_reusable_job_config(self):
        example = json.loads((Path(__file__).resolve().parents[1] /
                              "examples/import_api_workflow.json").read_text())
        self.assertEqual(validate_definition(example, {}), [
            {"code": "import", "job_code": "import", "depends_on": [], "inputs": {}},
            {"code": "save", "job_code": "save", "depends_on": ["import"],
             "inputs": {"table": {"step": "import", "output": "table"}}},
        ])
        validate_config("workflow", example)
        job = example["job_definitions"][0]["job_definition"]
        with self.assertRaises(Exception):
            validate_config("job", {"job_definition": {**job, "max_attempts": 2}})
