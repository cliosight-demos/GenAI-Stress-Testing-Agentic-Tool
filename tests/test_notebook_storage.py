import json
import tempfile
import unittest
from pathlib import Path

import nbformat

from cliosight_app.notebooks import notebook_storage


class NotebookVerificationTests(unittest.TestCase):
    def notebook_bytes(self, *cells):
        doc = nbformat.v4.new_notebook(
            metadata={"language_info": {"name": "python"}},
            cells=list(cells),
        )
        return notebook_storage.clean_notebook(json.dumps(doc).encode("utf-8"))

    def test_checks_every_code_cell_with_python_compiler_rules(self):
        content = self.notebook_bytes(
            nbformat.v4.new_markdown_cell("Notebook title"),
            nbformat.v4.new_code_cell("value = 1"),
            nbformat.v4.new_code_cell("def broken(:\n    pass"),
            nbformat.v4.new_code_cell("return value"),
        )

        result = notebook_storage.verify_python_code(content)

        self.assertFalse(result["valid"])
        self.assertEqual(result["checked_cells"], 3)
        self.assertEqual([error["cell"] for error in result["syntax_errors"]], [3, 4])
        self.assertIn("return", result["syntax_errors"][1]["message"])
        self.assertEqual(result["scope"], "python_syntax_and_approved_api_policy")
        self.assertEqual(result["policy"], "cliosight-python-static-v1")
        self.assertFalse(result["execution_performed"])

    def test_blocks_unapproved_imports_and_obvious_unsafe_calls(self):
        source = (
            "import subprocess\n"
            "subprocess.run(['echo', 'never run'])\n"
            "import os as host\n"
            "host.system('never run')\n"
            "get_ipython().system('never run')\n"
            "import requests\n"
            "requests.get('https://example.invalid')\n"
            "eval('never run')\n"
        )
        result = notebook_storage.verify_python_code(
            self.notebook_bytes(nbformat.v4.new_code_cell(source))
        )

        self.assertFalse(result["valid"])
        rules = {finding["rule"] for finding in result["policy_violations"]}
        self.assertEqual(rules, {"approved_imports", "blocked_api"})
        blocked = [finding["message"] for finding in result["policy_violations"]
                   if finding["rule"] == "blocked_api"]
        self.assertTrue(any("subprocess.run" in message for message in blocked))
        self.assertTrue(any("os.system" in message for message in blocked))
        self.assertTrue(any("get_ipython.system" in message for message in blocked))
        self.assertTrue(any("requests.get" in message for message in blocked))
        self.assertTrue(any("'eval'" in message for message in blocked))
        self.assertFalse(result["execution_performed"])

    def test_tracks_common_aliases_across_cells_and_blocks_dangerous_data_loads(self):
        content = self.notebook_bytes(
            nbformat.v4.new_code_cell("import os as host"),
            nbformat.v4.new_code_cell("launch = host.system\nlaunch('never run')"),
            nbformat.v4.new_code_cell("import numpy as np\nnp.load('data.npy')"),
            nbformat.v4.new_code_cell("import pandas as pd\npd.read_csv('https://example.invalid/data.csv')"),
        )

        result = notebook_storage.verify_python_code(content)

        self.assertFalse(result["valid"])
        messages = [finding["message"] for finding in result["policy_violations"]]
        self.assertTrue(any("os.system" in message for message in messages))
        self.assertTrue(any("numpy.load" in message for message in messages))
        self.assertTrue(any("pandas.read_csv" in message for message in messages))

    def test_numpy_load_requires_pickle_to_be_disabled(self):
        content = self.notebook_bytes(nbformat.v4.new_code_cell(
            "import numpy as np\nnp.load('data.npy', allow_pickle=False)"
        ))

        result = notebook_storage.verify_python_code(content)

        self.assertTrue(result["valid"], result)
        self.assertEqual(result["policy_violations"], [])

    def test_only_named_stress_sdk_entry_points_are_approved(self):
        allowed = self.notebook_bytes(nbformat.v4.new_code_cell(
            "from cliosight.sdk import GenAIStressClient, build_scoreboard, load_items, run, save_run, compare_runs"
        ))
        self.assertTrue(notebook_storage.verify_python_code(allowed)["valid"])
        for source in ("import cliosight.sdk", "from cliosight import harness",
                       "from cliosight.sdk import harness", "from cliosight.sdk import *"):
            with self.subTest(source=source):
                result = notebook_storage.verify_python_code(
                    self.notebook_bytes(nbformat.v4.new_code_cell(source))
                )
                self.assertFalse(result["valid"])

    def test_only_the_named_genai_kernel_survives_metadata_cleaning(self):
        for requested, expected in (("cliosight-genai", "cliosight-genai"), ("other", "python3")):
            doc = nbformat.v4.new_notebook(metadata={
                "kernelspec": {"name": requested, "display_name": requested, "language": "python"}
            })
            cleaned = json.loads(notebook_storage.clean_notebook(json.dumps(doc).encode("utf-8")))
            with self.subTest(kernel=requested):
                self.assertEqual(cleaned["metadata"]["kernelspec"]["name"], expected)

    def test_existing_demo_notebooks_pass_the_static_policy(self):
        project = Path(__file__).resolve().parents[1]
        for name in notebook_storage.DEMO_FILES:
            with self.subTest(notebook=name):
                content = notebook_storage.clean_notebook((project / "notebooks" / name).read_bytes())
                result = notebook_storage.verify_python_code(content)
                self.assertTrue(result["valid"], result)
                self.assertEqual(result["syntax_errors"], [])
                self.assertEqual(result["policy_violations"], [])

    def test_valid_python_is_not_executed(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "must-not-exist"
            source = (
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('executed')"
            )
            result = notebook_storage.verify_python_code(
                self.notebook_bytes(nbformat.v4.new_code_cell(source))
            )

            self.assertTrue(result["valid"])
            self.assertEqual(result["checked_cells"], 1)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
