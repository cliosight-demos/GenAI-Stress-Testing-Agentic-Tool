import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import requests
import websocket
import managed_jupyter
from jupyter_client.session import Session
from jupyter_server.services.kernels.connection.channels import (
    deserialize_msg_from_ws_v1,
    serialize_msg_to_ws_v1,
)


ROOT = Path(__file__).resolve().parents[1]


class ManagedJupyterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.url = f"http://127.0.0.1:{port}"
        cls.token = uuid.uuid4().hex
        cls.headers = {"Authorization": f"token {cls.token}"}
        env = os.environ.copy()
        env.update(HOME=str(root), JUPYTER_CONFIG_DIR=str(root / "config"),
                   JUPYTER_RUNTIME_DIR=str(root / "runtime"), JUPYTER_TOKEN=cls.token,
                   CLIOSIGHT_GENAI_PYTHON=sys.executable)
        cls.log = open(root / "server.log", "w+")
        cls.process = subprocess.Popen(
            [sys.executable, "-m", "managed_jupyter", "--root", str(root), "--port", str(port)],
            cwd=ROOT, env=env, stdout=cls.log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                if cls.process.poll() is not None:
                    break
                try:
                    response = requests.get(cls.url + "/api/status", headers=cls.headers, timeout=1)
                    if response.status_code == 200:
                        return
                except requests.ConnectionError:
                    time.sleep(0.2)
            cls.log.flush()
            cls.log.seek(0)
            raise RuntimeError("Managed Jupyter did not start:\n" + cls.log.read())
        except Exception:
            cls._cleanup()
            raise

    @classmethod
    def _cleanup(cls):
        if cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)
        cls.log.close()
        cls.temp.cleanup()

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    def test_cells_are_checked_before_they_reach_the_kernel(self):
        specs = requests.get(self.url + "/api/kernelspecs", headers=self.headers, timeout=10)
        specs.raise_for_status()
        self.assertEqual(set(specs.json()["kernelspecs"]), {"python3", "cliosight-genai"})
        terminals = requests.post(self.url + "/api/terminals", headers=self.headers,
                                  json={}, timeout=10)
        self.assertIn(terminals.status_code, (403, 404, 405))
        invalid_kernel = requests.post(self.url + "/api/kernels", headers=self.headers,
                                       json={"name": "unknown"}, timeout=10)
        self.assertEqual(invalid_kernel.status_code, 400)
        for name in ("python3", "cliosight-genai"):
            with self.subTest(kernel=name):
                self._check_kernel(name)

    def _check_kernel(self, name):
        created = requests.post(self.url + "/api/kernels", headers=self.headers,
                                json={"name": name}, timeout=20)
        created.raise_for_status()
        kernel_id = created.json()["id"]
        connection = None
        try:
            def execute(code, protocol, user_expressions=None):
                message_id = uuid.uuid4().hex
                message = {
                    "header": {"msg_id": message_id, "username": "test", "session": "test",
                               "msg_type": "execute_request", "version": "5.3"},
                    "parent_header": {}, "metadata": {},
                    "content": {"code": code, "silent": False, "store_history": True,
                                "user_expressions": user_expressions or {}, "allow_stdin": False,
                                "stop_on_error": True},
                }
                if protocol == "v1.kernel.websocket.jupyter.org":
                    connection.send_binary(serialize_msg_to_ws_v1(message, "shell", session.pack))
                else:
                    message["channel"] = "shell"
                    connection.send(json.dumps(message))
                found = []
                idle = reply = False
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not (idle and reply):
                    raw = connection.recv()
                    if protocol == "v1.kernel.websocket.jupyter.org":
                        channel, parts = deserialize_msg_from_ws_v1(raw)
                        message = {"channel": channel, "header": session.unpack(parts[0]),
                                   "parent_header": session.unpack(parts[1]),
                                   "content": session.unpack(parts[3])}
                    else:
                        message = json.loads(raw)
                    if message.get("parent_header", {}).get("msg_id") != message_id:
                        continue
                    found.append(message)
                    kind = message["header"]["msg_type"]
                    idle |= kind == "status" and message["content"]["execution_state"] == "idle"
                    reply |= kind == "execute_reply"
                self.assertTrue(idle and reply, "Kernel execution did not finish")
                return found

            for protocol in ("legacy", "v1.kernel.websocket.jupyter.org"):
                with self.subTest(protocol=protocol):
                    session = Session()
                    connection = websocket.create_connection(
                        self.url.replace("http://", "ws://") + f"/api/kernels/{kernel_id}/channels",
                        header=[f"Authorization: token {self.token}"], timeout=20,
                        subprotocols=[protocol] if protocol != "legacy" else None,
                    )
                    allowed = execute("print(6 * 7)", protocol)
                    self.assertTrue(any(message["header"]["msg_type"] == "stream"
                                        and "42" in message["content"]["text"] for message in allowed))
                    rejected = execute("eval('1 + 1')", protocol)
                    self.assertTrue(any(message["header"]["msg_type"] == "execute_reply"
                                        and message["content"]["status"] == "error"
                                        and message["content"]["ename"] == "CliosightSecurityCheck"
                                        for message in rejected))
                    self.assertFalse(any(message["header"]["msg_type"] == "execute_result"
                                         for message in rejected))
                    expression = execute("print(123)", protocol, {"x": "eval('1 + 1')"})
                    self.assertTrue(any(message["header"]["msg_type"] == "execute_reply"
                                        and message["content"]["status"] == "error"
                                        and message["content"]["ename"] == "CliosightSecurityCheck"
                                        for message in expression))
                    self.assertFalse(any(message["header"]["msg_type"] == "stream"
                                         and "123" in message["content"]["text"] for message in expression))
                    if protocol == "legacy":
                        imported = execute("from builtins import eval as unsafe", protocol)
                        self.assertTrue(any(message["header"]["msg_type"] == "execute_reply"
                                            and message["content"]["status"] == "ok"
                                            for message in imported))
                    else:
                        rejected_alias = execute("unsafe('1 + 1')", protocol)
                        self.assertTrue(any(message["header"]["msg_type"] == "execute_reply"
                                            and message["content"]["status"] == "error"
                                            and message["content"]["ename"] == "CliosightSecurityCheck"
                                            for message in rejected_alias))
                    connection.close()
                    connection = None
            restarted = requests.post(self.url + f"/api/kernels/{kernel_id}/restart",
                                      headers=self.headers, timeout=20)
            restarted.raise_for_status()
            connection = websocket.create_connection(
                self.url.replace("http://", "ws://") + f"/api/kernels/{kernel_id}/channels",
                header=[f"Authorization: token {self.token}"], timeout=20,
            )
            after_restart = execute("unsafe('1 + 1')", "legacy")
            self.assertTrue(any(message["header"]["msg_type"] == "execute_reply"
                                and message["content"]["ename"] == "NameError"
                                for message in after_restart))
        finally:
            if connection is not None:
                connection.close()
            requests.delete(self.url + f"/api/kernels/{kernel_id}", headers=self.headers, timeout=10)

    def test_only_explicitly_configured_interpreter_is_exposed(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(set(managed_jupyter.configured_kernels()), {"python3"})
        with patch.dict(os.environ, {"CLIOSIGHT_GENAI_PYTHON": "relative/python"}):
            with self.assertRaisesRegex(ValueError, "absolute path"):
                managed_jupyter.configured_kernels()
        with patch.dict(os.environ, {"CLIOSIGHT_GENAI_PYTHON": sys.executable}):
            manager = managed_jupyter.CheckedKernelSpecManager()
            self.assertEqual(manager.get_kernel_spec("cliosight-genai").argv[0], sys.executable)
