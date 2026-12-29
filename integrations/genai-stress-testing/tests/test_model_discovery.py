import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cliosight import model_discovery


class ModelDiscoveryTests(unittest.TestCase):
    def test_daily_snapshots_preserve_old_source_on_error(self):
        now = datetime(2026, 12, 28, tzinfo=timezone.utc)
        copilot = AsyncMock(return_value={"one": {"name": "One"}})
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(model_discovery, "copilot_catalog", copilot), \
                patch.object(model_discovery, "local_catalog", return_value={"local": {"digest": "a"}}) as local, \
                patch.object(model_discovery, "registry_catalog", return_value={"old": {"name": "old"}}) as registry:
            path = Path(directory) / "state.json"
            first = model_discovery.refresh(path, now=now)
            self.assertEqual(first["sources"]["copilot"]["changes"]["added"], [])
            model_discovery.refresh(path, now=now + timedelta(hours=23))
            self.assertEqual(copilot.await_count, 1)
            copilot.return_value = {"two": {"name": "Two"}}
            local.side_effect = model_discovery.DiscoveryError("offline")
            registry.return_value = {"new": {"name": "new"}}
            with self.assertLogs("cliosight.model_discovery", level="ERROR"):
                result = model_discovery.refresh(path, now=now + timedelta(days=1))
            self.assertEqual(result["sources"]["copilot"]["changes"]["added"], ["two"])
            self.assertEqual(result["sources"]["copilot"]["changes"]["removed"], ["one"])
            self.assertEqual(result["sources"]["ollama_local"]["status"], "error")
            self.assertEqual(result["sources"]["ollama_local"]["models"]["local"]["digest"], "a")
            self.assertEqual(result["sources"]["ollama_registry"]["changes"]["added"], ["new"])
            self.assertEqual(result["sources"]["ollama_registry"]["changes"]["removed"], [])

    def test_registry_parser_rejects_non_model_and_external_links(self):
        parser = model_discovery._RegistryParser()
        parser.feed('<a href="/library/model-a">a</a><a href="/library/model-a">duplicate</a>'
                    '<a href="https://elsewhere.test/library/model-b">external</a>'
                    '<a href="/library/../unsafe">unsafe</a>')
        self.assertEqual(parser.names, {"model-a"})

    def test_interrupted_refresh_can_retry_after_five_minutes(self):
        now = datetime(2026, 12, 28, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text(json.dumps({"status": "in_progress", "last_attempt": now.isoformat(),
                                        "sources": {}}), encoding="utf-8")
            with patch.object(model_discovery, "copilot_catalog", new=AsyncMock(return_value={"a": {}})) as cloud, \
                    patch.object(model_discovery, "local_catalog", return_value={}), \
                    patch.object(model_discovery, "registry_catalog", return_value={"b": {}}):
                model_discovery.refresh(path, now=now + timedelta(minutes=4))
                cloud.assert_not_awaited()
                state = model_discovery.refresh(path, now=now + timedelta(minutes=5))
            self.assertEqual(state["status"], "ok")
            cloud.assert_awaited_once()

    def test_copilot_discovery_lists_metadata_without_starting_a_model_session(self):
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.get_auth_status = AsyncMock(return_value=SimpleNamespace(is_authenticated=True))
        client.list_models = AsyncMock(return_value=[SimpleNamespace(
            id="model-a", name="Model A", vendor="Vendor", policy=None,
            capabilities=SimpleNamespace(supports=SimpleNamespace(
                tool_calls=True, vision=False, thinking=True)),
        )])
        factory = MagicMock(return_value=client)
        runtime = SimpleNamespace(for_spawned_stdio=MagicMock(return_value="runtime"))
        modules = {"copilot": SimpleNamespace(CopilotClient=factory),
                   "copilot.client": SimpleNamespace(RuntimeConnection=runtime)}
        with patch.object(model_discovery.importlib, "import_module", side_effect=modules.get), \
                patch.object(model_discovery.os.path, "isfile", return_value=True), \
                patch.object(model_discovery.os, "access", return_value=True):
            result = asyncio.run(model_discovery.copilot_catalog())
        self.assertEqual(result["model-a"]["tool_calls"], True)
        self.assertIsNone(result["model-a"]["version"])
        client.list_models.assert_awaited_once()
        client.create_session.assert_not_called()


if __name__ == "__main__":
    unittest.main()
