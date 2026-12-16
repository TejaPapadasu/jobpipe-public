"""Eightfold-hosted career sites (Microsoft, Netflix): reads the same JSON the public, logged-out search page loads.

Checked 2026-10-26:
- robots.txt on apply.careers.microsoft.com and explore.jobs.netflix.net: `Disallow: /` with explicit
  `Allow: /careers`, `/api/apply` and `/api/pcsx` for every user agent.
- Microsoft's public search page calls GET /api/pcsx/search and GET /api/pcsx/position_details.
- Microsoft's Terms of Use ban scraping of its AI services; nothing found on reading job listings.
The adapter stays off until a company in config.yaml uses `ats: eightfold`. Search pages are fetched each poll;
a job's description is fetched only when the job is new and passed the free filters (`hydrate`).
A 403 or a robots disallow disables the adapter, and the company falls back to alerts and JSearch.
"""

from __future__ import annotations

from datetime import datetime, timezone

from jobpipe.config import Company, Config
from jobpipe.models import Job
from jobpipe.net.safe_http import SafeHttp
from jobpipe.pipeline.normalize import finalize, html_to_text, parse_time, primary_country, remote_kind
from jobpipe.sources.base import CompanySource

PAGE = 10


class EightfoldSource(CompanySource):
    kind = "eightfold"

    def __init__(self, cfg: Config, company: Company, http: SafeHttp, max_pages: int = 2) -> None:
        super().__init__(cfg, company, SafeHttp(cfg.http, f"eightfold:{company.key}", check_robots=True))
        self.base = (company.site or "").rstrip("/")
        self.domain = company.domain
        self.max_pages = max_pages
        self.api = company.api or "pcsx"

    def _terms(self) -> list[str]:
        return self.company.search_terms or [self.company.search_text or "software engineer"]

    def _search(self, term: str, start: int) -> list[dict]:
        params = {"query": term, "location": "", "start": str(start), "sort_by": "timestamp"}
        if self.domain:
            params["domain"] = self.domain
        if self.api == "pcsx":
            data = self.http.get_json(f"{self.base}/api/pcsx/search", params=params)
            return (data.get("data") or {}).get("positions") or []
        params["num"] = str(PAGE)
        return self.http.get_json(f"{self.base}/api/apply/v2/jobs", params=params).get("positions") or []

    def fetch(self) -> list[Job]:
        jobs: dict[str, Job] = {}
        for term in self._terms():
            for page in range(self.max_pages):
                positions = self._search(term, page * PAGE)
                for pos in positions:
                    job = self._parse(pos)
                    jobs.setdefault(job.job_id, job)
                if len(positions) < PAGE:
                    break
        return list(jobs.values())

    def _parse(self, pos: dict) -> Job:
        locations = pos.get("standardizedLocations") or pos.get("locations") or [pos.get("location") or ""]
        location = " | ".join(x for x in locations if x)
        ts = pos.get("postedTs") or pos.get("t_create")
        url = pos.get("publicUrl") or (self.base + pos["positionUrl"] if pos.get("positionUrl") else pos.get("canonicalPositionUrl"))
        desc = html_to_text(pos.get("jobDescription") or pos.get("job_description") or "")
        return finalize(self._job(
            title=pos.get("name", ""),
            location=location,
            country=primary_country(location),
            remote=remote_kind(location, pos.get("workLocationOption") or pos.get("work_location_option") or ""),
            url=url or f"{self.base}/careers/job/{pos.get('id')}",
            description=desc,
            description_truncated=not desc,
            posted_at=datetime.fromtimestamp(ts, tz=timezone.utc) if isinstance(ts, (int, float)) else parse_time(ts),
            ats="eightfold",
            ats_job_id=str(pos.get("id")),
            board_token=self.company.key,
            departments=[pos.get("department")] if pos.get("department") else [],
        ))

    def hydrate(self, job: Job) -> Job:
        """Fetch the full description for one job (only called for new jobs that passed the free filters)."""
        params = {"domain": self.domain} if self.domain else {}
        if self.api == "pcsx":
            data = self.http.get_json(f"{self.base}/api/pcsx/position_details",
                                      params={"position_id": job.ats_job_id, "hl": "en", **params})
            d = data.get("data") or {}
            job.description = html_to_text(d.get("jobDescription") or "")
            et = d.get("efcustomTextEmploymentType")
            job.employment_type = (et[0] if isinstance(et, list) and et else et) or job.employment_type
        else:
            d = self.http.get_json(f"{self.base}/api/apply/v2/jobs/{job.ats_job_id}", params=params)
            job.description = html_to_text(d.get("job_description") or "")
        job.description_truncated = not job.description
        return job
