"""Push notifications through ntfy, behind a small interface so Telegram or email can be added later.

A job with a fit at or above screen.notify_fit_threshold is sent at once; other alerts are batched into one
message per run. Quiet hours hold everything. Each job is announced once: only when its Sheet row is first inserted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo

from jobpipe.config import Config, env
from jobpipe.log import get_logger
from jobpipe.net.safe_http import SafeHttp, WriteRule

log = get_logger(__name__)


@dataclass
class Alert:
    title: str
    body: str
    url: str | None = None
    urgent: bool = False
    tags: list[str] = field(default_factory=list)


class Notifier(Protocol):
    def send(self, alert: Alert) -> None: ...


class NtfyNotifier:
    def __init__(self, cfg: Config, topic: str, http: SafeHttp | None = None) -> None:
        self.server = cfg.notify.server.rstrip("/")
        host = self.server.split("//", 1)[-1].split("/")[0]
        self.topic = topic
        self.http = http or SafeHttp(cfg.http, "ntfy", write_rules=(WriteRule("POST", host, r"^/[A-Za-z0-9_-]+$"),),
                                     check_robots=False, blocked_statuses=())

    def send(self, alert: Alert) -> None:
        headers = {"Title": alert.title.encode("ascii", "ignore").decode()[:200], "Priority": "high" if alert.urgent else "default"}
        if alert.url:
            headers["Click"] = alert.url
        if alert.tags:
            headers["Tags"] = ",".join(alert.tags)
        resp = self.http.post(f"{self.server}/{self.topic}", content=alert.body.encode(), headers=headers)
        if resp.status_code >= 400:
            log.warning("ntfy send failed: HTTP %s", resp.status_code)


class ConsoleNotifier:
    def __init__(self) -> None:
        self.sent: list[Alert] = []

    def send(self, alert: Alert) -> None:
        self.sent.append(alert)
        print(f"[notify] {alert.title}")


def make_notifier(cfg: Config, dry_run: bool) -> Notifier | None:
    if dry_run:
        return ConsoleNotifier()
    if not cfg.notify.enabled:
        return None
    topic = env("NTFY_TOPIC")
    if not topic:
        log.warning("notify.enabled but NTFY_TOPIC is not set; skipping notifications")
        return None
    return NtfyNotifier(cfg, topic)


def in_quiet_hours(cfg: Config, now: datetime | None = None) -> bool:
    qh = cfg.notify.quiet_hours
    if qh is None:
        return False
    now = (now or datetime.now(ZoneInfo(qh.tz))).astimezone(ZoneInfo(qh.tz))
    start, end = time.fromisoformat(qh.start), time.fromisoformat(qh.end)
    t = now.time()
    return (start <= t or t < end) if start > end else (start <= t < end)


def job_alert(job_row: dict, sheet_link: str | None, urgent: bool) -> Alert:
    fit = job_row.get("fit_score")
    lines = [
        f"{job_row.get('location') or 'location n/a'} · fit {fit if fit not in (None, '') else 'n/a'} · {job_row.get('decision') or ''}",
        f"Job: {job_row.get('url')}",
    ]
    if sheet_link:
        lines.append(f"Sheet: {sheet_link}")
    label = "Strong fit" if urgent else "Job"
    return Alert(title=f"{label}: {job_row.get('company')} - {job_row.get('title')}"[:180], body="\n".join(lines),
                 url=job_row.get("url"), urgent=urgent, tags=["star" if urgent else "briefcase"])
