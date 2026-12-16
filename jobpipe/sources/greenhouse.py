"""Greenhouse public Job Board API: list jobs with content, and a single job with application questions."""

from __future__ import annotations

from typing import Any

from jobpipe.models import Job
from jobpipe.pipeline.normalize import finalize, html_to_text, parse_time, primary_country, remote_kind
from jobpipe.sources.base import CompanySource

API = "https://boards-api.greenhouse.io/v1/boards"


def parse_job(item: dict[str, Any], token: str, company: str) -> Job:
    location = (item.get("location") or {}).get("name", "") or ""
    offices = [o.get("location") or o.get("name") or "" for o in item.get("offices") or []]
    meta = {m.get("name", ""): m.get("value") for m in item.get("metadata") or [] if isinstance(m, dict)}
    loc_type = str(meta.get("Location Type") or meta.get("Workplace Type") or "")
    country = primary_country(" | ".join([location] + offices))
    job = Job(
        source="greenhouse",
        company=item.get("company_name") or company,
        title=item.get("title", ""),
        location=location,
        country=country,
        remote=remote_kind(location, loc_type),
        url=item.get("absolute_url") or f"https://job-boards.greenhouse.io/{token}/jobs/{item['id']}",
        description=html_to_text(item.get("content")),
        posted_at=parse_time(item.get("first_published") or item.get("updated_at")),
        ats="greenhouse",
        ats_job_id=str(item["id"]),
        board_token=token,
        departments=[d.get("name", "") for d in item.get("departments") or []],
        employment_type=str(meta.get("Employment Type") or "") or None,
    )
    if company and job.company != company:
        job.company = company
    return finalize(job)


class GreenhouseSource(CompanySource):
    kind = "greenhouse"

    def fetch(self) -> list[Job]:
        token = self.company.board_token
        data = self.http.get_json(f"{API}/{token}/jobs", params={"content": "true"})
        return [parse_job(j, token, self.company.name) for j in data.get("jobs", [])]


def fetch_job_with_questions(http, token: str, job_id: str) -> dict:
    return http.get_json(f"{API}/{token}/jobs/{job_id}", params={"questions": "true"})
