"""JSearch (RapidAPI or OpenWeb Ninja): broad discovery, including LinkedIn-listed roles via Google for Jobs.

Quota-aware: queries rotate across runs, responses are cached, and a monthly call budget is enforced.
LinkedIn links in results are stored, never fetched. A truncated description is replaced by the full ATS
posting when the apply link points to Greenhouse, Lever or Ashby.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from jobpipe.config import Config, env, slug
from jobpipe.log import get_logger
from jobpipe.models import Job
from jobpipe.net.safe_http import SafeHttp
from jobpipe.pipeline.normalize import finalize, parse_time, primary_country
from jobpipe.sources.detect import fetch_job_by_url, parse_ats_url

log = get_logger(__name__)
ENDPOINTS = {
    "rapidapi": ("https://jsearch.p.rapidapi.com/search", lambda k: {"x-rapidapi-key": k, "x-rapidapi-host": "jsearch.p.rapidapi.com"}),
    "openwebninja": ("https://api.openwebninja.com/jsearch/search", lambda k: {"x-api-key": k}),
}


def query_plan(cfg: Config) -> list[str]:
    queries = list(cfg.jsearch.queries)
    if cfg.jsearch.company_backstop:
        for c in cfg.companies:
            if c.ats == "alerts_only" and c.enabled:
                queries.append(c.jsearch_query or f"software engineer {c.name}")
    return queries


def match_company(cfg: Config, employer: str):
    key = slug(employer)
    for c in cfg.companies:
        if c.key == key or (len(c.key) > 3 and (key.startswith(c.key + "-") or key == c.key + "-inc" or key == c.key + "-corporation")):
            return c
    return None


def parse_item(item: dict[str, Any], cfg: Config) -> Job:
    employer = item.get("employer_name") or ""
    company = match_company(cfg, employer)
    city, state_, country = item.get("job_city"), item.get("job_state"), item.get("job_country")
    location = ", ".join(x for x in (city, state_) if x) or (country or "")
    if item.get("job_is_remote"):
        location = (location + " (Remote)").strip()
    url = item.get("job_apply_link") or item.get("job_google_link") or ""
    note = "via JSearch"
    if "linkedin.com" in url:
        note = "via JSearch (LinkedIn listing; never fetched)"
    desc = item.get("job_description") or ""
    return finalize(Job(
        source="jsearch",
        company=company.name if company else employer,
        title=item.get("job_title") or "",
        location=location,
        country=primary_country(location, country),
        remote="remote" if item.get("job_is_remote") else "unknown",
        url=url or "https://www.google.com/search?q=" + slug(employer + " " + (item.get("job_title") or "")),
        apply_url=url or None,
        description=desc,
        description_truncated=len(desc) < 600 or desc.rstrip().endswith(("…", "...")),
        posted_at=parse_time(item.get("job_posted_at_datetime_utc") or item.get("job_posted_at_timestamp")),
        source_note=note,
        employment_type=item.get("job_employment_type"),
    ))


class JSearchSource:
    name = "jsearch"

    def __init__(self, cfg: Config, http: SafeHttp, state: Any) -> None:
        self.cfg = cfg
        self.http = http
        self.state = state

    def _ats_upgrade(self, job: Job, item: dict) -> Job:
        links = [job.apply_url or ""] + [o.get("apply_link", "") for o in item.get("apply_options") or []]
        for link in links:
            ref = parse_ats_url(link) if link else None
            if ref and ref.token and ref.job_id:
                try:
                    full = fetch_job_by_url(link, self.http, job.company)
                    full.alt_sources.append("jsearch")
                    return full
                except Exception as e:  # keep the JSearch copy
                    log.info("ATS lookup for %s failed: %s", job.title, e)
        return job

    def fetch(self) -> list[Job]:
        key = env("JSEARCH_API_KEY")
        if not key:
            log.info("jsearch: JSEARCH_API_KEY not set; skipping")
            return []
        url, headers = ENDPOINTS[self.cfg.jsearch.provider]
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        used = int(self.state.get(f"jsearch:usage:{month}", 0)) if self.state else 0
        plan = query_plan(self.cfg)
        if not plan:
            return []
        cursor = int(self.state.get("jsearch:cursor", 0)) if self.state else 0
        jobs: list[Job] = []
        calls = 0
        for i in range(min(self.cfg.jsearch.max_calls_per_run, len(plan))):
            q = plan[(cursor + i) % len(plan)]
            params = {"query": q, "page": "1", "num_pages": "1", "country": self.cfg.jsearch.country,
                      "date_posted": self.cfg.jsearch.date_posted}
            cache_key = "jsearch:" + "|".join(f"{k}={v}" for k, v in sorted(params.items()))
            data = self.state.cache_get(cache_key, self.cfg.jsearch.cache_hours) if self.state else None
            if data is None:
                if used + calls >= self.cfg.jsearch.monthly_call_budget:
                    log.warning("jsearch: monthly budget of %d calls reached", self.cfg.jsearch.monthly_call_budget)
                    break
                data = self.http.get_json(url, params=params, headers=headers(key))
                calls += 1
                if self.state:
                    self.state.cache_put(cache_key, data)
            for item in data.get("data") or []:
                job = parse_item(item, self.cfg)
                if job.description_truncated:
                    job = self._ats_upgrade(job, item)
                jobs.append(job)
        if self.state:
            self.state.set("jsearch:cursor", (cursor + self.cfg.jsearch.max_calls_per_run) % max(len(plan), 1))
            self.state.set(f"jsearch:usage:{month}", used + calls)
        return jobs
