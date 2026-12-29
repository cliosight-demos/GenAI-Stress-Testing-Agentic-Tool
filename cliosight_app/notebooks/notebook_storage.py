"""Validate, statically check and store private notebooks as source-only JSON."""

import ast
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from nbformat import v4
from nbformat.validator import get_validator


MAX_UPLOAD = 5 * 1024 * 1024
MAX_CELL = 50 * 1024
MAX_PYTHON = 500 * 1024
MAX_CELLS = 250
MAX_NOTEBOOKS = 10
MAX_STORAGE = 250 * 1024 * 1024
DEMO_FILES = ("automation_demo.ipynb", "cliosight_methods_demo.ipynb",
              "finance_collections_demo.ipynb")
APPROVED_IMPORT_ROOTS = frozenset({
    "__future__", "automation", "automation_jobs", "builtins", "collections", "csv",
    "datetime", "decimal", "fractions", "functools", "getpass", "io", "itertools",
    "json", "math", "matplotlib", "numpy", "operator", "os", "pandas", "pathlib",
    "PIL", "plotly", "random", "re", "requests", "scipy", "seaborn", "shutil",
    "sklearn", "statistics", "statsmodels", "string", "sympy", "tempfile",
    "textwrap", "time", "typing", "uuid", "warnings", "openpyxl", "IPython",
    "cliosight_client", "data_preparation", "finance_collections_demo",
    "finance_demo_data",
})
APPROVED_STRESS_SDK_IMPORTS = frozenset({
    "GenAIStressClient", "build_scoreboard", "compare_runs", "load_items", "load_run", "run", "save_run",
})
BLOCKED_API_EXACT = frozenset({
    "eval", "exec", "compile", "__import__",
    "builtins.eval", "builtins.exec", "builtins.compile", "builtins.__import__",
    "os.system", "os.popen", "os.kill", "os.remove", "os.unlink", "os.rmdir",
    "os.removedirs", "os.rename", "os.replace", "os.startfile",
    "shutil.rmtree", "shutil.move",
    "pathlib.Path.unlink", "pathlib.Path.rmdir", "pathlib.Path.rename",
    "pathlib.Path.replace",
    "get_ipython.system", "get_ipython.getoutput", "get_ipython.run_line_magic",
    "get_ipython.run_cell_magic", "IPython.get_ipython.system",
    "IPython.get_ipython.getoutput", "IPython.get_ipython.run_line_magic",
    "IPython.get_ipython.run_cell_magic",
    "requests.get", "requests.post", "requests.put", "requests.patch",
    "requests.delete", "requests.head", "requests.options", "requests.request",
    "requests.Session", "requests.sessions.Session",
    "pickle.load", "pickle.loads", "marshal.load", "marshal.loads",
    "pandas.read_pickle",
})
BLOCKED_API_PREFIXES = (
    "os.exec", "os.spawn", "os.fork", "subprocess.", "socket.", "ctypes.",
    "multiprocessing.", "requests.api.", "requests.sessions.",
)
PANDAS_READ_APIS = frozenset({
    "pandas.read_csv", "pandas.read_excel", "pandas.read_feather",
    "pandas.read_html", "pandas.read_json", "pandas.read_parquet",
})


def blank_notebook() -> bytes:
    doc = v4.new_notebook(metadata={"language_info": {"name": "python"}},
                          cells=[v4.new_code_cell()])
    return clean_notebook(json.dumps(doc).encode("utf-8"))


def working_copy(directory: Path, item) -> Path:
    """Publish a complete copy once per upload version; never overwrite Lab edits."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256(item["content"]).hexdigest()[:16]
    path = directory / f"notebook-{item['id']}-{digest}.ipynb"
    if not path.exists():
        with NamedTemporaryFile(dir=directory) as temp:
            temp.write(item["content"])
            temp.flush()
            try:
                os.link(temp.name, path)
            except FileExistsError:
                # Another tab may have opened the same notebook concurrently.
                if not path.is_file():
                    raise
    if path.is_symlink() or not path.is_file():
        raise ValueError("The notebook working copy is not a regular file.")
    return path


def _reject_constant(value):
    raise ValueError("Non-finite JSON number.")


def clean_notebook(content: bytes) -> bytes:
    try:
        doc = json.loads(content.decode("utf-8-sig"), parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Expected valid UTF-8 notebook JSON.") from exc
    if not isinstance(doc, dict) or type(doc.get("nbformat")) is not int or doc["nbformat"] != 4:
        raise ValueError("Expected a Jupyter v4 notebook.")
    minor = doc.get("nbformat_minor")
    if type(minor) is not int or (4, minor) not in v4.nbformat_schema:
        raise ValueError("Unsupported Jupyter v4 minor version.")
    cells = doc.get("cells")
    if not isinstance(cells, list) or len(cells) > MAX_CELLS:
        raise ValueError("Expected a list of at most 250 cells.")
    try:
        validator = get_validator(version=4, version_minor=minor)
        if any(validator.iter_errors(doc)):
            raise ValueError("Invalid Jupyter notebook structure or cell format.")
    except RecursionError as exc:
        raise ValueError("Notebook structure is too deeply nested.") from exc

    metadata = doc["metadata"]
    kernel = metadata.get("kernelspec", {})
    info = metadata.get("language_info", {})
    if not isinstance(info, dict) or not isinstance(kernel, dict):
        raise ValueError("Invalid notebook language metadata.")
    language = kernel.get("language", info.get("name"))
    if language is None and kernel.get("name") in ("python", "python3"):
        language = "python"
    if (not isinstance(language, str) or language.lower() != "python"
            or str(info.get("name", "python")).lower() != "python"):
        raise ValueError("Notebook metadata must identify Python as the language.")
    kernel_name = "cliosight-genai" if kernel.get("name") == "cliosight-genai" else "python3"
    doc["metadata"] = {"kernelspec": {
        "name": kernel_name,
        "display_name": "Cliosight GenAI" if kernel_name == "cliosight-genai" else "Python 3",
        "language": "python",
    }}
    ids = set()
    python_bytes = 0
    for index, cell in enumerate(cells, 1):
        if cell.get("attachments"):
            raise ValueError(f"Cell {index}: attachments are not supported.")
        if "id" in cell:
            if cell["id"] in ids:
                raise ValueError(f"Cell {index}: duplicate cell ID.")
            ids.add(cell["id"])
        cell.pop("attachments", None)
        source = cell["source"]
        if isinstance(source, list):
            source = "".join(source)
        try:
            size = len(source.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise ValueError(f"Cell {index}: invalid Unicode source.") from exc
        if size > MAX_CELL:
            raise ValueError(f"Cell {index}: source exceeds 50 KiB.")
        cell["source"] = source
        cell["metadata"] = {}
        if cell["cell_type"] == "code":
            python_bytes += size
            if python_bytes > MAX_PYTHON:
                raise ValueError(f"Cell {index}: total Python source exceeds 500 KiB.")
            cell.update(outputs=[], execution_count=None)
    cleaned = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(cleaned) > MAX_UPLOAD:
        raise ValueError("Stored notebook exceeds 5 MiB.")
    return cleaned


def verify_python_code(content: bytes) -> dict:
    """Statically check Python syntax and obvious policy violations; never execute cells."""
    doc = json.loads(content)
    checked_cells = 0
    syntax_errors = []
    policy_violations = []
    trees = []
    for cell_number, cell in enumerate(doc["cells"], 1):
        if cell["cell_type"] != "code":
            continue
        checked_cells += 1
        filename = f"<notebook cell {cell_number}>"
        try:
            tree = ast.parse(cell["source"], filename=filename, mode="exec", type_comments=True)
            # Compilation checks context rules such as return outside a function. It runs nothing.
            compile(tree, filename, "exec")
            trees.append((cell_number, tree))
        except SyntaxError as exc:
            syntax_errors.append({
                "cell": cell_number,
                "line": exc.lineno,
                "column": exc.offset,
                "message": exc.msg,
            })
        except (OverflowError, RecursionError, ValueError) as exc:
            syntax_errors.append({
                "cell": cell_number,
                "line": None,
                "column": None,
                "message": str(exc) if isinstance(exc, ValueError)
                else "Python compiler could not process this cell.",
            })

    aliases = {}
    imports = []
    for cell_number, tree in trees:
        nodes = sorted(ast.walk(tree), key=lambda node: (getattr(node, "lineno", 0),
                                                         getattr(node, "col_offset", 0)))
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append((cell_number, node, alias.name))
                    bound_name = alias.asname or alias.name.split(".", 1)[0]
                    aliases[bound_name] = alias.name if alias.asname else alias.name.split(".", 1)[0]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                imports.append((cell_number, node, module))
                for alias in node.names:
                    if alias.name != "*":
                        aliases[alias.asname or alias.name] = f"{module}.{alias.name}".strip(".")

    for cell_number, node, module in imports:
        stress_sdk = (
            isinstance(node, ast.ImportFrom) and node.level == 0 and module == "cliosight.sdk"
            and all(alias.name in APPROVED_STRESS_SDK_IMPORTS for alias in node.names)
        )
        if module.split(".", 1)[0] not in APPROVED_IMPORT_ROOTS and not stress_sdk:
            policy_violations.append({
                "cell": cell_number,
                "line": node.lineno,
                "rule": "approved_imports",
                "message": f"Import {module!r} is not in the approved import policy.",
            })
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            policy_violations.append({
                "cell": cell_number,
                "line": node.lineno,
                "rule": "explicit_imports",
                "message": "Wildcard imports are not allowed by the static policy.",
            })

    for cell_number, tree in trees:
        nodes = sorted(ast.walk(tree), key=lambda node: (getattr(node, "lineno", 0),
                                                         getattr(node, "col_offset", 0)))
        for node in nodes:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                value = node.value
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                resolved = _resolve_python_name(value, aliases)
                if isinstance(value, ast.Call) and resolved not in ("pathlib.Path",):
                    resolved = ""
                if resolved:
                    for target in targets:
                        if isinstance(target, ast.Name):
                            aliases[target.id] = resolved
            if not isinstance(node, ast.Call):
                continue
            name = _resolve_python_name(node.func, aliases)
            blocked = (name in BLOCKED_API_EXACT
                       or any(name.startswith(prefix) for prefix in BLOCKED_API_PREFIXES))
            if name == "numpy.load":
                blocked = not any(
                    keyword.arg == "allow_pickle"
                    and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is False
                    for keyword in node.keywords
                )
            if name in PANDAS_READ_APIS and node.args:
                first = node.args[0]
                if (isinstance(first, ast.Constant) and isinstance(first.value, str)
                        and first.value.lower().startswith(("http://", "https://"))):
                    blocked = True
            if blocked:
                policy_violations.append({
                    "cell": cell_number,
                    "line": node.lineno,
                    "rule": "blocked_api",
                    "message": f"Call to {name!r} is blocked by the static policy.",
                })

    return {
        "valid": not syntax_errors and not policy_violations,
        "checked_cells": checked_cells,
        "syntax_errors": syntax_errors,
        "policy_violations": policy_violations,
        "scope": "python_syntax_and_approved_api_policy",
        "policy": "cliosight-python-static-v1",
        "execution_performed": False,
    }


def _resolve_python_name(node, aliases):
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _resolve_python_name(node.value, aliases)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _resolve_python_name(node.func, aliases)
    return ""
