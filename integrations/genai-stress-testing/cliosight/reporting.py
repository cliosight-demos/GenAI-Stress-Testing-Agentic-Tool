"""Validated, loopback-only A2A 1.0 JSON-RPC reporting client."""
import ipaddress
import json
import math
import os
import re
import urllib.error
import urllib.request
import uuid
from datetime import date
from urllib.parse import urlsplit


MAX_METRICS_BYTES = 16_384
MAX_PAYLOAD_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 2_097_152
DEFAULT_TIMEOUT_SECONDS = 5
SKILL_ID = "stress-test-reporting"
SCHEMA_VERSION = 1
REQUIRED_FIELDS = {
    "schema_version",
    "run_id",
    "period_start",
    "period_end",
    "workload",
    "model",
    "test_count",
    "failure_count",
    "mean_latency_ms",
    "p95_latency_ms",
    "token_usage",
}
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9._~-]{32,256}$")


class ReportingError(ValueError):
    """A local validation, discovery, or request/response contract error."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, _request, _response, _code, _message, _headers, _url):
        return None


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReportingError("JSON object contains duplicate keys")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ReportingError("JSON numbers must be finite")


def load_payload(path):
    try:
        with open(path, "rb") as payload_file:
            raw = payload_file.read(MAX_PAYLOAD_BYTES + 1)
    except OSError as exc:
        raise ReportingError("Cannot read payload file: %s" % exc)
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ReportingError("Payload file exceeds %d bytes" % MAX_PAYLOAD_BYTES)
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ReportingError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ReportingError("Payload must be valid UTF-8 JSON")
    return validate_payload(payload)


def validate_payload(payload):
    """Validate the versioned report metrics document; return it unchanged."""
    if isinstance(payload, dict) and payload.get("schema_version") in (2, 3):
        if type(payload.get("schema_version")) is not int or set(payload) != REQUIRED_FIELDS | {"records"}:
            raise ReportingError("Detailed payload must contain metrics and records")
        base = {key: payload[key] for key in REQUIRED_FIELDS}
        base["schema_version"] = 1
        validate_payload(base)
        records = payload["records"]
        if not isinstance(records, list) or not records or len(records) != payload["test_count"]:
            raise ReportingError("Detailed payload requires one record per reported test")
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("case_spec"), dict):
                raise ReportingError("Detailed records require a case specification")
            difficulty = record.get("rule_difficulty")
            if (difficulty is not None and difficulty not in ("easy", "medium", "hard", "custom")) or (
                record["case_spec"].get("rule_difficulty") != difficulty
            ):
                raise ReportingError("Invalid detailed rule difficulty")
            if not isinstance(record.get("verdict"), dict) or type(record["verdict"].get("pass")) is not bool:
                raise ReportingError("Detailed records require boolean verdicts")
            if record.get("target") != payload["model"]:
                raise ReportingError("Detailed record target does not match metrics")
            if payload["schema_version"] == 3 and record.get("run_id") != payload["run_id"]:
                raise ReportingError("Detailed record run ID does not match report")
        if sum(not record["verdict"]["pass"] for record in records) != payload["failure_count"]:
            raise ReportingError("Detailed record failures do not match metrics")
        return payload
    if not isinstance(payload, dict) or set(payload) != REQUIRED_FIELDS:
        raise ReportingError("Payload must contain exactly the documented fields")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != SCHEMA_VERSION:
        raise ReportingError("Unsupported schema_version")
    if not isinstance(payload["run_id"], str) or not RUN_ID_PATTERN.fullmatch(payload["run_id"]):
        raise ReportingError("Invalid run_id")
    for key in ("workload", "model"):
        if not isinstance(payload[key], str) or not LABEL_PATTERN.fullmatch(payload[key]):
            raise ReportingError("Invalid %s" % key)
    try:
        start = date.fromisoformat(payload["period_start"])
        end = date.fromisoformat(payload["period_end"])
    except (TypeError, ValueError):
        raise ReportingError("period_start and period_end must be ISO dates")
    if (
        start.isoformat() != payload["period_start"]
        or end.isoformat() != payload["period_end"]
        or start > end
    ):
        raise ReportingError("Invalid reporting period")
    for key in ("test_count", "failure_count"):
        value = payload[key]
        if type(value) is not int or not 0 <= value <= 1_000_000_000:
            raise ReportingError("Invalid %s" % key)
    token_usage = payload["token_usage"]
    if token_usage is not None and (
        type(token_usage) is not int or not 0 <= token_usage <= 1_000_000_000
    ):
        raise ReportingError("token_usage must be null or a nonnegative integer")
    if payload["failure_count"] > payload["test_count"]:
        raise ReportingError("failure_count cannot exceed test_count")
    for key in ("mean_latency_ms", "p95_latency_ms"):
        value = payload[key]
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or not 0 <= value <= 1_000_000_000
        ):
            raise ReportingError("Invalid %s" % key)
    return payload


def _loopback_url(url, label):
    if not isinstance(url, str) or len(url) > 2048:
        raise ReportingError("%s must be a local HTTP URL" % label)
    try:
        parsed = urlsplit(url)
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        raise ReportingError("%s must use a numeric loopback address" % label)
    if (
        parsed.scheme != "http"
        or not address.is_loopback
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ReportingError("%s must use a numeric loopback HTTP URL" % label)
    return url


def _origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port or 80


def _bearer_scheme_names(card):
    schemes = card.get("securitySchemes")
    if not isinstance(schemes, dict):
        return set()
    bearer_names = set()
    for name, definition in schemes.items():
        if not isinstance(definition, dict):
            continue
        http_auth = definition.get("httpAuthSecurityScheme")
        scheme = http_auth.get("scheme") if isinstance(http_auth, dict) else None
        if isinstance(scheme, str) and scheme.lower() == "bearer":
            bearer_names.add(name)
    return bearer_names


def _has_bearer_requirement(requirements, bearer_names):
    if not isinstance(requirements, list):
        return False
    return any(
        isinstance(requirement, dict)
        and isinstance(requirement.get("schemes"), dict)
        and bool(set(requirement["schemes"]) & bearer_names)
        for requirement in requirements
    )


def validate_agent_card(card, card_url=None):
    """Select the declared Cliosight reporting skill and a v1.0 JSON-RPC URL."""
    if not isinstance(card, dict):
        raise ReportingError("Agent Card must be a JSON object")
    interfaces = card.get("supportedInterfaces")
    if not isinstance(interfaces, list):
        raise ReportingError("Agent Card has no supportedInterfaces list")
    interface = next(
        (
            item
            for item in interfaces
            if isinstance(item, dict)
            and item.get("protocolBinding") == "JSONRPC"
            and item.get("protocolVersion") == "1.0"
        ),
        None,
    )
    if interface is None:
        raise ReportingError("Agent Card must advertise A2A 1.0 JSONRPC")
    endpoint = _loopback_url(interface.get("url"), "Agent interface URL")
    if card_url is not None and _origin(endpoint) != _origin(_loopback_url(card_url, "Agent Card URL")):
        raise ReportingError("Agent interface must use the Agent Card's local origin")

    skills = card.get("skills")
    if not isinstance(skills, list):
        raise ReportingError("Agent Card has no skills list")
    skill = next(
        (item for item in skills if isinstance(item, dict) and item.get("id") == SKILL_ID),
        None,
    )
    if skill is None:
        raise ReportingError("Agent Card does not advertise %s" % SKILL_ID)
    supported_inputs = skill.get("inputModes", card.get("defaultInputModes", []))
    if not isinstance(supported_inputs, list) or "application/json" not in supported_inputs:
        raise ReportingError("Reporting skill must accept application/json")

    bearer_names = _bearer_scheme_names(card)
    card_requirements = card.get("securityRequirements", [])
    skill_requirements = skill.get("securityRequirements", [])
    if not bearer_names or not (
        _has_bearer_requirement(card_requirements, bearer_names)
        or _has_bearer_requirement(skill_requirements, bearer_names)
    ):
        raise ReportingError("Reporting skill must require a declared HTTP Bearer scheme")
    return endpoint


def _read_json_response(response):
    content_type = response.headers.get_content_type()
    if content_type != "application/json":
        raise ReportingError("A2A endpoint returned a non-JSON response")
    raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ReportingError("A2A response exceeds the size limit")
    try:
        result = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ReportingError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ReportingError("A2A endpoint returned invalid JSON")
    return result


def _open_local_request(request, timeout):
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
    )
    try:
        return opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise ReportingError("Local A2A request failed with HTTP %d" % exc.code)
    except (urllib.error.URLError, OSError) as exc:
        raise ReportingError("Cannot reach local A2A endpoint: %s" % exc)


def _fetch_card(card_url, timeout):
    url = _loopback_url(card_url, "Agent Card URL")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
        method="GET",
    )
    with _open_local_request(request, timeout) as response:
        return _read_json_response(response)


def _validate_send_response(response, request_id):
    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
        raise ReportingError("Response is not a JSON-RPC 2.0 object")
    if response.get("id") != request_id:
        raise ReportingError("JSON-RPC response id does not match request")
    if "error" in response:
        if "result" in response:
            raise ReportingError("JSON-RPC response cannot contain both error and result")
        error = response["error"]
        if isinstance(error, dict):
            code = error.get("code")
            code = str(code) if type(code) is int else "?"
            message = error.get("message", "")
            message = (
                "".join(char for char in message if char.isprintable())[:300]
                if isinstance(message, str)
                else ""
            )
            raise ReportingError("A2A server error %s: %s" % (code, message))
        raise ReportingError("A2A server returned an invalid error object")
    result = response.get("result")
    if not isinstance(result, dict) or sum(key in result for key in ("task", "message")) != 1:
        raise ReportingError("SendMessage result must contain exactly one task or message")
    if "task" in result:
        task = result["task"]
        if (
            not isinstance(task, dict)
            or not isinstance(task.get("id"), str)
            or not task["id"]
            or not isinstance(task.get("status"), dict)
            or not isinstance(task["status"].get("state"), str)
        ):
            raise ReportingError("A2A server returned an invalid Task")
    return result


def send_report(payload, agent_card_url, token, timeout=DEFAULT_TIMEOUT_SECONDS):
    """Discover the local reporting skill and submit one structured A2A message."""
    payload = validate_payload(payload)
    if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
        raise ReportingError("CLIOSIGHT_A2A_REPORT_TOKEN must be 32-256 URL-safe characters")
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ReportingError("timeout must be greater than 0 and at most 30 seconds")

    card = _fetch_card(agent_card_url, timeout)
    endpoint = validate_agent_card(card, agent_card_url)
    request_id = str(uuid.uuid4())
    message = {
        "messageId": str(uuid.uuid4()),
        "role": "ROLE_USER",
        "parts": [{"data": payload, "mediaType": "application/json"}],
        "metadata": {"cliosight.skill_id": SKILL_ID},
    }
    rpc_request = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "SendMessage",
        "params": {"message": message},
    }
    body = json.dumps(rpc_request, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    limit = MAX_PAYLOAD_BYTES if payload["schema_version"] in (2, 3) else MAX_METRICS_BYTES
    if len(body) > limit:
        raise ReportingError("A2A message exceeds the request size limit")
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Accept": "application/json",
            "Authorization": "Bearer " + token,
            "A2A-Version": "1.0",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with _open_local_request(request, timeout) as response:
        rpc_response = _read_json_response(response)
    return _validate_send_response(rpc_response, request_id)


def send_from_environment(payload, agent_card_url=None):
    card_url = agent_card_url or os.environ.get("CLIOSIGHT_A2A_AGENT_CARD_URL")
    token = os.environ.get("CLIOSIGHT_A2A_REPORT_TOKEN")
    if not card_url:
        raise ReportingError("Set CLIOSIGHT_A2A_AGENT_CARD_URL or pass --agent-card-url")
    return send_report(payload, card_url, token)
