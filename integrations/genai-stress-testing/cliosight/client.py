"""Read-only Python client for the loopback GenAI web interface."""

import json
import re
import urllib.request
from urllib.parse import urlsplit

from .scoreboard import build_scoreboard


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GenAIStressClient:
    """Read archived runs and build scoreboards without invoking models."""

    def __init__(self, base_url="http://127.0.0.1:8765", *, timeout=30, cookie_jar=None):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                or parsed.username or parsed.password or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment):
            raise ValueError("Use a loopback HTTP GenAI server URL")
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
            raise ValueError("timeout must be between 0 and 300 seconds")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]
        if cookie_jar is not None:
            handlers.append(urllib.request.HTTPCookieProcessor(cookie_jar))
        self._http = urllib.request.build_opener(*handlers)

    def _get(self, path):
        with self._http.open(self.base_url + path, timeout=self.timeout) as response:
            return json.load(response)

    def metadata(self):
        """Return server model configuration and supported languages."""
        return self._get("/api/meta")

    def runs(self):
        """List archived runs, newest first; not the mutable UI result preview."""
        return self._get("/api/runs")["runs"]

    def read_run(self, run_id):
        """Return original run records, including fingerprints and verification."""
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ValueError("run_id must be 32 lowercase hexadecimal characters")
        return self._get("/api/runs/" + run_id)["records"]

    @staticmethod
    def scoreboard(runs, *, expected_cases=None):
        """Return table rows; use pandas.DataFrame(rows) with CliosightClient."""
        return build_scoreboard(runs, expected_cases=expected_cases)
