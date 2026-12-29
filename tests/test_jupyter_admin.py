import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from cliosight_app.notebooks import jupyter_admin


class ManagedJupyterAdminTests(unittest.TestCase):
    def test_only_the_managed_listener_is_accepted(self):
        root = str(Path("/tmp/cliosight").resolve())
        result = subprocess.CompletedProcess([], 0, stdout="123\n", stderr="")
        with patch('cliosight_app.notebooks.jupyter_admin.subprocess.run', return_value=result):
            with patch('cliosight_app.notebooks.jupyter_admin._processes', return_value=[
                (123, f"/python -m managed_jupyter --root {root} --port 8889"),
                (456, "/python jupyter-lab --port=8888"),
            ]):
                self.assertEqual(jupyter_admin.managed_process(root), 123)
            with patch('cliosight_app.notebooks.jupyter_admin._processes', return_value=[
                (123, "/python jupyter-lab --port=8889"),
            ]):
                self.assertIsNone(jupyter_admin.managed_process(root))

    def test_missing_listener_and_inspection_error_are_distinct(self):
        with patch('cliosight_app.notebooks.jupyter_admin.subprocess.run', return_value=subprocess.CompletedProcess(
                [], 1, stdout="", stderr="")):
            self.assertIsNone(jupyter_admin.managed_process("/tmp/cliosight"))
        with patch('cliosight_app.notebooks.jupyter_admin.subprocess.run', side_effect=OSError("unavailable")):
            with self.assertRaises(jupyter_admin.JupyterAdminError):
                jupyter_admin.managed_process("/tmp/cliosight")
