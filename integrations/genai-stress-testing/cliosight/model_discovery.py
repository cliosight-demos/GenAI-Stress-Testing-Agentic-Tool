"""Refresh model-catalog metadata without running or downloading models."""

import argparse
import asyncio
import errno
import fcntl
import importlib
import json
import logging
import os
import re
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from . import models
from .llm import _NoRedirect


LOGGER = logging.getLogger("cliosight.model_discovery")
INTERVAL = timedelta(days=1)
REGISTRY_URL = "https://ollama.com/search?o=newest"
MODEL_PATH = re.compile(r"/library/([a-z0-9][a-z0-9._-]{0,79})\Z")


class DiscoveryError(RuntimeError):
    pass


class _RegistryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href")
        match = MODEL_PATH.fullmatch(href) if isinstance(href, str) else None
        if match:
            self.names.add(match.group(1))


def registry_catalog():
    request = urllib.request.Request(REGISTRY_URL, headers={"User-Agent": "Cliosight-model-discovery/1"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=15) as response:
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise DiscoveryError("Ollama catalog response exceeded the size limit")
    parser = _RegistryParser()
    parser.feed(body.decode("utf-8"))
    if not parser.names:
        raise DiscoveryError("Ollama catalog did not contain recognizable models")
    return {name: {"name": name} for name in sorted(parser.names)}


def local_catalog():
    result = {}
    for item in models.local_model_entries():
        name = item["name"]
        if name in result:
            raise DiscoveryError("Ollama returned duplicate local model names")
        result[name] = item
    return result


async def copilot_catalog():
    try:
        CopilotClient = getattr(importlib.import_module("copilot"), "CopilotClient")
        RuntimeConnection = getattr(importlib.import_module("copilot.client"), "RuntimeConnection")
    except (ImportError, AttributeError) as exc:
        raise DiscoveryError("The Copilot SDK is not installed in the GenAI environment") from exc
    cli = os.environ.get("COPILOT_CLI_PATH") or os.path.expanduser("~/.local/bin/copilot")
    if not os.path.isfile(cli) or not os.access(cli, os.X_OK):
        raise DiscoveryError("The Copilot CLI is not available")
    async with CopilotClient(
        mode="coding-agent",
        runtime=RuntimeConnection.for_spawned_stdio(path=cli, args=("--no-auto-update",)),
        github={"use_logged_in_user": True},
    ) as client:
        auth = await client.get_auth_status()
        if not auth.is_authenticated:
            raise DiscoveryError("The Copilot CLI is not signed in")
        entries = await client.list_models()
    result = {}
    for entry in entries:
        model_id = getattr(entry, "id", None)
        name = getattr(entry, "name", None)
        vendor = getattr(entry, "vendor", None)
        if (not isinstance(model_id, str) or not models.MODEL_ID.fullmatch(model_id)
                or not isinstance(name, str) or not name.strip()
                or (vendor is not None and not isinstance(vendor, str)) or model_id in result):
            raise DiscoveryError("Copilot returned invalid model metadata")
        supports = getattr(getattr(entry, "capabilities", None), "supports", None)
        policy = getattr(getattr(entry, "policy", None), "state", None)
        result[model_id] = {
            "id": model_id, "name": name, "vendor": vendor,
            "policy": str(policy) if policy is not None else None,
            "tool_calls": getattr(supports, "tool_calls", None),
            "vision": getattr(supports, "vision", None),
            "thinking": getattr(supports, "thinking", None),
            "version": None,
        }
    if not result:
        raise DiscoveryError("Copilot returned an empty model catalog")
    return dict(sorted(result.items()))


def _write(path, value):
    fd, temporary = tempfile.mkstemp(prefix=".model-discovery-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def snapshot_path():
    instance = os.environ.get("CLIOSIGHT_INSTANCE", Path(__file__).resolve().parents[3] / "instance")
    return Path(instance) / "model-discovery.json"


def copilot_choices(path, *, now=None):
    """Read the worker's SDK snapshot without starting a model or a refresh."""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise DiscoveryError("Copilot catalog is not available yet. Start the automation worker.") from exc
    if not isinstance(state, dict) or not isinstance(state.get("sources"), dict):
        raise DiscoveryError("Invalid saved model-discovery state")
    source = state["sources"].get("copilot")
    if not isinstance(source, dict) or not isinstance(source.get("models"), dict) or not source["models"]:
        raise DiscoveryError("Copilot discovery has no successful catalog. Check automation worker logs.")
    try:
        last_success = datetime.fromisoformat(source["last_success"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DiscoveryError("Invalid Copilot discovery timestamp") from exc
    if last_success.utcoffset() is None or source.get("status") not in ("ok", "error"):
        raise DiscoveryError("Invalid Copilot discovery status or timestamp")
    choices = []
    for model_id, entry in source["models"].items():
        if (not isinstance(model_id, str) or not models.MODEL_ID.fullmatch(model_id)
                or not isinstance(entry, dict) or entry.get("id") != model_id
                or not isinstance(entry.get("name"), str) or not entry["name"].strip()
                or (entry.get("policy") is not None and not isinstance(entry["policy"], str))):
            raise DiscoveryError("Invalid model in the saved Copilot catalog")
        if str(entry.get("policy")).rsplit(".", 1)[-1].lower() == "disabled":
            continue
        choices.append({"provider": "copilot", "model": model_id, "label": entry["name"]})
    if not choices:
        raise DiscoveryError("The Copilot catalog has no enabled models for this account.")
    error = ""
    status = source["status"]
    if status == "error":
        error = "Copilot discovery failed; showing the last successful catalog. Check worker logs."
    elif (now or datetime.now(timezone.utc)) - last_success >= INTERVAL:
        status = "stale"
        error = "Copilot catalog is over 24 hours old. Check that the automation worker is running."
    return {"models": sorted(choices, key=lambda choice: choice["model"]), "status": status,
            "last_success": source["last_success"], "error": error}


def refresh(path, *, now=None):
    """Refresh each source at most once daily, retaining the last successful snapshot."""
    path = Path(path)
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("Discovery time must include a timezone")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return {"status": "already_running"}
            raise
        try:
            with path.open(encoding="utf-8") as stream:
                state = json.load(stream)
        except FileNotFoundError:
            state = {"sources": {}}
        if not isinstance(state, dict) or not isinstance(state.get("sources"), dict):
            raise DiscoveryError("Invalid saved model-discovery state")
        last_attempt = state.get("last_attempt")
        if last_attempt is not None:
            if state.get("status") not in ("in_progress", "ok", "partial", "error"):
                raise DiscoveryError("Invalid saved model-discovery status")
            previous = datetime.fromisoformat(last_attempt)
            if previous.utcoffset() is None:
                raise DiscoveryError("Invalid saved model-discovery time")
            delay = timedelta(minutes=5) if state["status"] == "in_progress" else INTERVAL
            if now - previous < delay:
                return state
        state["last_attempt"] = now.isoformat()
        state["status"] = "in_progress"
        _write(path, state)
        sources = {
            "copilot": lambda: asyncio.run(asyncio.wait_for(copilot_catalog(), timeout=45)),
            "ollama_local": local_catalog,
            "ollama_registry": registry_catalog,
        }
        for name, collect in sources.items():
            saved = state["sources"].get(name, {})
            try:
                current = collect()
            except Exception as exc:
                LOGGER.exception("Model discovery failed for %s", name)
                state["sources"][name] = {**saved, "status": "error", "last_attempt": now.isoformat(),
                                          "error": str(exc) or type(exc).__name__}
                _write(path, state)
                continue
            previous = saved.get("models")
            if previous is not None and not isinstance(previous, dict):
                raise DiscoveryError("Invalid saved catalog for " + name)
            changes = {"added": [], "updated": [], "removed": []}
            if previous is not None:
                changes["added"] = sorted(current.keys() - previous.keys())
                changes["updated"] = sorted(
                    key for key in current.keys() & previous.keys() if current[key] != previous[key])
                if name != "ollama_registry":
                    changes["removed"] = sorted(previous.keys() - current.keys())
            state["sources"][name] = {"status": "ok", "last_attempt": now.isoformat(),
                                      "last_success": now.isoformat(), "models": current, "changes": changes}
            _write(path, state)
        statuses = [state["sources"][name]["status"] for name in sources]
        state["status"] = ("ok" if all(status == "ok" for status in statuses)
                           else "partial" if "ok" in statuses else "error")
        _write(path, state)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    state = refresh(args.state)
    if any(source.get("status") == "error" for source in state.get("sources", {}).values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
