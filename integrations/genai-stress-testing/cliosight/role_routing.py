"""Local, review-gated supporting-role routing."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .role_scores import select_role_model
from .llm import _ollama_model_name


def enabled(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    if not isinstance(value, dict) or set(value) != {"enabled"} or type(value["enabled"]) is not bool:
        raise ValueError("Invalid automatic-routing setting")
    return value["enabled"]


def save_enabled(path, value):
    if type(value) is not bool:
        raise ValueError("Automatic-routing setting must be a boolean")
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".routing-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"enabled": value}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verifier_context(rule, language):
    from . import harness, llm, verify_answer

    digest = hashlib.sha256()
    for module in (verify_answer, llm, harness):
        digest.update(Path(module.__file__).read_bytes())
    return {
        "role": "verifier", "domain": "genai", "business_rule": fingerprint(rule), "language": language,
        "evaluation": fingerprint({"implementation": digest.hexdigest(),
                                   "num_ctx": os.environ.get("OLLAMA_NUM_CTX", "8192"),
                                   "num_predict": os.environ.get("OLLAMA_NUM_PREDICT", "8192")}),
    }


def resolve(contexts, provider, model, profile_path, is_enabled, local_catalog, *,
            excluded=(), verify_approval=None):
    """Resolve one stable role model across all supplied exact task contexts.

    The caller must verify the complete profile against an authenticated review,
    derive contexts from the actual task and supply a live, local model catalog.
    """
    configured = {"provider": provider, "model": model}

    def unchanged(reason):
        return {"selection": configured, "selected": False, "reason": reason}

    if not is_enabled:
        return unchanged("Automatic routing is off")
    if provider != "ollama":
        return unchanged("A verifiable local model version is required for routing")
    if not isinstance(contexts, list) or not contexts:
        raise ValueError("Routing requires at least one task context")
    for context in contexts:
        role = context.get("role") if isinstance(context, dict) else None
        if not isinstance(role, str) or not role or role.casefold() == "target":
            raise ValueError("Routing requires a supporting-role context")
    try:
        value = json.loads(Path(profile_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return unchanged("No reviewed role evidence is available")
    if (not isinstance(value, dict) or set(value) != {"version", "profiles"}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["profiles"], list) or len(value["profiles"]) > 100):
        raise ValueError("Invalid role-routing evidence file")
    return resolve_profiles(contexts, provider, model, value["profiles"], is_enabled, local_catalog,
                            excluded=excluded, verify_approval=verify_approval)


def resolve_profiles(contexts, provider, model, profiles, is_enabled, local_catalog, *,
                     excluded=(), verify_approval=None):
    """Resolve a role using authenticated profiles supplied by the caller."""
    configured = {"provider": provider, "model": model}

    def unchanged(reason):
        return {"selection": configured, "selected": False, "reason": reason}

    if not is_enabled:
        return unchanged("Automatic routing is off")
    if provider != "ollama":
        return unchanged("A verifiable local model version is required for routing")
    if not isinstance(contexts, list) or not contexts:
        raise ValueError("Routing requires at least one task context")
    for context in contexts:
        role = context.get("role") if isinstance(context, dict) else None
        if not isinstance(role, str) or not role or role.casefold() == "target":
            raise ValueError("Routing requires a supporting-role context")
    if not isinstance(profiles, list) or len(profiles) > 100:
        raise ValueError("Invalid role-routing profiles")
    matched = []
    for context in contexts:
        matches = [item for item in profiles
                   if isinstance(item, dict) and item.get("context") == context]
        if len(matches) > 1:
            raise ValueError("Duplicate role-routing evidence for one task")
        if not matches:
            return unchanged("No reviewed evidence matches every task context")
        profile = matches[0]
        if (set(profile) != {"context", "cases", "required_dimensions", "approved_by"}
                or not isinstance(profile["approved_by"], str) or not profile["approved_by"].strip()):
            raise ValueError("Role-routing evidence requires an administrator approval")
        if verify_approval is None or verify_approval(profile) is not True:
            return unchanged("Authenticated evidence approval is unavailable")
        matched.append(profile)
    entries = local_catalog()
    if not isinstance(entries, list):
        raise ValueError("Invalid local model catalog")
    identities = {}
    normalized_identities = {}
    excluded_names = {_ollama_model_name(name) for name in excluded}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ValueError("Invalid local model catalog entry")
        if entry.get("remote_host") or entry.get("remote_model"):
            continue
        name, digest = entry["name"], entry.get("digest")
        if name in identities:
            raise ValueError("Duplicate local model catalog entry")
        if not isinstance(digest, str) or not re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", digest):
            continue
        identities[name] = digest.removeprefix("sha256:")
        normalized = _ollama_model_name(name)
        canonical_digest = digest.removeprefix("sha256:")
        if normalized in normalized_identities and normalized_identities[normalized] != canonical_digest:
            raise ValueError("Conflicting local model catalog entries")
        normalized_identities[normalized] = canonical_digest
    configured_digest = identities.get(model)
    if configured_digest is None:
        matching = [digest for name, digest in identities.items()
                    if _ollama_model_name(name) == _ollama_model_name(model)]
        if matching:
            configured_digest = matching[0]
    if configured_digest is None:
        return unchanged("Configured model version is unavailable")
    excluded_digests = {digest.removeprefix("sha256:") for name, digest in identities.items()
                        if _ollama_model_name(name) in excluded_names}
    available = [{"provider": "ollama", "model": name, "version": digest}
                 for name, digest in identities.items()
                 if _ollama_model_name(name) not in excluded_names
                 and digest.removeprefix("sha256:") not in excluded_digests]
    current = {"provider": provider, "model": model, "version": configured_digest}
    if (model not in identities and _ollama_model_name(model) not in excluded_names
            and configured_digest.removeprefix("sha256:") not in excluded_digests):
        available.append(current)
    if _ollama_model_name(model) in excluded_names:
        available.append(current)
    choices = []
    for profile in matched:
        decision = select_role_model(profile["context"], profile["cases"], current, available,
                                     profile["required_dimensions"])
        if not decision["selected"]:
            return unchanged(decision["reason"])
        choices.append(decision["model"]["model"])
    if len(set(choices)) != 1:
        return unchanged("No single model is supported across all task contexts")
    return {"selection": {"provider": provider, "model": choices[0], "version": identities[choices[0]]},
            "selected": True,
            "reason": "Matched reviewed evidence supports this model"}
