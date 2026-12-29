"""Minimal stdlib LLM clients. Roles are configured through environment variables.

The default roles use local Ollama models. The optional dispute audit is off.
Environment variables can explicitly override providers and model IDs.
The target is one model, not a queue. Any role can use an offline mock.
"""
import asyncio
import hashlib
import importlib
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

DEFAULTS = {
    "adversary": ("ollama", "frob/sarvam:30b"),
    "critic": ("ollama", "qwen3:8b"),
    "verifier": ("ollama", "gemma3:4b"),
    "dispute": ("off", "off"),
    "target": ("ollama", "aya-expanse:8b"),
}


class LLMError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ollama_model_name(name):
    name = name.lower()
    return name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"


def _ollama(model, system, prompt, temperature, seed, json_mode):
    """Local Ollama server. No API key. One model is loaded at a time."""
    base = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    try:
        parsed = urlsplit(base)
        if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment or parsed.port == 0):
            raise ValueError("not a local Ollama URL")
    except ValueError as exc:
        raise LLMError("OLLAMA_BASE_URL must be a local HTTP URL") from exc
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(base + "/api/tags", timeout=10) as response:
            tags = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError, UnicodeDecodeError) as exc:
        raise LLMError("Cannot list local Ollama models: %s" % exc) from exc
    if not isinstance(tags, dict) or not isinstance(tags.get("models"), list):
        raise LLMError("Invalid local Ollama model list")
    matches = [
        item for item in tags["models"]
        if isinstance(item, dict) and isinstance(item.get("name"), str)
        and _ollama_model_name(item["name"]) == _ollama_model_name(model)
    ]
    if not matches:
        raise LLMError("Ollama model %r is not downloaded locally; use ollama pull" % model)
    if any(item.get("remote_host") or item.get("remote_model") for item in matches):
        raise LLMError("Ollama model %r is remote; use a downloaded local model" % model)
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    num_predict = int(os.environ.get("OLLAMA_NUM_PREDICT", "8192"))
    if num_predict <= 0:
        raise LLMError("OLLAMA_NUM_PREDICT must be a positive integer")
    num_ctx = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))
    if num_ctx <= 0:
        raise LLMError("OLLAMA_NUM_CTX must be a positive integer")
    options = {"temperature": temperature, "num_predict": num_predict, "num_ctx": num_ctx}
    if seed is not None:
        options["seed"] = seed
    body = {"model": model, "messages": messages, "stream": True, "think": False, "options": options}
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request(
        base + "/api/chat", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    started = time.monotonic()
    last_progress = started
    parts = []
    length = 0
    print("Ollama %s: waiting for streamed response..." % model, flush=True)
    try:
        with opener.open(req, timeout=900) as response:
            for line in response:
                try:
                    chunk = json.loads(line)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise LLMError("Invalid Ollama stream from %s: %s" % (model, exc)) from exc
                if not isinstance(chunk, dict):
                    raise LLMError("Invalid Ollama stream from %s: expected an object" % model)
                if "error" in chunk:
                    raise LLMError("Ollama %s error: %s" % (model, chunk["error"]))
                message = chunk.get("message")
                if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                    raise LLMError("Invalid Ollama stream from %s: missing message content" % model)
                part = message["content"]
                length += len(part)
                if length > 4_000_000:
                    raise LLMError("Ollama %s response exceeded the size limit" % model)
                parts.append(part)
                now = time.monotonic()
                if now - last_progress >= 15:
                    print("Ollama %s: %d characters received in %.1f seconds"
                          % (model, length, now - started), flush=True)
                    last_progress = now
                if chunk.get("done") is True:
                    if chunk.get("done_reason") == "length":
                        raise LLMError("Ollama %s response was truncated" % model)
                    print("Ollama %s: completed in %.1f seconds; %s output tokens"
                          % (model, now - started, chunk.get("eval_count", "unknown")), flush=True)
                    return "".join(parts)
    except urllib.error.HTTPError as exc:
        raise LLMError("HTTP %s from Ollama %s: %s" % (exc.code, model, exc.read().decode()[:300])) from exc
    except urllib.error.URLError as exc:
        raise LLMError("Cannot reach Ollama %s: %s" % (model, exc.reason)) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise LLMError("Ollama %s timed out after %.1f seconds; %d characters received"
                       % (model, time.monotonic() - started, length)) from exc
    raise LLMError("Ollama %s stream ended before completion" % model)


def _copilot(model, system, prompt, _temperature, _seed, json_mode):
    """Use the local Copilot account without tools; sampling is controlled by Copilot."""
    try:
        copilot_sdk = importlib.import_module("copilot")
        CopilotClient = getattr(copilot_sdk, "CopilotClient")
        runtime_module = importlib.import_module("copilot.client")
        RuntimeConnection = getattr(runtime_module, "RuntimeConnection")
    except (ImportError, AttributeError) as exc:
        raise LLMError(
            "GitHub Copilot requires the optional SDK in Python 3.11+: "
            "install requirements-copilot.txt and run the app with that environment."
        ) from exc

    cli_path = os.environ.get("COPILOT_CLI_PATH") or os.path.expanduser("~/.local/bin/copilot")
    if not os.path.isfile(cli_path) or not os.access(cli_path, os.X_OK):
        raise LLMError(
            "GitHub Copilot CLI was not found or is not executable at %s; "
            "install it or set COPILOT_CLI_PATH." % cli_path
        )

    try:
        timeout = float(os.environ.get("COPILOT_TIMEOUT", "1800"))
    except ValueError as exc:
        raise LLMError("COPILOT_TIMEOUT must be a positive number of seconds") from exc
    if not 0 < timeout < float("inf"):
        raise LLMError("COPILOT_TIMEOUT must be a positive number of seconds")

    parts = []
    if system:
        parts.append("System instructions:\n" + system)
    if json_mode:
        parts.append("Output format: Return one valid JSON object with no markdown or surrounding text.")
    parts.append("User request:\n" + prompt)
    request = "\n\n".join(parts)

    async def complete_with_copilot():
        async with CopilotClient(
            mode="coding-agent",
            runtime=RuntimeConnection.for_spawned_stdio(
                path=cli_path,
                args=("--no-auto-update",),
            ),
            github={"use_logged_in_user": True},
        ) as client:
            auth = await client.get_auth_status()
            if not auth.is_authenticated:
                raise LLMError(
                    "GitHub Copilot is not signed in. Run `~/.local/bin/copilot login` "
                    "in a terminal, then retry."
                )
            session = await client.create_session(
                model=model,
                enable_config_discovery=False,
                inference={"reasoning_summary": "none"},
                tools={"available_tools": []},
            )
            async with session:
                response = await session.send_and_wait(request, timeout=timeout)

        content = getattr(getattr(response, "data", None), "content", None)
        if not isinstance(content, str) or not content.strip():
            raise LLMError("GitHub Copilot returned no assistant message")
        return content

    try:
        return asyncio.run(complete_with_copilot())
    except LLMError:
        raise
    except TimeoutError as exc:
        raise LLMError("GitHub Copilot timed out after %s seconds" % timeout) from exc
    except Exception as exc:
        raise LLMError("GitHub Copilot request failed: %s" % exc) from exc


def _mock(model, system, prompt, temperature, seed, json_mode):
    """Offline stand-ins for quick testing. Generate and verifier return mock JSON; target gets the 500 boundary wrong unless the task is English."""

    if "DRAFT_JSON:" in prompt and "END_DRAFT" in prompt:
        raw = prompt.split("DRAFT_JSON:", 1)[1].split("END_DRAFT", 1)[0].strip()
        try:
            draft = json.loads(raw)
        except json.JSONDecodeError:
            return json.dumps({"notes": ["mock critic could not read the draft"]})
        kept = {key: draft[key] for key in ("facts", "function_name", "tests", "questions", "tasks") if key in draft}
        kept["notes"] = ["mock critic left the draft unchanged"]
        return json.dumps(kept)

    # Fact verifier (from verify_answer.py)
    if "strict fact verifier" in prompt:
        facts = prompt.split("REQUIRED FACTS:\n")[1].split("\n\nANSWER:\n")[0].splitlines()
        answer = prompt.split("\n\nANSWER:\n")[1]
        nums = lambda s: set(re.findall(r"\d+", s.replace(",", "")))
        out = [{"fact": f[2:], "present": nums(f) <= nums(answer), "evidence": "mock number match"} for f in facts]
        return json.dumps({"facts": out, "unsupported_claims": []})

    if prompt.startswith("Analyze these test failures for the rule:"):
        return json.dumps({"root_cause": "mock boundary error", "fixable": True,
                           "hypothesis": "Check the boundary.", "affected_langs": []})
    if prompt.startswith("You are testing rule:"):
        return json.dumps({"focus": "Test the exact boundary at 500.", "rationale": "Mock boundary focus."})
    if prompt.startswith("The model is failing on rule:"):
        return json.dumps({"approach": "boundary check", "prompt_addition": "Check the boundary.",
                           "explanation": "Mock prompt-only mitigation."})
    
    # Test author (adversary, from adversary.py)
    if "test author for a multilingual GenAI stress-testing tool" in prompt:
        root = Path(__file__).resolve().parents[1]
        try:
            reference = json.loads((root / "examples/late_fee_reference.json").read_text(encoding="utf-8"))
            source = (root / "rules/late_fee_calculator.md").read_bytes()
        except (OSError, ValueError, KeyError) as exc:
            raise LLMError("Cannot load the offline late-fee reference: %s" % exc)
        rule = prompt.partition("SOURCE RULE:\n")[2].split(
            "\n\nFOCUS: Generate tests that specifically check:", 1
        )[0].rstrip("\n")
        if hashlib.sha256(source).hexdigest() != reference.get("source_sha256") or rule != source.decode("utf-8").rstrip("\n"):
            raise LLMError(
                "The offline mock drafter only supports the unchanged illustrative late-fee rule; "
                "select late_fee_calculator.md. It cannot generate tests for other rules."
            )
        return json.dumps({
            "facts": [
                "A balance up to and including 100 has a fee of 0.",
                "A balance above 100 up to and including 500 has a fee of 100.",
                "A balance above 500 up to and including 5000 has a fee of 500.",
                "A balance above 5000 up to and including 10000 has a fee of 750.",
                "A balance above 10000 has a fee of 1000.",
            ],
            "function_name": "late_fee",
            "tests": [
                {"args": [0], "expected": 0},
                {"args": [50], "expected": 0},
                {"args": [100], "expected": 0},
                {"args": [101], "expected": 100},
                {"args": [250], "expected": 100},
                {"args": [500], "expected": 100},
                {"args": [501], "expected": 500},
                {"args": [1000], "expected": 500},
                {"args": [5000], "expected": 500},
                {"args": [5001], "expected": 750},
                {"args": [10000], "expected": 750},
                {"args": [10001], "expected": 1000},
            ],
            "questions": {
                "en": "If the minimum payment is missed, what late fee applies in each statement balance bracket?",
                "hi": "न्यूनतम भुगतान छूटने पर स्टेटमेंट की बकाया राशि के हर स्लैब में विलंब शुल्क कितना है?",
                "kn": "ಕನಿಷ್ಠ ಪಾವತಿ ತಪ್ಪಿದರೆ ಸ್ಟೇಟ್‌ಮೆಂಟ್ ಬಾಕಿಯ ಪ್ರತಿ ಸ್ಲ್ಯಾಬ್‌ನಲ್ಲಿ ವಿಳಂಬ ಶುಲ್ಕ ಎಷ್ಟು?",
                "hinglish": "Minimum payment miss hone par statement balance ke har slab mein late fee kya hai?",
                "kannlish": "Minimum payment miss aadaga statement balance na prati slab ge late fee eshtu?"
            },
            "tasks": {
                "en": "For a missed minimum payment, write late_fee(outstanding_balance) in Python to return the late fee in rupees as an int using the statement balance.",
                "hi": "न्यूनतम भुगतान छूटने पर स्टेटमेंट की बकाया राशि से विलंब शुल्क रुपये में int लौटाने वाला Python फ़ंक्शन late_fee(outstanding_balance) लिखें।",
                "kn": "ಕನಿಷ್ಠ ಪಾವತಿ ತಪ್ಪಿದಾಗ ಸ್ಟೇಟ್‌ಮೆಂಟ್ ಬಾಕಿಯಿಂದ ವಿಳಂಬ ಶುಲ್ಕವನ್ನು ರೂಪಾಯಿಗಳಲ್ಲಿ int ಆಗಿ ಹಿಂತಿರುಗಿಸುವ Python ಫಂಕ್ಷನ್ late_fee(outstanding_balance) ಬರೆಯಿರಿ.",
                "hinglish": "Minimum payment miss hone par statement balance se late fee rupees mein int return karne wala Python function late_fee(outstanding_balance) likho.",
                "kannlish": "Minimum payment miss aadaga statement balance inda late fee rupees nalli int aagi return maaduva Python function late_fee(outstanding_balance) bareyiri."
            }
        }, ensure_ascii=False)
    
    # Code executor (from verify_code.py)
    if system and "Python" in system:
        english = prompt.isascii() and "outstanding" in prompt.lower()
        op = "<=" if english else "<"
        return (
            "```python\ndef late_fee(outstanding):\n"
            "    if outstanding <= 100:\n        return 0\n"
            "    if outstanding %s 500:\n        return 100\n"
            "    if outstanding <= 5000:\n        return 500\n"
            "    if outstanding <= 10000:\n        return 750\n"
            "    return 1000\n```" % op
        )
    
    # Fallback
    return "Mock response" if not json_mode else json.dumps({"status": "mock", "message": "Mock response"})


PROVIDERS = {
    "ollama": _ollama,
    "copilot": _copilot,
    "mock": _mock,
}


def role_config(role):
    provider, model = DEFAULTS[role]
    provider = os.environ.get(role.upper() + "_PROVIDER", provider)
    model = os.environ.get(role.upper() + "_MODEL", model)
    if role == "dispute" and provider in ("", "off"):
        return "off", "off"
    return provider, model


def complete(role, prompt, system=None, temperature=0.0, seed=0, json_mode=False):
    provider, model = role_config(role)
    if provider not in PROVIDERS:
        raise LLMError("Unsupported provider %r for %s; use ollama, copilot, or mock" % (provider, role))
    expected = os.environ.get("VERIFIER_MODEL_DIGEST") if role == "verifier" else None
    if expected is not None:
        _check_role_version(provider, model, expected)
    response = PROVIDERS[provider](model, system, prompt, temperature, seed, json_mode)
    if expected is not None:
        _check_role_version(provider, model, expected)
    return response


def _check_role_version(provider, model, expected):
    from . import models

    if provider != "ollama" or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise LLMError("The pinned verifier model version is invalid")
    matches = [entry for entry in models.local_model_entries() if entry["name"] == model]
    if (len(matches) != 1 or not isinstance(matches[0].get("digest"), str)
            or matches[0]["digest"].removeprefix("sha256:") != expected):
        raise LLMError("The pinned verifier model version is no longer available")


def parse_json(text):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("No JSON object in model output: %s" % text[:200])
        return json.loads(text[start : end + 1])
