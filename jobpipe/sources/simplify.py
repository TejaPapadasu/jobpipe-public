"""Simplify's curated internship and new-grad lists (github.com/SimplifyJobs), read from the machine-readable
`listings.json` each repo publishes. Free, no key, updated daily.

- Only open, visible postings are read, only for the internship terms in `simplify.terms` (no-term postings
  stay), and only recent ones: the lists keep postings for months, and the run's age limits apply anyway.
- Links go straight to company job boards. A Greenhouse, Lever or Ashby link gets that board's job ID, so it
  merges with the same job from direct polling (the board's copy wins).
- The lists carry no description. The run reads each posting from its page (`sources/posting.py`) before any
  Claude call, for jobs that pass the free filters.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jobpipe.config import Config, SimplifyList
from jobpipe.log import get_logger
from jobpipe.models import Job
from jobpipe.net.safe_http import SafeHttp
from jobpipe.pipeline.normalize import finalize, parse_time
from jobpipe.pipeline.prefilter import too_old
from jobpipe.sources.detect import parse_ats_url
from jobpipe.sources.jsearch import match_company

log = get_logger(__name__)
KEEP_FIELDS = ("company_name", "title", "locations", "url", "date_posted", "sponsorship", "terms", "category", "id")
DETAIL_ATS = ("greenhouse", "lever", "ashby")


def clean_url(url: str) -> str:
    """Drop Simplify's embed/apply suffixes so the link is the job page, never an application form."""
    parts = urlsplit(url.strip())
    path = re.sub(r"/(application|apply)/?$", "", parts.path)
    query = "&".join(q for q in parts.query.split("&") if q and not q.lower().startswith(("embed=", "utm_", "ref=", "src=")))
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


def parse_listing(item: dict[str, Any], cfg: Config, list_name: str) -> Job:
    company = match_company(cfg, item.get("company_name") or "")
    url = clean_url(item.get("url") or "")
    ref = parse_ats_url(url) if url else None
    on_board = bool(ref and ref.ats in DETAIL_ATS and ref.token and ref.job_id)
    sponsorship = item.get("sponsorship") or ""
    meta = [f"Category: {item.get('category')}" if item.get("category") else "",
            f"Terms: {', '.join(item.get('terms') or [])}" if item.get("terms") else "",
            f"Sponsorship: {sponsorship}" if sponsorship and sponsorship != "Other" else ""]
    return finalize(Job(
        source=f"simplify:{list_name}",
        company=company.name if company else (item.get("company_name") or ""),
        title=item.get("title") or "",
        location="; ".join(item.get("locations") or []),
        url=url,
        description="Simplify listing. " + ". ".join(m for m in meta if m),
        description_truncated=True,
        posted_at=parse_time(item.get("date_posted")),
        ats=ref.ats if on_board else None,
        board_token=ref.token if on_board else None,
        ats_job_id=ref.job_id if on_board else None,
        source_note=f"via Simplify ({list_name} list)",
    ))


class SimplifySource:
    def __init__(self, cfg: Config, lst: SimplifyList, http: SafeHttp, state: Any = None) -> None:
        self.cfg = cfg
        self.lst = lst
        self.http = http
        self.state = state
        self.name = f"simplify:{lst.name}"

    @property
    def url(self) -> str:
        return f"https://raw.githubusercontent.com/{self.lst.repo}/{self.lst.branch}/{self.lst.path}"

    def _listings(self) -> list[dict]:
        key = f"simplify:{self.lst.name}"
        cached = self.state.cache_get(key, self.cfg.simplify.cache_hours) if self.state else None
        if cached is not None:
            return cached
        data = self.http.get_json(self.url)
        rows = [{k: x.get(k) for k in KEEP_FIELDS} for x in data
                if x.get("active") and x.get("is_visible", True) and x.get("url") and x.get("title")]
        if self.state:
            self.state.cache_put(key, rows)
        return rows

    def fetch(self) -> list[Job]:
        terms = set(self.cfg.simplify.terms)
        jobs = []
        for item in self._listings():
            if terms and item.get("terms") and not terms & set(item["terms"]):
                continue  # e.g. a Fall 2026 or Summer 2028 internship
            job = parse_listing(item, self.cfg, self.lst.name)
            if too_old(job, self.cfg):
                continue
            jobs.append(job)
        return jobs
