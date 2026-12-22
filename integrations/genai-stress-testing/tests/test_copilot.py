import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cliosight import llm


class CopilotProvider(unittest.TestCase):
    def test_direct_providers_are_rejected_for_all_roles_before_network(self):
        for role in ("adversary", "critic", "verifier", "dispute", "target"):
            for provider in ("gemini", "anthropic", "openai", "grok"):
                with self.subTest(role=role, provider=provider), \
                        patch.dict(os.environ, {role.upper() + "_PROVIDER": provider}), \
                        patch.object(llm.urllib.request, "build_opener") as network:
                    with self.assertRaisesRegex(llm.LLMError, "Unsupported provider"):
                        llm.complete(role, "prompt")
                    network.assert_not_called()

    def _fake_sdk(self, authenticated=True):
        state = {}

        class FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def send_and_wait(self, prompt, timeout):
                state["prompt"] = prompt
                state["timeout"] = timeout
                return SimpleNamespace(data=SimpleNamespace(content="complete response"))

        class FakeClient:
            def __init__(self, *, mode, runtime, github):
                state["mode"] = mode
                state["runtime"] = runtime
                state["github"] = github

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get_auth_status(self):
                return SimpleNamespace(is_authenticated=authenticated)

            async def create_session(self, **kwargs):
                state["session"] = kwargs
                return FakeSession()

        module = types.ModuleType("copilot")
        module.__path__ = []
        module.CopilotClient = FakeClient
        client_module = types.ModuleType("copilot.client")

        class FakeRuntimeConnection:
            @staticmethod
            def for_spawned_stdio(*, path, args):
                state["cli_path"] = path
                state["runtime_args"] = args
                return "spawned runtime"

        client_module.RuntimeConnection = FakeRuntimeConnection
        return module, client_module, state

    def test_sends_system_and_json_instructions_without_tools(self):
        sdk, client_module, state = self._fake_sdk()
        with patch.dict(sys.modules, {"copilot": sdk, "copilot.client": client_module}), patch.dict(
            os.environ, {"COPILOT_TIMEOUT": "12", "COPILOT_CLI_PATH": sys.executable}
        ):
            result = llm._copilot(
                "auto", "system rules", "user request", 0.0, 0, True
            )

        self.assertEqual(result, "complete response")
        self.assertEqual(state["mode"], "coding-agent")
        self.assertEqual(state["runtime"], "spawned runtime")
        self.assertEqual(state["cli_path"], sys.executable)
        self.assertEqual(state["runtime_args"], ("--no-auto-update",))
        self.assertEqual(state["github"], {"use_logged_in_user": True})
        self.assertEqual(state["session"]["model"], "auto")
        self.assertEqual(state["session"]["tools"], {"available_tools": []})
        self.assertFalse(state["session"]["enable_config_discovery"])
        self.assertIn("system rules", state["prompt"])
        self.assertIn("valid JSON object", state["prompt"])
        self.assertIn("user request", state["prompt"])
        self.assertEqual(state["timeout"], 12.0)

    def test_requires_local_copilot_sign_in(self):
        sdk, client_module, state = self._fake_sdk(authenticated=False)
        with patch.dict(sys.modules, {"copilot": sdk, "copilot.client": client_module}):
            with patch.dict(os.environ, {"COPILOT_CLI_PATH": sys.executable}):
                with self.assertRaisesRegex(llm.LLMError, "copilot login"):
                    llm._copilot("auto", None, "prompt", 0.0, 0, False)

        self.assertNotIn("session", state)

    def test_reports_optional_sdk_setup_when_missing(self):
        with patch.dict(sys.modules, {"copilot": None}):
            with self.assertRaisesRegex(llm.LLMError, "requirements-copilot.txt"):
                llm._copilot("auto", None, "prompt", 0.0, 0, False)

    def test_target_routes_to_copilot(self):
        provider = Mock(return_value="copilot response")
        with patch.dict(os.environ, {"TARGET_PROVIDER": "copilot", "TARGET_MODEL": "auto"}):
            with patch.dict(llm.PROVIDERS, {"copilot": provider}):
                self.assertEqual(llm.complete("target", "prompt"), "copilot response")

        provider.assert_called_once_with("auto", None, "prompt", 0.0, 0, False)

    def test_named_target_model_is_passed_to_copilot_session(self):
        for model in ("gemini-4-hydrogen", "gemini-4-neon", "claude-sonnet-5.5"):
            with self.subTest(model=model):
                sdk, client_module, state = self._fake_sdk()
                with patch.dict(sys.modules, {"copilot": sdk, "copilot.client": client_module}), patch.dict(
                    os.environ, {"TARGET_PROVIDER": "copilot", "TARGET_MODEL": model,
                                 "COPILOT_CLI_PATH": sys.executable}
                ):
                    self.assertEqual(llm.complete("target", "prompt"), "complete response")
                self.assertEqual(state["session"]["model"], model)

