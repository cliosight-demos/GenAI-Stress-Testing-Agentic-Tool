"""Server-wide local model settings shared by the app and worker."""

import json
import os
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
AGENT_CONFIG = Path(__file__).resolve().parent / "agent_models.json"
FIELDS = {"provider", "primary_model", "reviewer_model", "automation_model"}


class ModelConfigError(RuntimeError):
    """The server's AI model settings could not be read."""


def _validate(config, fields):
    if not isinstance(config, dict) or set(config) != fields or config.get("provider") != "ollama":
        raise ValueError("Invalid model configuration fields or provider.")
    for key in fields - {"provider"}:
        value = config[key]
        if not isinstance(value, str) or not value.strip() or len(value) > 100 or value != value.strip():
            raise ValueError(f"{key} must be a model name of 1-100 characters without surrounding whitespace.")
    return config


def _path():
    return Path(os.environ.get("CLIOSIGHT_INSTANCE", ROOT / "instance")) / "ai-models.json"


def _saved():
    try:
        text = _path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ModelConfigError("The server model configuration cannot be read.") from exc
    except UnicodeError as exc:
        raise ModelConfigError("The server model configuration is invalid.") from exc
    try:
        return _validate(json.loads(text), FIELDS)
    except (ValueError, UnicodeError) as exc:
        raise ModelConfigError("The server model configuration is invalid.") from exc


def _agent_defaults():
    try:
        config = _validate(json.loads(AGENT_CONFIG.read_text(encoding="utf-8")),
                           {"provider", "primary_model", "reviewer_model"})
    except (OSError, ValueError, UnicodeError) as exc:
        raise ModelConfigError("The agent model configuration cannot be read or is invalid.") from exc
    return config["primary_model"], config["reviewer_model"]


def agent_models():
    saved = _saved()
    if saved is not None:
        return saved["primary_model"], saved["reviewer_model"]
    return _agent_defaults()


def _automation_default():
    name = os.environ.get("CLIOSIGHT_OLLAMA_MODEL", "nemotron-3-nano:4b").strip()
    if not name or len(name) > 100:
        raise ModelConfigError("CLIOSIGHT_OLLAMA_MODEL must name an installed local model.")
    return name


def automation_model():
    saved = _saved()
    if saved is not None:
        return saved["automation_model"]
    return _automation_default()


def current():
    saved = _saved()
    if saved is not None:
        return saved
    primary, reviewer = _agent_defaults()
    return {"provider": "ollama", "primary_model": primary, "reviewer_model": reviewer,
            "automation_model": _automation_default()}


def discovery_status():
    path = _path().with_name("model-discovery.json")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"status": "not_run", "sources": {}}
    except (OSError, ValueError, UnicodeError) as exc:
        raise ModelConfigError("The model discovery status cannot be read.") from exc
    if (not isinstance(value, dict) or value.get("status") not in ("in_progress", "ok", "partial", "error")
            or not isinstance(value.get("sources"), dict)):
        raise ModelConfigError("The model discovery status is invalid.")
    return value


def save(config):
    _validate(config, FIELDS)
    path = _path()
    fd, temporary = tempfile.mkstemp(prefix=".ai-models-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(config, file, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
