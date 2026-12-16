"""Workday-hosted career sites: reads the same JSON the public, logged-out search page loads.

The only non-GET request jobpipe ever makes to a job site is Workday's job-search POST, allowlisted for
`/wday/cxs/<tenant>/<site>/jobs` on the configured host. robots.txt is checked first; a block disables the adapter.

Without search terms the adapter browses the listing newest first (Workday sorts an empty search by date, but a
keyword search by relevance, which buries new postings) and stops at the age limit. `facets` narrows the listing by
the site's own filters, named as the site shows them ({locationHierarchy1: [United States of America]}).
Workday sites rate-limit bursts, so requests are spaced at least DELAY seconds apart.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from jobpipe.config import Company, Config
from jobpipe.log import get_logger
from jobpipe.models import Job
from jobpipe.net.safe_http import SafeHttp, WriteRule
from jobpipe.pipeline.normalize import finalize, html_to_text, primary_country, remote_kind
from jobpipe.sources.base import CompanySource

log = get_logger(__name__)

PAGE = 20
DELAY = 4.0  # seconds between requests to one Workday host (NVIDIA answered 429 after ~30 searches a second apart)
BROWSE_PAGES = 10  # newest-first listing: at most 200 postings a poll


def posted_on(text: str | None, now: datetime | None = None) -> datetime | None:
    """Workday's "Posted Today" / "Posted Yesterday" / "Posted 3 Days Ago" / "Posted 30+ Days Ago" as a date."""
    now = now or datetime.now(timezone.utc)
    t = (text or "").lower()
    if "today" in t:
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*days?\s+ago", t)
    return now - timedelta(days=int(m.group(1))) if m else None


def facet_ids(facets: list[dict], wanted: dict[str, list[str]]) -> dict[str, list[str]]:
    """Map facet value names ("United States of America") to the site's IDs. Facets can nest; names match
    case-insensitively. A name the site doesn't offer is dropped, so the listing is just wider."""
    names = {k: {v.lower() for v in vs} for k, vs in wanted.items()}
    found: dict[str, dict[str, str]] = {}

    def walk(items: list[dict]) -> None:
        for f in items:
            param = f.get("facetParameter")
            for v in f.get("values") or []:
                if v.get("facetParameter"):
                    walk([v])
                elif param in names and (name := (v.get("descriptor") or "").lower()) in names[param] and v.get("id"):
                    found.setdefault(param, {})[name] = v["id"]

    walk(facets)
    missing = [f"{k}: {n}" for k, ns in names.items() for n in sorted(ns) if n not in found.get(k, {})]
    if missing:
        log.warning("workday: the site doesn't offer %s; listing without it", "; ".join(missing))
    return {k: list(ids.values()) for k, ids in found.items()}


def workday_parts(site: str) -> tuple[str, str, str]:
    parts = urlsplit(site)
    host = parts.hostname or ""
    tenant = host.split(".")[0]
    segs = [s for s in parts.path.split("/") if s]
    if segs and len(segs[0]) == 5 and segs[0][2] == "-":
        segs = segs[1:]
    return host, tenant, segs[0] if segs else ""


class WorkdaySource(CompanySource):
    kind = "workday"

    def __init__(self, cfg: Config, company: Company, http: SafeHttp, max_pages: int = 5) -> None:
        host, self.tenant, self.site = workday_parts(company.site or "")
        self.host = host
        rule = WriteRule("POST", host, rf"^/wday/cxs/{self.tenant}/{self.site}/jobs$")
        http_cfg = cfg.http.model_copy(update={"per_host_delay_seconds": max(cfg.http.per_host_delay_seconds, DELAY)})
        super().__init__(cfg, company, SafeHttp(http_cfg, f"workday:{company.key}", write_rules=(rule,), check_robots=True))
        self.max_pages = max_pages
        self.max_age_days = cfg.filters.max_age_days

    @property
    def api(self) -> str:
        return f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}"

    def _terms(self) -> list[str]:
        """Keyword searches, or [""]: browse newest first."""
        if self.company.search_terms:
            return self.company.search_terms
        return [self.company.search_text or ""]

    def _search(self, term: str, offset: int, facets: dict[str, list[str]]) -> dict:
        body = {"appliedFacets": facets, "limit": PAGE, "offset": offset, "searchText": term}
        resp = self.http.post(self.api + "/jobs", json=body, headers={"Accept": "application/json"})
        resp.raise_for_status()
        return resp.json()

    def fetch(self) -> list[Job]:
        jobs: dict[str, Job] = {}
        facets: dict[str, list[str]] | None = None if self.company.facets else {}
        for term in self._terms():
            browsing = not term
            for page in range(BROWSE_PAGES if browsing else self.max_pages):
                data = self._search(term, page * PAGE, facets or {})
                if facets is None:  # the first answer names the site's filters; then list with them applied
                    facets = facet_ids(data.get("facets") or [], self.company.facets)
                    if facets:
                        data = self._search(term, 0, facets)
                postings = data.get("jobPostings") or []
                for p in postings:
                    path = p.get("externalPath", "")
                    location = p.get("locationsText") or ""
                    job = finalize(self._job(
                        title=p.get("title", ""),
                        location=location,
                        country=primary_country(location),
                        remote=remote_kind(location),
                        url=f"https://{self.host}/{self.site}{path}",
                        description="",
                        description_truncated=True,
                        ats="workday",
                        ats_job_id=path.rsplit("_", 1)[-1] if path else p.get("title", ""),
                        board_token=self.tenant,
                        posted_at=posted_on(p.get("postedOn")),
                        source_note=path,
                    ))
                    jobs.setdefault(job.job_id, job)
                if len(postings) < PAGE or (page + 1) * PAGE >= int(data.get("total") or 0):
                    break
                oldest = posted_on(postings[-1].get("postedOn"))
                if browsing and oldest and oldest < datetime.now(timezone.utc) - timedelta(days=self.max_age_days):
                    break  # newest first: the rest are past the age limit
        return list(jobs.values())

    def hydrate(self, job: Job) -> Job:
        """Fetch one posting's details (only for new jobs that passed the free filters)."""
        path = job.source_note
        info = self.http.get_json(self.api + path).get("jobPostingInfo", {}) if path else {}
        job.description = html_to_text(info.get("jobDescription"))
        job.description_truncated = not job.description
        if info.get("location"):
            job.location = info["location"]
            job.country = primary_country(job.location, (info.get("country") or {}).get("descriptor"))
        if info.get("externalUrl"):
            job.url = info["externalUrl"]
        job.employment_type = info.get("timeType") or job.employment_type
        job.source_note = ""
        return job
