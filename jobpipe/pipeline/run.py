"""The orchestrator: fetch -> normalize/dedupe -> prefilter -> screen -> resume -> answers -> Sheet -> notify.

Guarantees:
- One failing source or job never stops the run; it is logged and the run continues.
- Every company is treated the same (since 2026-12-15). Jobs are screened in priority order up to
  screen.max_screen_per_run; the highest fits are tailored first, up to screen.max_tailor_per_run, and the rest get
  the base resume now and a tailored one on a later run. A posting that can't be read gets a base-resume row with no
  fit score, retried later. A job whose screen fails is not written, so the next run tries it again.
- Dry runs make real fetches, use the mock LLM, and write nothing (Sheet, Drive, state, files, notifications).
- Jobs marked Applied or Not interested are never resurfaced.
"""

from __future__ import annotations

import concurrent.futures as cf
import threading
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jobpipe.config import Config, env
from jobpipe.llm.gateway import LLMAuthError, LLMError, LLMGateway, LLMUsage, make_backend
from jobpipe.log import RUN_ID, get_logger
from jobpipe.models import Answer, Decision, Job, Question, RunStats, ScreenResult
from jobpipe.net.safe_http import SafeHttp, SourceBlocked
from jobpipe.pipeline import answers as answers_mod
from jobpipe.pipeline import condense as condense_mod
from jobpipe.pipeline.dedupe import dedupe
from jobpipe.pipeline.prefilter import dealbreaker_flags, info_flags, prefilter, too_old
from jobpipe.pipeline.render import (RenderError, base_filename, base_key, fit_and_compile,
                                     tailored_filename)
from jobpipe.pipeline.screen import decide, pick_variant, screen_job
from jobpipe.pipeline.tailor import base_content, tailor
from jobpipe.profile_index import ProfileIndex, load_profile
from jobpipe.sinks.notify import Alert, in_quiet_hours, job_alert, make_notifier
from jobpipe.sinks.table import JOBS, SKIPPED, CsvStore, MemoryStore, TabbedSink
from jobpipe.sources.posting import PostingUnreadable, fill_posting, has_posting
from jobpipe.sources.registry import build_sources
from jobpipe.state import State

log = get_logger(__name__)
DEFERRED_FLAGS = ("screen_deferred", "tailor_deferred")


RETRY_FLAGS = DEFERRED_FLAGS + ("error:screen", "error:resume", "no_posting_text")  # rows redone on the next run
UNREADABLE_RETRY_HOURS = 12  # an unreadable posting is tried again after this long
HEALTH_ALERT_STREAK = 3


@dataclass
class RunOptions:
    dry_run: bool = False
    limit: int | None = None
    sources: list[str] | None = None
    notify: bool = True
    max_age_days: int | None = None
    mode: str = "full"


@dataclass
class JobOutcome:
    job: Job
    screen: ScreenResult | None = None
    decision: Decision | None = None
    resume_type: str = "none"
    resume_link: str = ""
    resume_path: str = ""
    questions: list[Question] = field(default_factory=list)
    answers: list[Answer] = field(default_factory=list)
    questions_count: Any = ""
    error: str | None = None
    stage: str = "screen"  # Skipped tab stage for a skip; "read" and "prefilter" skips are rechecked every run


class ReadOnlyStore(MemoryStore):
    """Dry runs: read the real Sheet once per tab, keep every write in memory."""

    def __init__(self, inner: Any) -> None:
        super().__init__()
        self.inner = inner

    def _load(self, tab: str) -> None:
        if tab not in self.tabs:
            try:
                self.tabs[tab] = self.inner.read(tab)
            except Exception:  # missing tab in a dry run is fine
                self.tabs[tab] = []

    def ensure_tab(self, tab: str, header: list[str], hidden: bool = False) -> None:
        self._load(tab)
        super().ensure_tab(tab, header, hidden)

    def read(self, tab: str) -> list[list[Any]]:
        self._load(tab)
        return super().read(tab)

    def update(self, tab, updates):
        self._load(tab)
        super().update(tab, updates)

    def append(self, tab, rows):
        self._load(tab)
        return super().append(tab, rows)

    def delete_rows(self, tab, rows):
        self._load(tab)
        super().delete_rows(tab, rows)

    def rename_tab(self, old, new):  # dry runs: read the tab under whichever name the real Sheet has
        self._load(new)
        if not self.tabs[new]:
            self._load(old)
            if self.tabs.get(old):
                self.tabs[new] = self.tabs.pop(old)


class Pipeline:
    def __init__(self, cfg: Config, opts: RunOptions, *, profile: ProfileIndex | None = None, sink: TabbedSink | None = None,
                 gateway: LLMGateway | None = None, state: State | None = None, sources: list[Any] | None = None,
                 http: SafeHttp | None = None, notifier: Any = None, drive: Any = None, compiler: Any = None,
                 google_creds: Any = None) -> None:
        self.cfg = cfg
        self.opts = opts
        self.stats = RunStats(run_id=RUN_ID, mode=opts.mode, dry_run=opts.dry_run)
        self.profile = profile or load_profile(cfg)
        self.http = http or SafeHttp(cfg.http, "sources")
        self.google_creds = google_creds
        self.drive = drive
        self.compiler = compiler
        if gateway is None:
            usage = LLMUsage()
            backend_cfg = cfg if not opts.dry_run else cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"backend": "mock"})})
            gateway = LLMGateway(make_backend(backend_cfg), usage)
        self.gateway = gateway
        self.state = state or State(cfg.path("state/jobpipe.sqlite"), read_only=opts.dry_run)
        self.sink = sink or self._default_sink()
        self.sources = sources
        self.notifier = notifier if notifier is not None else (make_notifier(cfg, opts.dry_run) if opts.notify else None)
        self.base_links: dict[str, tuple[str, str]] = {}  # variant -> (path, link)
        self.out_dir = cfg.path(cfg.resume.out_dir)
        self.health_alerts: list[str] = []
        self.stopped = False
        self.seen: dict[str, dict] = {}  # the Sheet's rows by job_id, as the run started
        self._base_lock = threading.Lock()
        self._condense_lock = threading.Lock()
        self._condensed_store: dict[str, dict] | None = None
        self.baseline_counts: dict[str, int] = {}
        self.job_source: dict[str, str] = {}
        self.source_objs: dict[str, Any] = {}
        self.inserted: dict[str, str] = {}

    def _default_sink(self) -> TabbedSink:
        if self.cfg.google.enabled and self.google_creds is not None:
            from jobpipe.sinks.sheets import open_sheet

            sink, _ = open_sheet(self.cfg, self.google_creds)
            if self.opts.dry_run:
                sink = TabbedSink(ReadOnlyStore(sink.store), sink.link_base)
            return sink
        if self.opts.dry_run:
            folder = self.cfg.path(self.cfg.resume.out_dir) / "sheet"
            inner = CsvStore(folder) if folder.exists() else MemoryStore()
            return TabbedSink(ReadOnlyStore(inner))
        return TabbedSink(CsvStore(self.cfg.path(self.cfg.resume.out_dir) / "sheet"))

    # -----------------------------------------------------------------------------------------
    def run(self) -> tuple[RunStats, list[JobOutcome], list[tuple[Job, str]]]:
        outcomes: list[JobOutcome] = []
        filtered: list[tuple[Job, str]] = []
        try:
            self.sink.setup()
            self.state.merge_durable(self.sink.read_state())
            seen = self.seen = self.sink.load_seen()
            jobs = self._fetch_all()
            self.stats.bump("fetched", len(jobs))
            jobs = dedupe(jobs)
            if self.opts.max_age_days:
                self.cfg = self.cfg.model_copy(update={"filters": self.cfg.filters.model_copy(update={"max_age_days": self.opts.max_age_days})})
            fresh = []
            for job in jobs:
                s = seen.get(job.job_id)
                if too_old(job, self.cfg):  # every source, every path: no screening, no retries, no new rows
                    if s is None:
                        self.stats.bump("too_old")
                    continue
                if s is None:
                    fresh.append(job)
                    self.stats.bump("new")
                elif self._rereading_later(job, s):
                    continue
                elif s["tab"] == JOBS and not s.get("frozen") and any(f in s["flags"] for f in RETRY_FLAGS):
                    fresh.append(job)  # finish deferred or failed work
                elif s["tab"] == SKIPPED and s.get("stage") in ("prefilter", "read"):
                    fresh.append(job)  # free filters and unreadable postings are retried, so a fix reaches them
            result = prefilter(fresh, self.cfg)
            filtered = result.filtered
            self.stats.bump("filtered", sum(1 for j, _ in filtered if j.job_id not in seen))
            kept = sorted(result.kept, key=self._priority)
            if self.opts.limit is not None:
                kept = kept[: self.opts.limit]
            outcomes = self._process(kept, seen)
            outcomes += self._review_pass()
        except LLMAuthError as e:  # every later call would fail too: stop, write nothing half-done
            self.stopped = True
            self.stats.errors.append(f"run: stopped, {e}")
            self.health_alerts.append(f"Run stopped: {e}")
            log.error("run stopped: %s", e)
        except Exception as e:  # last-resort guard: record and still write what we have
            self.stats.errors.append(f"run: {type(e).__name__}: {e}")
            log.error("run failed: %s\n%s", e, traceback.format_exc())
        finally:
            self._write(outcomes, filtered)
            self._notify(outcomes)
            self.stats.finished_at = datetime.now(timezone.utc)
            self._write_run()
        return self.stats, outcomes, filtered

    def _priority(self, job: Job) -> tuple:
        """Entry-level matches, unknown level, other levels; clear role matches before ambiguous; newest first."""
        level = 0 if job.seniority in self.cfg.selected_seniority else (1 if job.seniority is None else 2)
        ambiguous = "role_type:ambiguous" in job.flags
        return (level, ambiguous, -(job.posted_at.timestamp() if job.posted_at else 0))

    # -- fetch --------------------------------------------------------------------------------
    def _fetch_all(self) -> list[Job]:
        sources = self.sources if self.sources is not None else build_sources(
            self.cfg, http=self.http, only=self.opts.sources, state=self.state,
            google_creds=self.google_creds)
        jobs: list[Job] = []
        for src in sources:
            name = src.name
            if (why := self.state.is_disabled(name)) and not self.opts.sources:
                self.stats.notes.append(f"{name} disabled: {why}")
                continue
            try:
                found = src.fetch()
                streak = self.state.record_health(name, True, len(found))
                log.info("%s: %d jobs", name, len(found))
                if found and not self.state.get(f"baseline:{name}"):
                    self.baseline_counts[name] = 0  # a source's first run: one summary push, not one per job
                self.source_objs[name] = src
                for j in found:
                    self.job_source.setdefault(j.job_id, name)
                jobs.extend(found)
            except SourceBlocked as e:
                self.state.disable(name, str(e))
                streak = self.state.record_health(name, False, 0, str(e))
                self.stats.errors.append(f"{name}: blocked, adapter disabled ({e})")
                self.health_alerts.append(f"{name} was blocked and is now disabled: {e}")
                continue
            except Exception as e:
                streak = self.state.record_health(name, False, 0, f"{type(e).__name__}: {e}")
                self.stats.errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
                log.warning("%s failed: %s", name, e)
            if streak == HEALTH_ALERT_STREAK:
                self.health_alerts.append(f"{name}: 0 jobs or errors for {streak} runs in a row")
        return jobs

    # -- per job ------------------------------------------------------------------------------
    def _process(self, kept: list[Job], seen: dict[str, dict]) -> list[JobOutcome]:
        """Screen (up to the screen cap), share out tailoring by fit, then build resumes and answer drafts."""
        cfg = self.cfg
        to_screen, reads, waiting = [], {}, {}
        for job in kept:  # in priority order; a job past a cap isn't written, so the next run picks it up
            src = self.source_objs.get(self.job_source.get(job.job_id, ""))
            cap = getattr(src, "max_reads_per_run", None)
            if cap is not None and self._will_read(job, src):  # a site that limits how fast it may be read
                host = getattr(src, "read_host", src.name)
                if reads.get(host, 0) >= cap:
                    waiting[host] = waiting.get(host, 0) + 1
                    continue
                reads[host] = reads.get(host, 0) + 1
            to_screen.append(job)
        for host, n in waiting.items():
            self.stats.notes.append(f"{n} jobs left for the next run ({host} read cap)")
        if len(to_screen) > cfg.screen.max_screen_per_run:
            self.stats.notes.append(f"{len(to_screen) - cfg.screen.max_screen_per_run} jobs left for the next run (screen cap)")
            to_screen = to_screen[: cfg.screen.max_screen_per_run]
        outcomes = self._in_parallel(self._screen_one, to_screen)
        self._share_tailoring(outcomes)
        outcomes = self._in_parallel(self._finish_one, outcomes)
        order = {j.job_id: i for i, j in enumerate(kept)}
        outcomes.sort(key=lambda o: order.get(o.job.job_id, 10**9))
        return outcomes

    def _will_read(self, job: Job, src: Any) -> bool:
        """Processing the job would fetch its posting page from the source's site now."""
        return not (has_posting(job) or self.state.is_disabled(src.name)
                    or self.state.cache_get(f"unreadable:{job.job_id}", UNREADABLE_RETRY_HOURS) is not None)

    def _in_parallel(self, fn: Any, items: list[Any]) -> list[JobOutcome]:
        results: list[JobOutcome] = []
        with cf.ThreadPoolExecutor(max_workers=self.cfg.llm.concurrency) as pool:
            futures = {pool.submit(fn, item): item for item in items}
            try:
                for fut in cf.as_completed(futures):
                    results.append(fut.result())
            except LLMAuthError:
                for f in futures:
                    f.cancel()
                raise
        return results

    def _share_tailoring(self, outcomes: list[JobOutcome]) -> None:
        """The highest fits are tailored, up to screen.max_tailor_per_run; the rest get the base resume now and are
        tailored on a later run (flag tailor_deferred)."""
        wanted = sorted((o for o in outcomes if o.decision is not None and o.decision.decision == "tailor"),
                        key=lambda o: -(o.screen.fit_score if o.screen else 0))
        cap = self.cfg.screen.max_tailor_per_run
        for o in wanted[cap:]:
            d = o.decision
            o.decision = Decision(decision="base", resume_type="base", variant=d.variant, reason=d.reason,
                                  flags=d.flags + ["tailor_deferred"])
            o.job.add_flag("tailor_deferred")
        if len(wanted) > cap:
            self.stats.notes.append(f"{len(wanted) - cap} jobs get a base resume now and a tailored one later (tailor cap)")

    def _rereading_later(self, job: Job, seen: dict) -> bool:
        """A row that waits only on an unreadable posting is left alone until its retry comes round."""
        waits = [f for f in RETRY_FLAGS if f in seen["flags"]]
        unread = waits == ["no_posting_text"] if seen["tab"] == JOBS else seen.get("stage") == "read"
        return unread and self.state.cache_get(f"unreadable:{job.job_id}", UNREADABLE_RETRY_HOURS) is not None

    def _read_posting(self, job: Job) -> str | None:
        """Make sure the job has its full posting before any Claude call. Returns why it couldn't, or None."""
        if has_posting(job):
            return None
        key = f"unreadable:{job.job_id}"
        recent = self.state.cache_get(key, UNREADABLE_RETRY_HOURS)
        if recent is not None:
            return str(recent)
        src = self.source_objs.get(self.job_source.get(job.job_id, ""))
        why = None
        if hasattr(src, "hydrate"):  # the source's own reader (Workday and Eightfold detail APIs)
            try:
                src.hydrate(job)
            except PostingUnreadable as e:  # the source says no: don't fetch the page another way
                why = str(e)
                alert = f"{src.name} is now disabled: {why}"
                if self.state.is_disabled(src.name) and not any(a.startswith(f"{src.name} is now disabled") for a in self.health_alerts):
                    self.health_alerts.append(alert)
            except Exception as e:
                log.info("details API for %s failed, trying the page: %s", job.job_id, e)
        try:
            if why is None and not has_posting(job):
                fill_posting(job, self.http)
            if why is None:
                return None
        except PostingUnreadable as e:
            why = str(e)
        except Exception as e:
            why = f"{type(e).__name__}: {str(e)[:160]}"
        self.state.cache_put(key, why)
        log.info("posting for %s unreadable: %s", job.job_id, why)
        return why

    def _unreadable(self, job: Job, why: str) -> JobOutcome:
        """No posting text means no fit score, no tailoring and no answers: a base-resume row, sorted below every scored
        job in the Apply these first tab, and read again on a later run."""
        self.stats.bump("unreadable")
        job.add_flag("no_posting_text")
        return JobOutcome(job=job, decision=Decision(
            decision="base", resume_type="base", variant=pick_variant(job, self.cfg),
            reason=f"Couldn't read the posting ({why}), so no fit score or tailored resume yet; base resume for now, "
                   "retried on later runs"))

    def _screen_one(self, job: Job) -> JobOutcome:
        """Read the full posting, check it again for free, then screen it (Haiku) and decide."""
        out = JobOutcome(job=job)
        read_now = not has_posting(job)
        why = self._read_posting(job)
        if why is not None:
            return self._unreadable(job, why)
        if read_now:  # the free visa check again, now on the full text
            for f in dealbreaker_flags(job, self.cfg) + info_flags(job):
                job.add_flag(f)
            hits = [f for f in job.flags if f.startswith("dealbreaker:")]
            if hits:
                out.decision = Decision(decision="skip", reason=hits[0].replace("dealbreaker:", "dealbreaker: "))
                out.stage = "prefilter"
                return out
        try:
            out.screen = screen_job(job, self.cfg, self.profile, self.gateway)
            self.stats.bump("screened")
            out.decision = decide(job, out.screen, self.cfg)
            for f in out.decision.flags:
                job.add_flag(f)
            job.flags = [f for f in job.flags if f != "screen_deferred"]
        except LLMAuthError:
            raise
        except Exception as e:  # never written, so the next run screens it again
            out.error = f"screen: {type(e).__name__}: {str(e)[:200]}"
            log.warning("%s %s", job.job_id, out.error)
            self.stats.errors.append(f"{job.job_id} {out.error}")
        return out

    def _finish_one(self, out: JobOutcome) -> JobOutcome:
        """The resume (tailored or base), then technical questions and answer drafts for a screened job."""
        job, d = out.job, out.decision
        if d is None or d.decision == "skip":
            return out
        try:
            if d.decision == "tailor":
                self._attach_tailored(out)
            else:
                self._attach_base(out, d.variant or self.cfg.resume.default_variant)
        except LLMAuthError:
            raise
        except Exception as e:
            job.add_flag("error:resume")
            out.error = (out.error + "; " if out.error else "") + f"resume: {type(e).__name__}: {str(e)[:200]}"
            if out.resume_type == "none":
                try:
                    self._attach_base(out, d.variant or self.cfg.resume.default_variant)
                except Exception as e2:  # still write the row
                    out.error += f"; base: {e2}"
        if out.screen is None:
            return out  # no posting text: questions and drafts wait until it can be read
        try:
            self._questions_and_answers(out)
        except LLMAuthError:
            raise
        except Exception as e:
            job.add_flag("error:answers")
            out.error = (out.error + "; " if out.error else "") + f"answers: {type(e).__name__}: {str(e)[:160]}"
        return out

    # -- resumes ------------------------------------------------------------------------------
    def _attach_base(self, out: JobOutcome, variant: str) -> None:
        out.resume_type = "base"
        if self.opts.dry_run:
            out.resume_link = f"(dry run) base:{variant}"
            return
        with self._base_lock:  # screening threads share one PDF per variant
            if variant not in self.base_links:
                self.base_links[variant] = self._ensure_base(variant)
        out.resume_path, out.resume_link = self.base_links[variant]

    def _condensed(self) -> dict[str, dict]:
        """One- and two-line bullet versions, made once (Opus) for bullets that have none yet. Dry runs only read."""
        with self._condense_lock:
            if self._condensed_store is None:
                store = condense_mod.load(self.cfg, self.profile)
                if not self.opts.dry_run and condense_mod.missing(self.profile, store):
                    store = condense_mod.condense(self.cfg, self.profile, self.gateway, store)
                    condense_mod.save(self.cfg, store)
                self._condensed_store = store
            return self._condensed_store

    def _ensure_base(self, variant: str) -> tuple[str, str]:
        condensed = self._condensed()
        content, tag = base_content(variant, self.cfg, self.profile, self.gateway, self.state, condensed)
        key = f"{base_key(self.cfg, self.profile, variant, condensed)}-{tag}"
        path = self.out_dir / "base" / base_filename(self.profile, variant)
        state_key = f"drive:base:{variant}"
        cached = self.state.get(state_key) or {}
        current = cached.get("key") == key
        if current and (cached.get("link") or (self.drive is None and path.exists())):
            return str(path), cached.get("link") or str(path)
        if not (current and path.exists()):  # a local-only build is reused once Drive is turned on
            fit_and_compile(content, self.profile, self.cfg, path, compiler=self.compiler)
        link = str(path)
        if self.drive is not None:
            _, link = self.drive.upload_pdf(path, subfolder="base")
        self.state.set(state_key, {"key": key, "link": link if self.drive else ""})
        return str(path), link

    def _attach_tailored(self, out: JobOutcome) -> None:
        job = out.job
        variant = out.decision.variant or self.cfg.resume.default_variant
        if self.opts.dry_run:
            out.resume_type = "tailored"
            out.resume_link = f"(dry run) would tailor from {variant}"
            return
        try:
            content, _plan = tailor(job, self.cfg, self.profile, self.gateway, out.screen, variant, self._condensed())
            path = self.out_dir / datetime.now().strftime("%Y-%m") / tailored_filename(self.cfg, self.profile, job.company, job.title)
            fit_and_compile(content, self.profile, self.cfg, path, compiler=self.compiler)
        except LLMAuthError:
            raise
        except (LLMError, RenderError) as e:
            job.add_flag("tailor_failed")
            out.error = f"tailor: {str(e)[:200]}"
            self._attach_base(out, variant)
            return
        out.resume_type = "tailored"
        out.resume_path = str(path)
        out.resume_link = str(path)
        if self.drive is not None:
            _, out.resume_link = self.drive.upload_pdf(path)
        self.stats.bump("tailored")

    # -- questions ----------------------------------------------------------------------------
    def _questions_and_answers(self, out: JobOutcome) -> None:
        job = out.job
        if job.ats == "greenhouse" and job.board_token and job.ats_job_id and job.source != "fixture" and not self.opts.dry_run:
            from jobpipe.sources.greenhouse import fetch_job_with_questions

            try:
                raw = fetch_job_with_questions(self.http, job.board_token, job.ats_job_id)
                out.questions = answers_mod.greenhouse_questions(raw)
            except Exception as e:
                log.info("questions for %s unavailable: %s", job.job_id, e)
        # Only technical questions are kept; Teja answers name, visa, dates and the like by hand.
        out.questions = answers_mod.technical_questions(out.questions)
        out.questions_count = len(out.questions) if job.ats == "greenhouse" else "unknown until opened"
        if self.cfg.answers.mode != "eager":
            return
        if self.opts.dry_run:
            out.answers = [Answer(q_index=q.q_index, answer="", status="NEEDS YOU", note="(dry run) would draft")
                           for q in out.questions]
            return
        out.answers = answers_mod.draft_answers(job, self.cfg, self.profile, self.gateway, out.questions)

    def _review_pass(self, max_jobs: int = 10) -> list[JobOutcome]:
        """Rows Teja set to Reviewing that have no drafts yet get questions and answers now."""
        if self.opts.dry_run:
            return []
        answered = self.sink.answered_job_ids()
        todo = [r for r in self.sink.jobs_with_status("Reviewing")
                if str(r.get("job_id")) not in answered and not self.state.get(f"reviewed:{r.get('job_id')}")][:max_jobs]
        outs = []
        for row in todo:
            job = self._job_from_row(row)
            out = JobOutcome(job=job, resume_link=str(row.get("resume_link") or ""), resume_type="review")
            try:
                if self.cfg.answers.mode != "eager":
                    self.cfg = self.cfg.model_copy(update={"answers": self.cfg.answers.model_copy(update={"mode": "eager"})})
                self._questions_and_answers(out)
                self.state.set(f"reviewed:{job.job_id}", True)  # no technical questions: don't refetch every run
                outs.append(out)
                self.stats.bump("review_drafts")
            except Exception as e:
                self.stats.errors.append(f"review {job.job_id}: {type(e).__name__}: {str(e)[:160]}")
        return outs

    def _job_from_row(self, row: dict) -> Job:
        jid = str(row.get("job_id"))
        ats, _, rest = jid.partition(":")
        token, _, ats_id = rest.partition(":")
        if ats in ("greenhouse", "lever", "ashby") and token and ats_id:
            from jobpipe.sources.detect import fetch_job_by_url

            url = {"greenhouse": f"https://job-boards.greenhouse.io/{token}/jobs/{ats_id}",
                   "lever": f"https://jobs.lever.co/{token}/{ats_id}", "ashby": f"https://jobs.ashbyhq.com/{token}/{ats_id}"}[ats]
            try:
                job = fetch_job_by_url(url, self.http, str(row.get("company")))
                job.job_id = jid
                return job
            except Exception as e:
                log.info("could not refetch %s: %s", jid, e)
        return Job(job_id=jid, source=str(row.get("source") or "sheet").split(",")[0], company=str(row.get("company")),
                   title=str(row.get("title")), location=str(row.get("location") or ""), url=str(row.get("url") or "https://example.invalid"))

    # -- output -------------------------------------------------------------------------------
    def job_row(self, out: JobOutcome) -> dict:
        j, s, d = out.job, out.screen, out.decision
        flags = list(j.flags)
        if out.error and not any(f.startswith("error:") for f in flags):
            flags.append("error")
        return {
            "job_id": j.job_id, "date_found": datetime.now().strftime("%Y-%m-%d"), "company": j.company, "title": j.title,
            "location": j.location, "remote": j.remote, "source": ", ".join([j.source] + j.alt_sources),
            "source_note": j.source_note, "url": j.url,
            "role_type": ", ".join((s.role_type if s else []) or j.role_types),
            "fit_score": s.fit_score if s else "", "decision": d.decision if d else "",
            "matched": ", ".join(s.matched) if s else "", "missing": ", ".join(s.missing) if s else "",
            "flags": ", ".join(flags), "reason": (d.reason if d else "") + (f" [error: {out.error}]" if out.error else ""),
            "resume_type": out.resume_type, "resume_link": out.resume_link, "questions_count": out.questions_count,
        }

    def _worked_on_skip_row(self, out: JobOutcome) -> dict:
        """A row Teja worked on stays when its job is skipped: it shows the skip, keeps its resume, stops retrying."""
        old = [f.strip() for f in str(self.seen.get(out.job.job_id, {}).get("flags", "")).split(",") if f.strip()]
        flags = [f for f in old if f not in RETRY_FLAGS] + [f for f in out.job.flags if f not in old]
        return {"job_id": out.job.job_id, "decision": "skip", "reason": out.decision.reason, "flags": ", ".join(flags)}

    def _write(self, outcomes: list[JobOutcome], filtered: list[tuple[Job, str]]) -> None:
        skipped_rows = []
        today = datetime.now().strftime("%Y-%m-%d")
        skips: dict[str, JobOutcome] = {}  # every job skipped this run, by id
        for job, reason in filtered:
            skips[job.job_id] = JobOutcome(job=job, decision=Decision(decision="skip", reason=reason), stage="prefilter")
            skipped_rows.append({"job_id": job.job_id, "date": today, "company": job.company, "title": job.title,
                                 "location": job.location, "source": job.source, "stage": "prefilter",
                                 "fit_score": "", "reason": reason, "url": job.url})
        job_rows, answer_rows = [], []
        for out in outcomes:
            d = out.decision
            if out.resume_type == "review":
                answer_rows += self._answer_rows(out)
                continue
            if d is None:
                continue  # screen failure: retried next run
            if d.decision == "skip":
                self.stats.bump("skipped")
                skipped_rows.append({"job_id": out.job.job_id, "date": today, "company": out.job.company,
                                     "title": out.job.title, "location": out.job.location, "source": out.job.source,
                                     "stage": out.stage,
                                     "fit_score": out.screen.fit_score if out.screen else "", "reason": d.reason, "url": out.job.url})
                skips[out.job.job_id] = out
                continue
            self.stats.bump("base" if out.resume_type == "base" else "tailored_rows")
            if any(f in out.job.flags for f in DEFERRED_FLAGS):
                self.stats.bump("deferred")
            job_rows.append(self.job_row(out))
            answer_rows += self._answer_rows(out)
        try:
            if skips:  # a job that had a Jobs row (say, deferred) and is skipped now leaves Jobs
                kept = self.sink.drop_jobs(set(skips))
                job_rows += [self._worked_on_skip_row(skips[jid]) for jid in kept]
            self.inserted = self.sink.upsert_jobs(job_rows) if job_rows else {}
            self.sink.add_answers(answer_rows)
            self.sink.add_skipped(skipped_rows)
            if not self.opts.dry_run and not self.stopped:
                for name in self.baseline_counts:
                    self.state.set(f"baseline:{name}", {"at": datetime.now(timezone.utc).isoformat()})
        except Exception as e:
            self.inserted = {}
            self.stats.errors.append(f"sheet write: {type(e).__name__}: {str(e)[:200]}")
            log.error("writing to the sheet failed: %s", e)

    @staticmethod
    def _answer_rows(out: JobOutcome) -> list[dict]:
        qmap = {q.q_index: q for q in out.questions}
        rows = []
        for a in out.answers:
            q = qmap.get(a.q_index)
            if q is not None:
                rows.append({"job_id": out.job.job_id, "company": out.job.company, "title": out.job.title,
                             "q_index": q.q_index, "question": q.label, "field_type": q.field_type,
                             "required": "yes" if q.required else "", "options": " | ".join(q.options)[:500],
                             "drafted_answer": a.answer, "answer_status": a.status, "note": a.note})
        return rows

    def _notify(self, outcomes: list[JobOutcome]) -> None:
        if self.notifier is None:
            return
        urgent: list[Alert] = []
        batch: list[str] = []
        for out in outcomes:
            if self.inserted.get(out.job.job_id) != "inserted":
                continue
            source = self.job_source.get(out.job.job_id)
            if source in self.baseline_counts:  # a source's first run: counted for one summary push
                self.baseline_counts[source] += 1
                continue
            fit = out.screen.fit_score if out.screen else None
            if fit is not None and fit >= self.cfg.screen.notify_fit_threshold:
                urgent.append(job_alert(self.job_row(out), self.sink.row_link(out.job.job_id), urgent=True))
            else:
                batch.append(f"{out.job.company}: {out.job.title}" + (f" (fit {fit})" if fit is not None else " (no fit score yet)")
                             + f" {out.job.url}")
        quiet = in_quiet_hours(self.cfg)
        try:
            for alert in urgent:  # strong fits at once, outside quiet hours
                if quiet:
                    batch.insert(0, alert.body.splitlines()[0])
                    continue
                self.notifier.send(alert)
            for name, n in self.baseline_counts.items():
                if n:
                    self.notifier.send(Alert(title=f"New source: {name}",
                                             body=f"{n} matching jobs added to the Sheet on its first run (no per-job alerts).",
                                             tags=["star"]))
            if self.health_alerts:
                self.notifier.send(Alert(title="jobpipe source health", body="\n".join(self.health_alerts), urgent=True, tags=["warning"]))
            if batch and not quiet:
                pending = self.state.get("notify:pending", []) + batch
                body = "\n".join(pending[: self.cfg.notify.max_batch_items])
                more = len(pending) - self.cfg.notify.max_batch_items
                self.notifier.send(Alert(title=f"{len(pending)} new jobs", body=body + (f"\n...and {more} more" if more > 0 else "")))
                self.state.set("notify:pending", [])
            elif batch:
                self.state.set("notify:pending", self.state.get("notify:pending", []) + batch)
        except Exception as e:
            self.stats.errors.append(f"notify: {type(e).__name__}: {str(e)[:160]}")

    def _write_run(self) -> None:
        u = self.gateway.usage
        self.stats.llm_calls, self.stats.input_tokens, self.stats.output_tokens = u.calls, u.input_tokens, u.output_tokens
        self.stats.est_cost_usd = round(u.cost_usd, 4)
        c = self.stats.counts
        row = {"run_id": self.stats.run_id, "started": self.stats.started_at.strftime("%Y-%m-%d %H:%M UTC"),
               "finished": self.stats.finished_at.strftime("%Y-%m-%d %H:%M UTC") if self.stats.finished_at else "",
               "mode": self.stats.mode + (" (dry run)" if self.opts.dry_run else ""),
               "fetched": c.get("fetched", 0), "new": c.get("new", 0), "filtered": c.get("filtered", 0),
               "screened": c.get("screened", 0), "skipped": c.get("skipped", 0), "base": c.get("base", 0),
               "tailored": c.get("tailored", 0), "deferred": c.get("deferred", 0), "errors_count": len(self.stats.errors),
               "llm_calls": u.calls, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
               "est_cost_usd": self.stats.est_cost_usd, "errors": " | ".join(self.stats.errors)[:4000],
               "notes": " | ".join(self.stats.notes + self.health_alerts)[:2000],
               "skip_threshold": self.cfg.screen.skip_threshold}
        try:
            self.sink.add_run(row)
            if not self.opts.dry_run:
                self.sink.write_state(self.state.durable_items())
        except Exception as e:
            log.error("writing the Runs row failed: %s", e)


def make_pipeline(cfg: Config, opts: RunOptions) -> Pipeline:
    """Wire real dependencies from config and environment."""
    creds = drive = None
    if cfg.google.enabled:
        from jobpipe.sinks.drive import Drive
        from jobpipe.sinks.google_auth import GoogleCreds

        creds = GoogleCreds.from_env(cfg)
        if not opts.dry_run:
            drive = Drive(creds, cfg.google.drive_folder_name, cfg.google.drive_folder_id)
    elif not opts.dry_run and env("GOOGLE_REFRESH_TOKEN"):
        log.info("Google credentials found but google.enabled is off; writing to out/sheet/*.csv")
    return Pipeline(cfg, opts, google_creds=creds, drive=drive)


def default_out(cfg: Config) -> Path:
    return cfg.path(cfg.resume.out_dir)
