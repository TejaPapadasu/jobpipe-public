"""The single HTTP checkpoint. Every network call in jobpipe goes through SafeHttp.

Hard rules enforced here, not in callers:
- LinkedIn is never fetched (alerts and JSearch are the only LinkedIn data).
- Nothing is ever POSTed to an apply endpoint. Any method other than GET/HEAD needs an explicit
  per-adapter allow rule, and apply-looking URLs and ATS API hosts are refused even then.
- Polite: per-host delay, backoff on 429/5xx (honouring Retry-After), honest user agent,
  robots.txt for anything that is not an official API.
- A site that blocks us raises SourceBlocked so the adapter can be disabled, never worked around.
"""

from __future__ import annotations

import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from jobpipe.config import HttpConfig
from jobpipe.log import get_logger

log = get_logger(__name__)

DENY_HOST_SUFFIXES = ("linkedin.com", "lnkd.in", "licdn.com")
ATS_API_HOSTS = ("boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com", "jobs.ashbyhq.com", "jobs.lever.co",
                 "boards.greenhouse.io", "job-boards.greenhouse.io")
APPLY_PATTERNS = (
    re.compile(r"/apply(/|$|\?|-)", re.I),
    re.compile(r"/applications?(/|$|\?)", re.I),
    re.compile(r"applicationform", re.I),
    re.compile(r"/submit(/|$|\?)", re.I),
)
# Official APIs: documented for programmatic use, so robots.txt (a crawler convention) is not consulted.
OFFICIAL_API_HOSTS = ATS_API_HOSTS[:3] + (
    "jsearch.p.rapidapi.com",
    "api.openwebninja.com",
    "oauth2.googleapis.com",
    "sheets.googleapis.com",
    "www.googleapis.com",
    "gmail.googleapis.com",
    "ntfy.sh",
)
SAFE_METHODS = {"GET", "HEAD"}


class BlockedRequest(Exception):
    """jobpipe's own policy refused the request (a bug or a hard-rule violation in the caller)."""


class SourceBlocked(Exception):
    """The site refused us (403/451) or robots.txt disallows the path. Disable the adapter; do not retry around it."""


@dataclass(frozen=True)
class WriteRule:
    """Allow one non-GET method to one host/path. Example: Workday's job-search POST."""

    method: str
    host: str
    path_regex: str

    def matches(self, method: str, host: str, path: str) -> bool:
        return method == self.method and host == self.host and re.search(self.path_regex, path) is not None


_host_lock = threading.Lock()
_host_last: dict[str, float] = {}
_robots_cache: dict[str, "Robots"] = {}


class Robots:
    """robots.txt per RFC 9309: the longest matching rule wins, Allow wins ties; `*` and `$` are supported.
    (urllib.robotparser applies the first matching line, which wrongly blocks `Disallow: /` + `Allow: /careers`.)"""

    def __init__(self, text: str = "", allow_all: bool = False, disallow_all: bool = False) -> None:
        self.allow_all, self.disallow_all = allow_all, disallow_all
        self.groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        last_was_rule = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if last_was_rule:
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
                last_was_rule = False
            elif key in ("allow", "disallow"):
                if value or key == "allow":
                    rules.append((key == "allow", value))
                last_was_rule = True
        if agents:
            self.groups.append((agents, rules))

    @staticmethod
    def _matches(pattern: str, path: str) -> bool:
        rx = re.escape(pattern).replace(r"\*", ".*")
        if rx.endswith(r"\$"):
            rx = rx[:-2] + "$"
        return re.match(rx, path) is not None

    def can_fetch(self, agent: str, url: str) -> bool:
        if self.allow_all:
            return True
        if self.disallow_all:
            return False
        parts = urlsplit(url)
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        agent = agent.lower()
        group = next((r for a, r in self.groups if any(x != "*" and x in agent for x in a)), None)
        if group is None:
            group = next((r for a, r in self.groups if "*" in a), [])
        best: tuple[int, bool] | None = None
        for allow, pattern in group:
            if pattern and self._matches(pattern, path):
                cand = (len(pattern), allow)
                if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                    best = cand
        return True if best is None else best[1]


def check_policy(method: str, url: str, write_rules: tuple[WriteRule, ...] = ()) -> None:
    method = method.upper()
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("https", "http"):
        raise BlockedRequest(f"refusing non-HTTP URL: {url}")
    if any(host == s or host.endswith("." + s) for s in DENY_HOST_SUFFIXES):
        raise BlockedRequest(f"LinkedIn is never fetched: {host}")
    if method in SAFE_METHODS:
        return
    path = parts.path + ("?" + parts.query if parts.query else "")
    if host in ATS_API_HOSTS or any(p.search(path) for p in APPLY_PATTERNS):
        raise BlockedRequest(f"refusing {method} to an apply-like endpoint: {host}{parts.path}")
    if not any(r.matches(method, host, parts.path) for r in write_rules):
        raise BlockedRequest(f"{method} {host}{parts.path} is not on this adapter's allowlist")


class SafeHttp:
    def __init__(
        self,
        cfg: HttpConfig,
        purpose: str,
        write_rules: tuple[WriteRule, ...] = (),
        check_robots: bool | None = None,
        blocked_statuses: tuple[int, ...] = (403, 451),
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.purpose = purpose
        self.write_rules = write_rules
        self.check_robots = check_robots
        self.blocked_statuses = blocked_statuses
        self.client = client or httpx.Client(timeout=cfg.timeout_seconds, follow_redirects=True,
                                             headers={"User-Agent": cfg.user_agent})
        if client is not None:
            self.client.headers.setdefault("User-Agent", cfg.user_agent)
        self.sleep = sleep
        self.clock = clock
        self.request_count = 0

    # -- politeness ---------------------------------------------------------------------------
    def _wait_for_host(self, host: str) -> None:
        delay = self.cfg.per_host_delay_seconds
        if delay <= 0:
            return
        with _host_lock:
            last = _host_last.get(host)
            now = self.clock()
            wait = 0.0 if last is None else max(0.0, last + delay - now)
            _host_last[host] = now + wait
        if wait > 0:
            self.sleep(wait)

    def _robots_allows(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        use_robots = self.check_robots if self.check_robots is not None else host not in OFFICIAL_API_HOSTS
        if not use_robots:
            return True
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in _robots_cache:
            try:
                self._wait_for_host(host)
                resp = self.client.get(base + "/robots.txt")
                if resp.status_code in (401, 403):
                    rules = Robots(disallow_all=True)
                elif resp.status_code >= 500:
                    raise SourceBlocked(f"robots.txt for {host} returned {resp.status_code}")
                elif resp.status_code >= 400:
                    rules = Robots(allow_all=True)
                else:
                    rules = Robots(resp.text)
            except httpx.TransportError as e:
                raise SourceBlocked(f"robots.txt for {host} unreachable: {e}") from e
            _robots_cache[base] = rules
        return _robots_cache[base].can_fetch("jobpipe", url)

    # -- requests -----------------------------------------------------------------------------
    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        method = method.upper()
        check_policy(method, url, self.write_rules)
        if not self._robots_allows(url):
            raise SourceBlocked(f"robots.txt disallows {url}")
        host = (urlsplit(url).hostname or "").lower()
        attempt = 0
        while True:
            self._wait_for_host(host)
            self.request_count += 1
            try:
                resp = self.client.request(method, url, **kwargs)
            except httpx.TransportError as e:
                if attempt >= self.cfg.max_retries:
                    raise
                attempt += 1
                self.sleep(self._backoff(attempt))
                log.info("%s: retrying %s after %s", self.purpose, host, type(e).__name__)
                continue
            final_host = (resp.url.host or "").lower()
            if any(final_host == s or final_host.endswith("." + s) for s in DENY_HOST_SUFFIXES):
                raise BlockedRequest(f"redirected to LinkedIn: {final_host}")
            if resp.status_code in self.blocked_statuses:
                raise SourceBlocked(f"{host} returned {resp.status_code} for {self.purpose}")
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt >= self.cfg.max_retries:
                    resp.raise_for_status()
                attempt += 1
                self.sleep(self._retry_after(resp) or self._backoff(attempt))
                continue
            return resp

    def _backoff(self, attempt: int) -> float:
        return min(60.0, 2 ** attempt + random.uniform(0, 1))

    @staticmethod
    def _retry_after(resp: httpx.Response) -> float | None:
        value = resp.headers.get("retry-after")
        if value and value.isdigit():
            return min(120.0, float(value))
        return None

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def get_json(self, url: str, **kwargs: Any) -> Any:
        resp = self.get(url, **kwargs)
        resp.raise_for_status()
        return resp.json()

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        self.client.close()


def reset_caches() -> None:
    """For tests: forget host timers and robots.txt results."""
    with _host_lock:
        _host_last.clear()
    _robots_cache.clear()
