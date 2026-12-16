"""Lever public postings API (`mode=json`). It does not expose custom application questions."""

from __future__ import annotations

from typing import Any

from jobpipe.models import Job
from jobpipe.pipeline.normalize import finalize, html_to_text, parse_time, primary_country, remote_kind
from jobpipe.sources.base import CompanySource

API = "https://api.lever.co/v0/postings"


def parse_posting(item: dict[str, Any], token: str, company: str) -> Job:
    cats = item.get("categories") or {}
    location = cats.get("location") or ", ".join(cats.get("allLocations") or []) or ""
    parts = [item.get("descriptionPlain") or html_to_text(item.get("description"))]
    for lst in item.get("lists") or []:
        parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content'))}")
    parts.append(item.get("additionalPlain") or html_to_text(item.get("additional")))
    workplace = item.get("workplaceType") or ""
    return finalize(Job(
        source="lever",
        company=company,
        title=item.get("text", ""),
        location=location,
        country=primary_country(location, item.get("country")),
        remote=remote_kind(location, workplace if workplace != "unspecified" else ""),
        url=item.get("hostedUrl") or f"https://jobs.lever.co/{token}/{item['id']}",
        apply_url=item.get("applyUrl"),
        description="\n\n".join(p for p in parts if p).strip(),
        posted_at=parse_time(item.get("createdAt")),
        ats="lever",
        ats_job_id=str(item["id"]),
        board_token=token,
        departments=[cats.get("team", "")] if cats.get("team") else [],
        employment_type=cats.get("commitment"),
    ))


class LeverSource(CompanySource):
    kind = "lever"

    def fetch(self) -> list[Job]:
        token = self.company.board_token
        data = self.http.get_json(f"{API}/{token}", params={"mode": "json"})
        return [parse_posting(p, token, self.company.name) for p in data or []]
