"""Detect a company's ATS and board token from a careers-page or job URL, and fetch one job by URL."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from jobpipe.models import Job
from jobpipe.net.safe_http import SafeHttp


@dataclass
class AtsRef:
    ats: str  # greenhouse | lever | ashby | eightfold | workday | alerts_only
    token: str | None = None
    job_id: str | None = None
    site: str | None = None
    domain: str | None = None
    note: str = ""


_PATTERNS = [
    ("greenhouse", re.compile(r"^(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io$"), re.compile(r"^/(?:embed/job_board\?for=)?([^/?#]+)(?:/jobs/(\d+))?")),
    ("lever", re.compile(r"^jobs(?:\.eu)?\.lever\.co$"), re.compile(r"^/([^/?#]+)(?:/([0-9a-f-]{36}))?")),
    ("ashby", re.compile(r"^jobs\.ashbyhq\.com$"), re.compile(r"^/([^/?#]+)(?:/([0-9a-f-]{36}))?")),
]


def parse_ats_url(url: str) -> AtsRef | None:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    q = parse_qs(parts.query)
    if host.endswith("greenhouse.io") and "for" in q:
        return AtsRef("greenhouse", q["for"][0], (q.get("token") or [None])[0])
    for ats, host_rx, path_rx in _PATTERNS:
        if host_rx.match(host):
            m = path_rx.match(parts.path)
            if m and m.group(1) not in ("embed", "v1"):
                return AtsRef(ats, m.group(1), m.group(2))
    if host.endswith("myworkdayjobs.com") or host.endswith("myworkdaysite.com"):
        segs = [s for s in parts.path.split("/") if s]
        if segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
            segs = segs[1:]
        site_name = segs[0] if segs else ""
        return AtsRef("workday", site=f"https://{host}/{site_name}", note="Workday: verify robots.txt and terms before enabling")
    if "gh_jid" in q:
        return AtsRef("greenhouse", None, q["gh_jid"][0], note="Greenhouse job on a company site: find the board token")
    if "careers" in host or "jobs" in host:
        if re.search(r"/careers(/|$|\?)", parts.path) and ("pid" in q or "domain" in q or host.startswith(("apply.", "explore."))):
            return AtsRef("eightfold", site=f"https://{host}", domain=(q.get("domain") or [None])[0],
                          note="Eightfold: check robots.txt and terms before enabling")
    return None


_MARKERS = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)")),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)")),
    ("workday", re.compile(r"https://([a-z0-9-]+\.wd\d+\.myworkdayjobs\.com/[A-Za-z0-9_-]+)")),
    ("eightfold", re.compile(r"eightfold\.ai|/api/apply/v2/jobs")),
]


def detect(url: str, http: SafeHttp | None = None) -> AtsRef:
    ref = parse_ats_url(url)
    if ref:
        return ref
    if http is None:
        return AtsRef("alerts_only", note="unknown site; pass a job URL or use official alerts + JSearch")
    resp = http.get(url)
    html = resp.text[:500_000]
    for ats, rx in _MARKERS:
        m = rx.search(html)
        if m:
            if ats == "workday":
                return AtsRef("workday", site="https://" + m.group(1), note="Workday: verify robots.txt and terms first")
            if ats == "eightfold":
                return AtsRef("eightfold", site=f"https://{urlsplit(str(resp.url)).hostname}", note="Eightfold: verify first")
            return AtsRef(ats, m.group(1))
    return AtsRef("alerts_only", note="no public ATS found on the page: use official job alerts + a JSearch query")


def job_from_text(text: str, title: str, company: str | None = None, location: str = "", url: str | None = None) -> Job:
    """A job from a posting pasted into a file, for the one-job commands; the paste is the full posting."""
    from jobpipe.pipeline.normalize import finalize

    return finalize(Job(source="manual", company=company or "Unknown", title=title, location=location,
                        url=url or "", description=text.strip()))


def fetch_job_by_url(url: str, http: SafeHttp, company: str | None = None) -> Job:
    """Fetch one job from a Greenhouse/Lever/Ashby URL through the public APIs."""
    ref = parse_ats_url(url)
    if not ref or not ref.token or not ref.job_id:
        raise ValueError("need a Greenhouse, Lever or Ashby job URL (board token and job id)")
    name = company or ref.token
    if ref.ats == "greenhouse":
        from jobpipe.sources.greenhouse import fetch_job_with_questions, parse_job

        return parse_job(fetch_job_with_questions(http, ref.token, ref.job_id), ref.token, name)
    if ref.ats == "lever":
        from jobpipe.sources.lever import API, parse_posting

        return parse_posting(http.get_json(f"{API}/{ref.token}/{ref.job_id}", params={"mode": "json"}), ref.token, name)
    from jobpipe.sources.ashby import API as ASHBY, parse_job as ashby_job

    data = http.get_json(f"{ASHBY}/{ref.token}")
    for item in data.get("jobs", []):
        if item.get("id") == ref.job_id:
            return ashby_job(item, ref.token, name)
    raise ValueError(f"Ashby job {ref.job_id} not found on board {ref.token}")
