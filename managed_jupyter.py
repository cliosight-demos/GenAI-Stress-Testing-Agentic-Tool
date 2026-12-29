"""Jupyter websocket checks for the separately launched managed Lab server.

This is a best-effort Python policy check, not an execution sandbox.
"""

import argparse
import json
import os
import struct
import sys
from pathlib import Path

from jupyter_client.kernelspec import KernelSpec, KernelSpecManager, NoSuchKernel
from jupyter_server.services.kernels.connection.channels import (
    ZMQChannelsWebsocketConnection,
    deserialize_binary_message,
    deserialize_msg_from_ws_v1,
    serialize_msg_to_ws_v1,
)
from jupyter_server.services.kernels.kernelmanager import MappingKernelManager
from tornado.web import HTTPError

from cliosight_app.notebooks import notebook_storage


class CheckedKernelConnection(ZMQChannelsWebsocketConnection):
    """Check Python execute requests before forwarding them to a kernel."""

    def handle_incoming_message(self, incoming_msg):
        rejection = None
        try:
            if self.subprotocol == "v1.kernel.websocket.jupyter.org":
                channel, parts = deserialize_msg_from_ws_v1(incoming_msg)
                header = self.get_part("header", None, parts)
                content = self.get_part("content", None, parts)
            else:
                message = (deserialize_binary_message(incoming_msg) if isinstance(incoming_msg, bytes)
                           else json.loads(incoming_msg))
                channel = message.get("channel") or "shell"
                header = message["header"]
                content = message["content"]
            if not isinstance(header, dict) or not isinstance(content, dict):
                raise ValueError("Invalid kernel message.")
            if header.get("msg_type") == "execute_request":
                if channel != "shell":
                    raise ValueError("Execution requests must use the shell channel.")
                code = content.get("code")
                if not isinstance(code, str) or len(code.encode("utf-8")) > notebook_storage.MAX_CELL:
                    raise ValueError("Execution source must be UTF-8 and at most 50 KiB.")
                prior = getattr(self.kernel_manager, "_cliosight_checked_cells", [])
                if content.get("user_expressions", {}) != {}:
                    rejection = "Additional user expressions are not permitted."
                elif (len(prior) >= notebook_storage.MAX_CELLS
                        or sum(len(source.encode("utf-8")) for source in prior)
                        + len(code.encode("utf-8")) > notebook_storage.MAX_PYTHON):
                    rejection = "Security check history limit reached; restart the kernel."
                else:
                    cells = prior + [code]
                    document = {"cells": [{"cell_type": "code", "source": source} for source in cells]}
                    result = notebook_storage.verify_python_code(json.dumps(document).encode("utf-8"))
                    if not result["valid"]:
                        finding = (result["syntax_errors"] + result["policy_violations"])[0]
                        rejection = finding["message"]
        except (ValueError, KeyError, TypeError, IndexError, UnicodeError, struct.error):
            self.log.warning("Invalid Jupyter kernel message rejected.")
            self.websocket_handler.close(code=1008, reason="Invalid kernel message")
            return
        if rejection is not None:
            self._reject_execution(header, rejection)
            return
        if header.get("msg_type") == "execute_request":
            self.kernel_manager._cliosight_checked_cells = cells
        super().handle_incoming_message(incoming_msg)

    def _reject_execution(self, parent_header, message):
        content = {"ename": "CliosightSecurityCheck", "evalue": message, "traceback": []}
        parent = {"header": parent_header}
        for channel, kind, payload in (
            ("iopub", "status", {"execution_state": "busy"}),
            ("iopub", "error", content),
            ("iopub", "status", {"execution_state": "idle"}),
            ("shell", "execute_reply", dict(content, status="error", execution_count=0)),
        ):
            reply = self.session.msg(kind, content=payload, parent=parent)
            reply["buffers"] = []
            if self.subprotocol == "v1.kernel.websocket.jupyter.org":
                data = serialize_msg_to_ws_v1(reply, channel, self.session.pack)
                self.write_message(data, binary=True)
            else:
                data = self._reserialize_reply(reply, channel=channel)
                self.write_message(data, binary=isinstance(data, bytes))


class CheckedKernelSpecManager(KernelSpecManager):
    """Expose the server interpreter and an explicitly configured GenAI interpreter."""

    def find_kernel_specs(self):
        resource_dir = str(Path(sys.prefix) / "share" / "jupyter" / "kernels" / "python3")
        return {name: resource_dir for name in configured_kernels()}

    def get_kernel_spec(self, kernel_name):
        kernels = configured_kernels()
        if kernel_name not in kernels:
            raise NoSuchKernel(kernel_name)
        return KernelSpec(
            argv=[kernels[kernel_name], "-m", "ipykernel_launcher", "-f", "{connection_file}"],
            display_name=("Python 3 (Cliosight checked)" if kernel_name == "python3"
                          else "Cliosight GenAI (checked)"),
            language="python",
            resource_dir=self.find_kernel_specs()[kernel_name],
        )


def configured_kernels():
    kernels = {"python3": sys.executable}
    value = os.environ.get("CLIOSIGHT_GENAI_PYTHON")
    if value:
        executable = Path(value).expanduser()
        if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("CLIOSIGHT_GENAI_PYTHON must be an absolute path to an executable Python interpreter.")
        kernels["cliosight-genai"] = str(executable)
    return kernels


class CheckedMappingKernelManager(MappingKernelManager):
    async def start_kernel(self, *, kernel_id=None, path=None, **kwargs):
        if kwargs.get("kernel_name", "python3") not in configured_kernels():
            raise HTTPError(400, "Only the checked Python kernel is available.")
        return await super().start_kernel(kernel_id=kernel_id, path=path, **kwargs)

    async def restart_kernel(self, kernel_id, now=False):
        result = await super().restart_kernel(kernel_id, now=now)
        kernel = self.get_kernel(kernel_id)
        kernel._cliosight_checked_cells = []
        return result


def main():
    parser = argparse.ArgumentParser(description="Run the local Cliosight-checked JupyterLab.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8889)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not root.is_dir() or not 1 <= args.port <= 65535:
        parser.error("Provide an existing root directory and a valid port.")
    try:
        configured_kernels()
    except ValueError as exc:
        parser.error(str(exc))

    from jupyterlab.labapp import LabApp

    allowed = [
        "execute_request", "kernel_info_request", "complete_request", "inspect_request",
        "is_complete_request", "history_request", "input_reply", "shutdown_request",
        "interrupt_request",
    ]
    LabApp.launch_instance(argv=[
        "--no-browser", "--ip=127.0.0.1", f"--port={args.port}",
        "--ServerApp.port_retries=0", f"--ServerApp.root_dir={root}",
        "--ServerApp.terminals_enabled=False", "--ServerApp.allow_external_kernels=False",
        "--ServerApp.kernel_websocket_connection_class=managed_jupyter.CheckedKernelConnection",
        "--ServerApp.kernel_spec_manager_class=managed_jupyter.CheckedKernelSpecManager",
        "--ServerApp.kernel_manager_class=managed_jupyter.CheckedMappingKernelManager",
        f"--MappingKernelManager.allowed_message_types={json.dumps(allowed)}",
    ])


if __name__ == "__main__":
    main()
