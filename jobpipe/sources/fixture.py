"""Sample jobs from jobpipe/data/sample_jobs.yaml, for dry runs and tests. Makes no network calls."""

from __future__ import annotations

from datetime import datetime, timezone
from importlib import resources

import yaml

from jobpipe.models import Job
from jobpipe.pipeline.normalize import finalize


class FixtureSource:
    name = "fixture"

    def __init__(self, items: list[dict] | None = None) -> None:
        self.items = items

    def fetch(self) -> list[Job]:
        items = self.items
        if items is None:
            items = yaml.safe_load(resources.files("jobpipe.data").joinpath("sample_jobs.yaml").read_text(encoding="utf-8"))
        jobs = []
        for item in items:
            data = {"source": "fixture", "posted_at": datetime.now(timezone.utc), **item}
            jobs.append(finalize(Job(**data)))
        return jobs
