"""`jobpipe prune-sheet`: delete Sheet rows for postings that are too old for the age limits or no longer open.

A dry run by default; `--apply` deletes. Rows where Teja changed the status, ticked applied or wrote notes are kept, and
answer rows go only with their job row.
- Posting dates come from the live boards and the Simplify lists. A row is "no longer open" only when its source
  was checked and the posting is gone.
- Rows from sources that can't be listed again (alert emails, JSearch) or that failed to load are judged by the
  date jobpipe first saw them: the posting is at least that old.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from jobpipe.config import Config
from jobpipe.log import get_logger
from jobpipe.pipeline.prefilter import too_old
from jobpipe.sinks.table import ANSWERS, JOBS, SKIPPED, row_ranges, worked_on
from jobpipe.sources.registry import build_sources
from jobpipe.sources.simplify import SimplifySource, parse_listing

log = get_logger(__name__)


def open_postings(cfg: Config, http: Any, state: Any) -> tuple[dict[str, SimpleNamespace], set[str]]:
    """job_id -> (posted_at,) for every posting the sources list right now, plus what was checked:
    "source|company" for each board that listed jobs, "source|*" for a whole Simplify list."""
    posted: dict[str, SimpleNamespace] = {}
    checked: set[str] = set()
    for src in build_sources(cfg, http=http, state=state):
        if src.name == "jsearch":
            continue  # paid calls: JSearch rows are judged by the date found
        try:
            if isinstance(src, SimplifySource):  # every open listing, not only the recent ones fetch() returns
                jobs = [parse_listing(x, cfg, src.lst.name) for x in src._listings()]
            else:
                jobs = src.fetch()
        except Exception as e:
            log.warning("%s skipped: %s", src.name, e)
            continue
        if isinstance(src, SimplifySource):
            checked.add(f"{src.name}|*")
        for j in jobs:
            posted[j.job_id] = SimpleNamespace(posted_at=j.posted_at)
            checked.add(f"{j.source}|{j.company}")
    return posted, checked


def _was_checked(row: dict, checked: set[str]) -> bool:
    source = str(row.get("source") or "").split(",")[0].strip()
    return f"{source}|{row.get('company')}" in checked or f"{source}|*" in checked


def _found_too_long_ago(row: dict, tab: str, cfg: Config) -> bool:
    """The first-seen date (end of that day, so a row is never cut early) against the age limits."""
    try:
        day = datetime.strptime(str(row.get("date_found" if tab == JOBS else "date") or ""), "%Y-%m-%d")
    except ValueError:
        return False
    return too_old(SimpleNamespace(posted_at=(day + timedelta(days=1)).astimezone()), cfg)


def prune(cfg: Config, store: Any, posted: dict[str, SimpleNamespace], checked: set[str],
          apply: bool) -> dict[str, dict[str, int]]:
    report: dict[str, dict[str, int]] = {}
    gone: set[str] = set()
    for tab in (JOBS, ANSWERS, SKIPPED):
        rows = store.read(tab)
        if len(rows) < 2:
            continue
        header = [str(h) for h in rows[0]]
        idx, why = [], {"kept": 0}
        for n, row in enumerate(rows[1:], start=1):
            d = dict(zip(header, row))
            jid = str(d.get("job_id", ""))
            if tab == ANSWERS:
                reason = "job row deleted" if jid in gone else None
            else:
                info = posted.get(jid)
                if info is not None:
                    reason = "too old" if too_old(info, cfg) else None
                elif _was_checked(d, checked):
                    reason = "no longer open"
                else:
                    reason = "too old" if _found_too_long_ago(d, tab, cfg) else None
            if reason and tab == JOBS and worked_on(d):
                reason = None
            if reason:
                idx.append(n)
                why[reason] = why.get(reason, 0) + 1
                if tab == JOBS:
                    gone.add(jid)
            else:
                why["kept"] += 1
        report[tab] = why
        if apply and idx:
            sid = store.sheet_ids(refresh=True)[tab]
            reqs = [{"deleteDimension": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": a, "endIndex": b}}}
                    for a, b in row_ranges(idx)]
            for k in range(0, len(reqs), 400):
                store.batch(reqs[k:k + 400])
    return report
