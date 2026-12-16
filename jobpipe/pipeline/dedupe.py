"""Dedupe jobs across sources. The same job from several sources keeps the ATS copy (full text and questions).
If the kept copy has no posting date, it takes one from another copy, so the age limits still apply."""

from __future__ import annotations

import re

from jobpipe.config import slug
from jobpipe.models import Job, normalize_text


def _title_key(job: Job) -> tuple[str, str]:
    title = normalize_text(re.sub(r"\(.*?\)", " ", job.title))
    return slug(job.company), title


def _city_tokens(location: str) -> set[str]:
    return {t for t in normalize_text(location).split() if len(t) > 2}


def dedupe(jobs: list[Job]) -> list[Job]:
    by_id: dict[str, Job] = {}
    for job in sorted(jobs, key=lambda j: -j.priority):
        existing = by_id.get(job.job_id)
        if existing is None:
            by_id[job.job_id] = job
        else:
            existing.posted_at = existing.posted_at or job.posted_at
            if job.source not in existing.alt_sources and job.source != existing.source:
                existing.alt_sources.append(job.source)

    # Cross-source: a lower-priority copy merges into an ATS job with the same company and title.
    ats_by_title: dict[tuple[str, str], list[Job]] = {}
    for job in by_id.values():
        if job.priority >= 90:
            ats_by_title.setdefault(_title_key(job), []).append(job)
    result: list[Job] = []
    for job in by_id.values():
        if job.priority >= 90:
            result.append(job)
            continue
        candidates = ats_by_title.get(_title_key(job), [])
        if len(candidates) > 1:
            tokens = _city_tokens(job.location)
            candidates = [c for c in candidates if tokens & _city_tokens(c.location)] or []
        if len(candidates) == 1:
            target = candidates[0]
            if job.source not in target.alt_sources:
                target.alt_sources.append(job.source)
            target.posted_at = target.posted_at or job.posted_at
            continue
        result.append(job)
    return result
