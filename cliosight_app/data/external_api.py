import ipaddress
import os
import socket
from urllib.parse import urlsplit

import pandas as pd
import requests


MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 100000


class UnsafeExternalUrl(ValueError):
    pass


def _public_addresses(hostname):
    try:
        addresses = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeExternalUrl(f"Cannot resolve API host {hostname}.") from exc
    if not addresses:
        raise UnsafeExternalUrl(f"Cannot resolve API host {hostname}.")
    for *_, endpoint in addresses:
        address = ipaddress.ip_address(endpoint[0])
        if (address.is_private or address.is_loopback or address.is_link_local
                or address.is_multicast or address.is_reserved or address.is_unspecified):
            raise UnsafeExternalUrl("API hosts must resolve only to public addresses.")


def validate_url(value, allowed_hosts):
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise UnsafeExternalUrl("External APIs must use HTTPS without URL credentials.")
    try:
        parsed.port
    except ValueError as exc:
        raise UnsafeExternalUrl("Invalid API port.") from exc
    if parsed.fragment or parsed.port not in (None, 443):
        raise UnsafeExternalUrl("External APIs must use the standard HTTPS port.")
    host = parsed.hostname.rstrip(".").lower()
    if not allowed_hosts or host not in {item.lower() for item in allowed_hosts}:
        raise UnsafeExternalUrl("API host is not allowlisted.")
    _public_addresses(host)
    return parsed, host


def extract(value, path):
    for component in path.split(".") if path else []:
        if not isinstance(value, dict) or component not in value:
            raise ValueError(f"Response data_path component is missing: {component}.")
        value = value[component]
    if not isinstance(value, list):
        raise ValueError("API response data_path must identify an array.")
    return value


def fetch_table(parameters, allowed_hosts):
    url = parameters["url"].strip()
    parsed, _ = validate_url(url, allowed_hosts)
    headers = {"Accept": "application/json", "User-Agent": "Cliosight/1.0"}
    auth_env = parameters.get("auth_env")
    if auth_env:
        token = os.environ.get(auth_env)
        if not token:
            raise ValueError(f"API authentication environment variable {auth_env} is not set.")
        headers["Authorization"] = "Bearer " + token
    timeout = parameters.get("timeout_seconds", 30)
    rows = []
    total_bytes = 0
    for _ in range(parameters.get("pages", 1)):
        response = requests.get(parsed.geturl(), headers=headers, timeout=(5, timeout),
                                allow_redirects=False, stream=True)
        if response.status_code >= 300:
            raise ValueError(f"API returned HTTP {response.status_code}.")
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type not in ("application/json", "text/json"):
            raise ValueError("API response must be JSON.")
        declared = response.headers.get("Content-Length")
        if declared:
            try:
                if int(declared) > MAX_RESPONSE_BYTES:
                    raise ValueError("API response exceeds the 5 MiB limit.")
            except ValueError as exc:
                if str(exc).startswith("API response"):
                    raise
                raise ValueError("API returned an invalid Content-Length header.") from exc
        chunks = []
        size = 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES or total_bytes + size > MAX_RESPONSE_BYTES:
                raise ValueError("API response exceeds the 5 MiB limit.")
            chunks.append(chunk)
        total_bytes += size
        try:
            document = response.json() if not chunks else requests.models.complexjson.loads(
                b"".join(chunks).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("API response is not valid UTF-8 JSON.") from exc
        page_rows = extract(document, parameters.get("data_path", ""))
        if any(not isinstance(row, dict) for row in page_rows):
            raise ValueError("Every API array item must be a JSON object.")
        rows.extend(page_rows)
        if len(rows) > MAX_ROWS or len(rows) > parameters.get("max_rows", 10000):
            raise ValueError("API response exceeds the configured row limit.")
        next_path = parameters.get("next_path")
        if not next_path:
            break
        current = document
        for component in next_path.split("."):
            if not isinstance(current, dict) or component not in current:
                current = None
                break
            current = current[component]
        if not current:
            break
        parsed, _ = validate_url(str(current), allowed_hosts)
    frame = pd.json_normalize(rows, max_level=3)
    if frame.empty:
        return pd.DataFrame()
    if len(frame.columns) > 200:
        raise ValueError("API response exceeds the 200-column limit.")
    frame = frame.fillna("").map(lambda value: str(value))
    return frame
