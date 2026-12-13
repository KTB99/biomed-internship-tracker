"""Polite HTTP client shared by every source: throttling, timeouts and retries."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any

import requests

USER_AGENT = "biomed-internship-tracker/0.1"
MAX_RESPONSE_BYTES = 25_000_000
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


class SourceError(RuntimeError):
    """A source could not be read. Its listings are left untouched for this run."""


class Client:
    def __init__(
        self,
        session: Any = None,
        *,
        timeout: float = 20.0,
        min_interval: float = 1.0,
        attempts: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self.min_interval = min_interval
        self.attempts = max(1, attempts)
        self.sleep = sleep
        self.clock = clock
        self._last_request: float | None = None

    def get_json(self, url: str, *, params: dict | None = None, headers: dict | None = None):
        return self._json("GET", url, params=params, headers=headers)

    def post_json(self, url: str, body: dict, *, headers: dict | None = None):
        return self._json("POST", url, json=body, headers=headers)

    def get_text(self, url: str, *, params: dict | None = None, headers: dict | None = None) -> str:
        """Fetch an HTML page. The body is untrusted and only ever parsed, never rendered."""
        merged = {"Accept": "text/html,application/xhtml+xml;q=0.9"}
        merged.update(headers or {})
        body, encoding = self._send("GET", url, params=params, headers=merged)
        # Requests guesses Latin-1 for HTML without a charset.
        if not encoding or encoding.lower() in ("iso-8859-1", "latin-1"):
            encoding = "utf-8"
        try:
            return body.decode(encoding, errors="replace")
        except (LookupError, ValueError) as exc:
            raise SourceError(f"GET {url}: invalid response encoding") from exc

    def _json(self, method: str, url: str, **kwargs):
        body, _ = self._send(method, url, **kwargs)
        try:
            return json.loads(body)
        except ValueError as exc:
            raise SourceError(f"{method} {url}: response was not JSON") from exc

    def _send(self, method: str, url: str, *, headers: dict | None = None, **kwargs):
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        merged.update(headers or {})
        problem = "no attempt made"
        for attempt in range(1, self.attempts + 1):
            self._throttle()
            try:
                with closing(
                    self.session.request(
                        method, url, headers=merged, timeout=self.timeout, stream=True, **kwargs
                    )
                ) as response:
                    status = response.status_code
                    if 200 <= status < 300:
                        body = bytearray()
                        for chunk in response.iter_content(chunk_size=65536):
                            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise SourceError(f"{method} {url}: response too large")
                            body.extend(chunk)
                        return body, response.encoding
                    if status in (401, 403):
                        raise SourceError(f"{method} {url}: blocked (HTTP {status})")
                    if status not in RETRYABLE_STATUSES:
                        raise SourceError(f"{method} {url}: HTTP {status}")
                    problem = f"HTTP {status}"
            except requests.RequestException as exc:
                problem = type(exc).__name__
            if attempt < self.attempts:
                self.sleep(2.0 * attempt)
        raise SourceError(f"{method} {url}: failed after {self.attempts} attempts ({problem})")

    def _throttle(self) -> None:
        if self._last_request is not None:
            wait = self.min_interval - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self._last_request = self.clock()
