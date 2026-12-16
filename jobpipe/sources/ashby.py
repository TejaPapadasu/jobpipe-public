"""Ashby public posting API (job board)."""

from __future__ import annotations

from typing import Any

from jobpipe.models import Job
from jobpipe.pipeline.normalize import finalize, html_to_text, parse_time, primary_country, remote_kind
from jobpipe.sources.base import CompanySource

API = "https://api.ashbyhq.com/posting-api/job-board"


def parse_job(item: dict[str, Any], token: str, company: str) -> Job:
    locations = [item.get("location") or ""] + [s.get("location", "") for s in item.get("secondaryLocations") or []]
    location = " | ".join(x for x in locations if x)
    addr_country = ((item.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
    workplace = item.get("workplaceType") or ("Remote" if item.get("isRemote") else "")
    return finalize(Job(
        source="ashby",
        company=company,
        title=item.get("title", ""),
        location=location,
        country=primary_country(location, addr_country),
        remote=remote_kind(location, str(workplace)),
        url=item.get("jobUrl") or f"https://jobs.ashbyhq.com/{token}/{item['id']}",
        apply_url=item.get("applyUrl"),
        description=item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml")),
        posted_at=parse_time(item.get("publishedAt")),
        ats="ashby",
        ats_job_id=str(item["id"]),
        board_token=token,
        departments=[x for x in (item.get("department"), item.get("team")) if x],
        employment_type=item.get("employmentType"),
    ))


class AshbySource(CompanySource):
    kind = "ashby"

    def fetch(self) -> list[Job]:
        token = self.company.board_token
        data = self.http.get_json(f"{API}/{token}", params={"includeCompensation": "true"})
        return [parse_job(j, token, self.company.name) for j in data.get("jobs", []) if j.get("isListed", True)]
