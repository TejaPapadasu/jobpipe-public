"""Builds the list of sources for a run from config.yaml: company boards first, then the shared sources."""

from __future__ import annotations

from typing import Any

from jobpipe.config import Config
from jobpipe.net.safe_http import SafeHttp
from jobpipe.sources.ashby import AshbySource
from jobpipe.sources.fixture import FixtureSource
from jobpipe.sources.greenhouse import GreenhouseSource
from jobpipe.sources.lever import LeverSource

COMPANY_SOURCES: dict[str, Any] = {"greenhouse": GreenhouseSource, "lever": LeverSource, "ashby": AshbySource}


def _company_sources() -> dict[str, Any]:
    from jobpipe.sources.eightfold import EightfoldSource
    from jobpipe.sources.workday import WorkdaySource

    return {**COMPANY_SOURCES, "eightfold": EightfoldSource, "workday": WorkdaySource}


def wanted(name: str, kind: str, company_key: str | None, only: list[str] | None) -> bool:
    if not only:
        return True
    keys = {name.lower(), kind.lower()} | ({company_key} if company_key else set())
    return any(o.lower() in keys for o in only)


def build_sources(cfg: Config, *, http: SafeHttp, only: list[str] | None = None,
                  state: Any = None, google_creds: Any = None) -> list[Any]:
    if only and [o.lower() for o in only] == ["fixture"]:
        return [FixtureSource()]
    sources: list[Any] = []
    classes = _company_sources()
    for company in cfg.companies:
        if not company.enabled or company.ats == "alerts_only":
            continue
        cls = classes[company.ats]
        if not wanted(f"{company.ats}:{company.key}", company.ats, company.key, only):
            continue
        sources.append(cls(cfg, company, http))
    if cfg.jsearch.enabled and wanted("jsearch", "jsearch", None, only):
        from jobpipe.sources.jsearch import JSearchSource

        sources.append(JSearchSource(cfg, http, state))
    if cfg.simplify.enabled:
        from jobpipe.sources.simplify import SimplifySource

        for lst in cfg.simplify.lists:
            if wanted(f"simplify:{lst.name}", "simplify", None, only):
                sources.append(SimplifySource(cfg, lst, http, state))
    if cfg.gmail.enabled and google_creds is not None and wanted("gmail", "gmail", None, only):
        from jobpipe.sources.gmail_alerts import GmailAlertsSource

        sources.append(GmailAlertsSource(cfg, google_creds, state))
    if only and "fixture" in [o.lower() for o in only]:
        sources.append(FixtureSource())
    return sources
