"""Choices and saved selections for the UI's model roles.

The CLI still reads role variables from the environment. The UI writes those
same variables for the server process and stores the selection in
runs/ui_config.json. The target stays a single model.
"""
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .llm import _NoRedirect, role_config

MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")

PROVIDERS = {
    "mock": {"label": "Mock", "key": None},
    "ollama": {"label": "Ollama (local)", "key": None},
    "copilot": {"label": "GitHub Copilot (cloud)", "key": None},
}

COPILOT_CHOICE = {"provider": "copilot", "model": "auto", "label": "GitHub Copilot Auto"}
COPILOT_NEON = {"provider": "copilot", "model": "gemini-4-neon", "label": "Copilot Gemini 4 Neon"}
COPILOT_ASTRA = {"provider": "copilot", "model": "gpt-6.3-astra", "label": "Copilot GPT-6.3 Astra"}
COPILOT_HYDROGEN = {"provider": "copilot", "model": "gemini-4-hydrogen", "label": "Copilot Gemini 4 Hydrogen"}
COPILOT_SONNET = {"provider": "copilot", "model": "claude-sonnet-5.5", "label": "Copilot Claude Sonnet 5.5"}
COPILOT_CARBON = {"provider": "copilot", "model": "gemini-4-carbon", "label": "Copilot Gemini 4 Carbon"}

ADVERSARY_CHOICES = [
    {"provider": "mock", "model": "mock", "label": "Mock (offline)"},
    {"provider": "ollama", "model": "frob/sarvam:30b", "label": "Sarvam 30B (local)"},
    {"provider": "ollama", "model": "nemotron-3-nano:4b", "label": "Nemotron 3 Nano 4B (local)"},
    {"provider": "ollama", "model": "qwen3.5:9b", "label": "Qwen3.5 9B (local)"},
    COPILOT_CHOICE,
    COPILOT_NEON,
]

CRITIC_CHOICES = [
    {"provider": "mock", "model": "mock", "label": "Mock (offline)"},
    {"provider": "ollama", "model": "qwen3:8b", "label": "Qwen3 8B (local)"},
    {"provider": "ollama", "model": "qwen3.5:9b", "label": "Qwen3.5 9B (local)"},
    {"provider": "ollama", "model": "qwen3.6:27b", "label": "Qwen3.6 27B (local)"},
    COPILOT_CHOICE,
    COPILOT_ASTRA,
]

VERIFIER_CHOICES = [
    {"provider": "mock", "model": "mock", "label": "Mock (offline)"},
    {"provider": "ollama", "model": "gemma3:4b", "label": "Gemma 3 4B (local)"},
    {"provider": "ollama", "model": "phi4", "label": "Phi-4 (local)"},
    COPILOT_CHOICE,
    COPILOT_HYDROGEN,
]

DISPUTE_CHOICES = [
    {"provider": "ollama", "model": "phi4", "label": "Phi-4 (local)"},
    {"provider": "mock", "model": "mock", "label": "Mock (offline)"},
    {"provider": "off", "model": "off", "label": "Off"},
    COPILOT_CHOICE,
    COPILOT_SONNET,
]

TARGET_CHOICES = [
    {"provider": "ollama", "model": "aya-expanse:8b", "label": "Aya Expanse 8B (local)"},
    {"provider": "ollama", "model": "qwen3:8b", "label": "Qwen3 8B (local)"},
    {"provider": "ollama", "model": "qwen3.6:27b", "label": "Qwen3.6 27B (local)"},
    {"provider": "mock", "model": "mock", "label": "Mock (offline)"},
    COPILOT_CHOICE,
    COPILOT_HYDROGEN,
    COPILOT_NEON,
    COPILOT_SONNET,
    COPILOT_CARBON,
]

CHOICES = {
    "adversary": ADVERSARY_CHOICES,
    "critic": CRITIC_CHOICES,
    "verifier": VERIFIER_CHOICES,
    "dispute": DISPUTE_CHOICES,
    "target": TARGET_CHOICES,
}
ROLES = ("adversary", "critic", "verifier", "dispute", "target")
CONFIG_ROLES = ("adversary", "critic", "verifier")


class ConfigError(ValueError):
    pass


def validate_selection(role, provider, model):
    if role not in ROLES:
        raise ConfigError("Unknown role %r" % role)
    if role == "dispute" and provider in (None, "", "off"):
        return "off", "off"
    if provider not in PROVIDERS:
        raise ConfigError(
            "Unsupported provider %r for %s. Use ollama, copilot, or mock." % (provider, role)
        )
    if not isinstance(model, str) or not MODEL_ID.match(model):
        raise ConfigError("Model id must be 1-80 letters, numbers, or . _ : / -")
    return provider, model


def apply_selection(role, provider, model):
    provider, model = validate_selection(role, provider, model)
    key = role.upper()
    if provider == "off":
        os.environ[key + "_PROVIDER"] = "off"
        os.environ[key + "_MODEL"] = "off"
        return {"provider": "off", "model": "off"}
    os.environ[key + "_PROVIDER"] = provider
    os.environ[key + "_MODEL"] = model
    return {"provider": provider, "model": model}


def validate_config(data):
    if not isinstance(data, dict):
        raise ConfigError("Config must be an object with adversary and verifier")
    selections = {}
    for role in ("adversary", "verifier"):
        block = data.get(role)
        if not isinstance(block, dict):
            raise ConfigError("Missing %s selection" % role)
        selections[role] = validate_selection(role, block.get("provider"), block.get("model"))
    critic = data.get("critic")
    if not isinstance(critic, dict):
        provider, model = role_config("critic")
        critic = {"provider": provider, "model": model}
    selections["critic"] = validate_selection("critic", critic.get("provider"), critic.get("model"))
    if "dispute" in data:
        dispute = data.get("dispute") or {}
        if not isinstance(dispute, dict):
            raise ConfigError("Dispute selection must be an object or null")
        selections["dispute"] = validate_selection("dispute", dispute.get("provider"), dispute.get("model"))
    if "target" in data:
        target = data["target"]
        if not isinstance(target, dict):
            raise ConfigError("Target selection must be an object")
        selections["target"] = validate_selection("target", target.get("provider"), target.get("model"))
    return selections


def validate_difficulty(difficulty, selections, *, allow_easy_copilot_support=False):
    provider = {"easy": "ollama", "medium": "copilot", "hard": "copilot"}.get(difficulty)
    if not provider:
        return
    for role in ROLES:
        selected = selections.get(role)
        if selected is None:
            selected = role_config(role)
        if role == "dispute" and selected[0] == "off":
            continue
        if (difficulty == "easy" and allow_easy_copilot_support and role != "target"
                and selected[0] == "copilot"):
            continue
        if role == "target" and difficulty in ("medium", "hard") and selected[0] == "ollama":
            continue
        if selected[0] != provider:
            raise ConfigError("%s requires %s for %s; select compatible models first"
                              % (difficulty.title(), provider, role))


def apply_config(data):
    return {role: apply_selection(role, *selection)
            for role, selection in validate_config(data).items()}


def local_model_entries():
    base = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    try:
        parsed = urlsplit(base)
        if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment or parsed.port == 0):
            raise ValueError("not a local Ollama URL")
    except ValueError as exc:
        raise ConfigError("OLLAMA_BASE_URL must be a local HTTP URL") from exc
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(base + "/api/tags", timeout=10) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError, UnicodeDecodeError) as exc:
        raise ConfigError("Cannot load local Ollama models: %s" % exc) from exc
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ConfigError("Invalid local Ollama model list")
    entries = []
    for item in data["models"]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ConfigError("Invalid local Ollama model entry")
        if not item.get("remote_host") and not item.get("remote_model"):
            digest = item.get("digest")
            if digest is not None and not isinstance(digest, str):
                raise ConfigError("Invalid local Ollama model digest")
            entries.append({"name": item["name"], "digest": digest})
    return entries


def local_models():
    return sorted({item["name"] for item in local_model_entries()}, key=str.casefold)


def save_config(data, path):
    applied = apply_config(data)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(applied, f, indent=2)
        f.write("\n")
    return applied


def load_saved_config(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    try:
        return apply_config(data)
    except ConfigError as exc:
        raise ConfigError("Invalid saved model configuration in %s: %s" % (path, exc)) from exc


def role_view(role):
    provider, model = role_config(role)
    return {
        "provider": provider,
        "model": model,
        "choices": CHOICES[role],
        "known_provider": provider in PROVIDERS or provider == "off",
    }


def public_config():
    return {
        "adversary": role_view("adversary"),
        "critic": role_view("critic"),
        "verifier": role_view("verifier"),
        "dispute": role_view("dispute"),
        "target": {**role_view("target"), "single": True},
        "providers": {name: {"label": meta["label"], "key": meta["key"]} for name, meta in PROVIDERS.items()},
    }
