import ast
import inspect
import json
import unittest
from pathlib import Path

from cliosight_client import CliosightClient
from cliosight_app.notebooks.notebook_storage import clean_notebook, verify_python_code


ROOT = Path(__file__).resolve().parent.parent
NOTEBOOKS = (
    "cliosight_methods_demo.ipynb",
    "automation_demo.ipynb",
    "finance_collections_demo.ipynb",
)


class NotebookExampleTests(unittest.TestCase):
    def test_notebooks_pass_static_verification_and_cover_client_methods(self):
        calls = set()
        for name in NOTEBOOKS:
            with self.subTest(notebook=name):
                content = (ROOT / "notebooks" / name).read_bytes()
                verification = verify_python_code(clean_notebook(content))
                self.assertTrue(verification["valid"], verification)
                for cell in json.loads(content)["cells"]:
                    if cell["cell_type"] != "code":
                        continue
                    tree = ast.parse("".join(cell["source"]))
                    calls.update(
                        node.func.attr
                        for node in ast.walk(tree)
                        if isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in {"client", "CliosightClient"}
                    )
        methods = {
            name for name, value in inspect.getmembers(CliosightClient)
            if not name.startswith("_") and callable(value)
        }
        self.assertEqual(methods - calls, set())

    def test_selectable_examples_are_inactive_by_default(self):
        for name in NOTEBOOKS:
            notebook = json.loads((ROOT / "notebooks" / name).read_text())
            for index, cell in enumerate(notebook["cells"]):
                source = "".join(cell["source"])
                if cell["cell_type"] != "code" or "if EXAMPLE ==" not in source:
                    continue
                with self.subTest(notebook=name, cell=index + 1):
                    exec(compile(source, f"{name}:{index + 1}", "exec"), {"EXAMPLE": ""})


if __name__ == "__main__":
    unittest.main()
