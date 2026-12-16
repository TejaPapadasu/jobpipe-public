"""Rebuild the resumes of open All Jobs rows (`jobpipe rebuild-resumes`), after the profile or the resume layout changes.

Rows Teja applied to, or marked Applied or Not interested, keep the resume that was sent. For every other row:
- **tailored:** the posting is read again, screened (Haiku) and tailored (Opus), as a run would; the new PDF replaces
  the link, and `matched`/`missing` come from the new screen. The fit score, decision and Teja's columns stay.
- **base:** relinked to the current base PDF of its variant.

An unreadable posting leaves its row as it was. Each row is found again by job_id just before its write, since a CI
run may have moved rows meanwhile.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from jobpipe.llm.gateway import LLMAuthError
from jobpipe.log import get_logger
from jobpipe.models import Decision
from jobpipe.pipeline.render import load_variants, safe_name
from jobpipe.pipeline.run import JobOutcome, Pipeline
from jobpipe.pipeline.screen import pick_variant, screen_job
from jobpipe.sinks.drive import API as DRIVE_API
from jobpipe.sinks.table import JOBS, cell, is_frozen, now_iso

log = get_logger(__name__)


@dataclass
class Rebuilt:
    job_id: str
    company: str
    title: str
    kind: str  # tailored | base
    result: str  # would rebuild | rebuilt | relinked | left as it was: ...
    link: str = ""


def _table(p: Pipeline) -> tuple[list[str], list[list]]:
    rows = p.sink.store.read(JOBS)
    return ([str(h) for h in rows[0]] if rows else []), rows[1:]


def open_rows(p: Pipeline, job_ids: set[str] | None = None) -> list[dict]:
    """Rows with a resume that Teja hasn't applied with or ruled out."""
    header, rows = _table(p)
    out = []
    for r in rows:
        row = dict(zip(header, r))
        jid = str(row.get("job_id") or "")
        if jid and (not job_ids or jid in job_ids) and not is_frozen(row.get("status"), row.get("applied")) \
                and str(row.get("resume_type")) in ("tailored", "base"):
            out.append(row)
    return out


def _role_types(row: dict) -> list[str]:
    return [s.strip() for s in str(row.get("role_type") or "").split(",") if s.strip()]


def _base_variant(p: Pipeline, row: dict) -> str:
    """The variant the row's base PDF was built from (its Drive file name), else the one its role types pick."""
    m = re.search(r"/d/([\w-]+)", str(row.get("resume_link") or ""))
    if m and p.drive is not None:
        try:
            name = p.drive.creds.request("GET", f"{DRIVE_API}/{m.group(1)}", params={"fields": "name"}).json().get("name", "")
            rest = name.removeprefix(f"{safe_name(p.profile.full_name)}_Resume_")
            for key, variant in sorted(((safe_name(v).upper(), v) for v in load_variants(p.cfg)), key=lambda kv: -len(kv[0])):
                if rest.startswith(key):
                    return variant
        except Exception as e:
            log.info("base file name for %s unavailable: %s", row.get("job_id"), e)
    for role in _role_types(row):
        if role in p.cfg.resume.variant_for_role:
            return p.cfg.resume.variant_for_role[role]
    return p.cfg.resume.default_variant


def _retailor(p: Pipeline, row: dict) -> tuple[dict | None, str]:
    job = p._job_from_row(row)
    job.role_types = job.role_types or _role_types(row)
    why = p._read_posting(job)
    if why is not None:
        return None, f"left as it was: posting unreadable ({why})"
    screen = screen_job(job, p.cfg, p.profile, p.gateway)
    out = JobOutcome(job=job, screen=screen, decision=Decision(decision="tailor", resume_type="tailored",
                                                               variant=pick_variant(job, p.cfg, screen)))
    p._attach_tailored(out)  # a failing tailor falls back to the base resume, as in a run
    values = {"resume_type": out.resume_type, "resume_link": out.resume_link,
              "matched": ", ".join(screen.matched), "missing": ", ".join(screen.missing)}
    return values, "rebuilt" if out.resume_type == "tailored" else f"base resume: {out.error}"


def _write(p: Pipeline, job_id: str, values: dict) -> bool:
    header, rows = _table(p)
    col = header.index("job_id")
    for n, r in enumerate(rows, start=2):
        if col < len(r) and str(r[col]) == job_id:
            row = dict(zip(header, r))
            if is_frozen(row.get("status"), row.get("applied")):  # Teja applied meanwhile: keep the sent resume
                return False
            values = {**values, "last_updated": now_iso()}
            p.sink.store.update(JOBS, [(n, header.index(c) + 1, [cell(v)]) for c, v in values.items() if c in header])
            return True
    return False


def rebuild(p: Pipeline, job_ids: set[str] | None = None, apply: bool = False) -> list[Rebuilt]:
    """Without `apply`, only lists the rows (no Claude calls, no writes)."""
    if apply:
        p.state.merge_durable(p.sink.read_state())  # base PDFs a CI run already uploaded are reused
    results = []
    for row in open_rows(p, job_ids):
        kind = str(row["resume_type"])
        r = Rebuilt(str(row["job_id"]), str(row.get("company")), str(row.get("title")), kind,
                    "would rebuild" if kind == "tailored" else "would relink")
        results.append(r)
        if not apply:
            continue
        try:
            if kind == "tailored":
                values, r.result = _retailor(p, row)
            else:
                variant = _base_variant(p, row)
                with p._base_lock:
                    if variant not in p.base_links:
                        p.base_links[variant] = p._ensure_base(variant)
                values, r.result = {"resume_link": p.base_links[variant][1]}, f"relinked to base {variant}"
        except LLMAuthError:
            raise
        except Exception as e:
            values, r.result = None, f"left as it was: {type(e).__name__}: {str(e)[:160]}"
        if values is not None:
            r.link = values["resume_link"]
            try:  # a failed write (say, the network dropped) costs this row, not the rest
                if not _write(p, r.job_id, values):
                    r.result = "left as it was: the row was applied to or removed meanwhile"
            except Exception as e:
                r.result = f"left as it was: the Sheet write failed ({type(e).__name__}: {str(e)[:120]})"
        log.info("rebuild %s: %s", r.job_id, r.result)
    if apply:
        try:
            p.sink.write_state({k: v for k, v in p.state.durable_items().items() if k.startswith("drive:base:")})
        except Exception as e:
            log.warning("base links not mirrored to _state: %s", e)
    return results
