"""The common source interface. Every source returns `Job` objects and never writes anywhere."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from jobpipe.config import Company, Config
from jobpipe.models import Job
from jobpipe.net.safe_http import SafeHttp


@dataclass
class SourceResult:
    name: str
    jobs: list[Job] = field(default_factory=list)
    error: str | None = None
    blocked: bool = False
    calls: int = 0


class Source(Protocol):
    name: str

    def fetch(self) -> list[Job]: ...


class CompanySource:
    """Base for per-company sources (one ATS board, one career site)."""

    kind = "base"

    def __init__(self, cfg: Config, company: Company, http: SafeHttp) -> None:
        self.cfg = cfg
        self.company = company
        self.http = http
        self.name = f"{self.kind}:{company.key}"

    def fetch(self) -> list[Job]:  # pragma: no cover - interface
        raise NotImplementedError

    def _job(self, **kw) -> Job:
        kw.setdefault("company", self.company.name)
        kw.setdefault("source", self.kind)
        return Job(**kw)
