from jobpipe.llm.gateway import LLMGateway
from jobpipe.llm.mock import MockBackend, mock_screen
from jobpipe.models import Job
from jobpipe.pipeline.normalize import finalize
from jobpipe.pipeline.run import Pipeline, RunOptions
from jobpipe.sinks.notify import ConsoleNotifier
from jobpipe.sinks.table import ANSWERS, JOBS, RUNS, SKIPPED, MemoryStore, TabbedSink
from jobpipe.state import State


class ListSource:
    def __init__(self, name, jobs, fail=False):
        self.name, self.jobs, self.fail = name, jobs, fail

    def fetch(self):
        if self.fail:
            raise RuntimeError("boom")
        return [j.model_copy(deep=True) for j in self.jobs]


def mk(title, company="Acme", desc="Python services.", **kw):
    return finalize(Job(source="greenhouse", company=company, title=title, location="Seattle, WA",
                        url=f"https://x.example/{company}/{title}", description=desc, ats="greenhouse",
                        ats_job_id=str(abs(hash(company + title)) % 10**8), board_token=company.lower(), **kw))


def pipeline(cfg, profile, sources, sink=None, handlers=None, dry_run=False, notifier=None, http=None, state=None):
    return Pipeline(cfg, RunOptions(dry_run=dry_run, notify=True), profile=profile, sink=sink or TabbedSink(MemoryStore()), http=http,
                    gateway=LLMGateway(MockBackend(handlers or {})), state=state or State(None, read_only=dry_run), sources=sources,
                    notifier=notifier or ConsoleNotifier(), compiler=lambda tex, out: (out.parent.mkdir(parents=True, exist_ok=True), out.write_bytes(b"%PDF"), 1)[2])


def stub(title, company="Acme", path="x"):
    """A list entry with only a title, like Simplify's."""
    return finalize(Job(source="simplify:internships", company=company, title=title, location="Seattle, WA",
                        url=f"https://jobs.example/{path}", description="Simplify listing. Category: Software",
                        description_truncated=True))


def page_http(cfg, pages):
    """Job pages by path; any other path is a JavaScript-only page with no text."""
    import httpx
    from jobpipe.net.safe_http import SafeHttp
    from tests.conftest import mock_client
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=pages.get(req.url.path, '<div id="root"></div><script>app()</script>'))
    return SafeHttp(cfg.http, "test", client=mock_client(handler), sleep=lambda s: None)


POSTING = "<main><p>" + "Responsibilities: build C++ services for ML accelerators. " * 20 + "</p></main>"


def jobs_tab(sink):
    rows = sink.store.read(JOBS)
    return [dict(zip(rows[0], r)) for r in rows[1:]]


def test_failing_source_does_not_stop_the_run(cfg, profile):
    sink = TabbedSink(MemoryStore())
    p = pipeline(cfg, profile, [ListSource("bad", [], fail=True), ListSource("good", [mk("Software Engineer, New Grad")])], sink)
    stats, outcomes, _ = p.run()
    assert any("bad" in e for e in stats.errors)
    assert [r["title"] for r in jobs_tab(sink)] == ["Software Engineer, New Grad"]



def test_every_company_faces_the_same_fit_cutoff(cfg, profile):
    # Since 2026-12-15 no company is special: Anthropic (in config.yaml) gets the same cutoff as any other company.
    sink = TabbedSink(MemoryStore())
    low = lambda prompt, schema: {**mock_screen(prompt, schema), "fit_score": 30, "decision": "skip"}
    p = pipeline(cfg, profile, [ListSource("other", [mk("Software Engineer, New Grad", "Other")]),
                                ListSource("anthropic", [mk("Software Engineer, New Grad", "Anthropic")])],
                 sink, handlers={"screen": low})
    p.run()
    assert jobs_tab(sink) == []
    skipped = sink.store.read(SKIPPED)
    assert sorted(r[skipped[0].index("company")] for r in skipped[1:]) == ["Anthropic", "Other"]
    assert "dream" not in sink.store.read(JOBS)[0] and "dream" not in skipped[0]
    runs = sink.store.read(RUNS)
    assert dict(zip(runs[0], runs[-1]))["skip_threshold"] == 40 and "dream_min_fit" not in runs[0]


def test_a_failed_screen_writes_nothing_and_is_retried_next_run(cfg, profile):
    sink, state = TabbedSink(MemoryStore()), State(None)
    def broken(prompt, schema):
        raise RuntimeError("screen down")
    src = [ListSource("anthropic", [mk("Software Engineer, New Grad", "Anthropic")])]
    p = pipeline(cfg, profile, src, sink, handlers={"screen": broken})
    p.state = state
    stats, _, _ = p.run()
    assert jobs_tab(sink) == [] and any("screen down" in e for e in stats.errors)
    p = pipeline(cfg, profile, src, sink)
    p.state = state
    p.run()
    rows = jobs_tab(sink)
    assert len(rows) == 1 and rows[0]["fit_score"] != ""

def test_dry_run_writes_nothing(cfg, profile):
    inner = TabbedSink(MemoryStore())
    inner.setup()
    before = {k: [list(r) for r in v] for k, v in inner.store.tabs.items()}
    from jobpipe.pipeline.run import ReadOnlyStore
    sink = TabbedSink(ReadOnlyStore(inner.store))
    p = pipeline(cfg, profile, [ListSource("good", [mk("Software Engineer, New Grad")])], sink, dry_run=True)
    p.run()
    assert inner.store.tabs == before
    assert not (cfg.path(cfg.resume.out_dir)).exists()


def test_second_run_adds_no_duplicates_and_notifies_once(cfg, profile):
    sink = TabbedSink(MemoryStore())
    note = ConsoleNotifier()
    src = [ListSource("anthropic", [mk("Software Engineer, New Grad", "Anthropic")])]
    state = State(None)
    for _ in range(2):
        p = pipeline(cfg, profile, src, sink, notifier=note)
        p.state = state
        p.run()
    assert len(jobs_tab(sink)) == 1
    titles = [a.title for a in note.sent]
    assert sum(t.startswith("New source") for t in titles) == 1  # a source's first run: one summary push, no per-job flood



def test_jobs_past_the_screen_cap_wait_for_the_next_run(cfg, profile):
    sink, state = TabbedSink(MemoryStore()), State(None)
    cfg2 = cfg.model_copy(update={"screen": cfg.screen.model_copy(update={"max_screen_per_run": 1})})
    jobs = [mk(f"Software Engineer {i}", "Anthropic") for i in range(3)]
    for n in (1, 2, 3):
        p = pipeline(cfg2, profile, [ListSource("anthropic", jobs)], sink)
        p.state = state
        stats, _, _ = p.run()
        assert len(jobs_tab(sink)) == n  # the rest aren't written, so the next run picks them up
    assert not any("screen_deferred" in r["flags"] for r in jobs_tab(sink))


def test_the_highest_fits_are_tailored_first(cfg, profile):
    sink, state = TabbedSink(MemoryStore()), State(None)
    cfg2 = cfg.model_copy(update={"screen": cfg.screen.model_copy(update={"max_tailor_per_run": 1})})
    fits = {"Software Engineer, Search": 70, "Software Engineer, Payments": 92, "Software Engineer, Billing": 55}
    screen = lambda prompt, schema: {**mock_screen(prompt, schema),
                                     "fit_score": next(f for t, f in fits.items() if t in prompt)}
    from tests.test_truth_check import plan
    short = [{"record_id": "acme-intern", "bullets": [{"source_id": profile.records["acme-intern"].bullets[0].id,
              "text": "Structured data for 3,000+ brands into a knowledge graph via a Python pipeline using GPT-4o"}]}]
    handlers = {"screen": screen, "tailor": lambda prompt, schema: plan(profile, experience=short).model_dump()}
    jobs = [mk(title, "Anthropic") for title in fits]
    p = pipeline(cfg2, profile, [ListSource("anthropic", jobs)], sink, handlers=handlers)
    p.state = state
    p.run()
    rows = {r["title"]: r for r in jobs_tab(sink)}
    assert rows["Software Engineer, Payments"]["resume_type"] == "tailored"  # 92: the one tailoring slot
    for title in ("Software Engineer, Search", "Software Engineer, Billing"):
        assert rows[title]["resume_type"] == "base" and "tailor_deferred" in rows[title]["flags"]
    p = pipeline(cfg2, profile, [ListSource("anthropic", jobs)], sink, handlers=handlers)
    p.state = state
    p.run()  # the deferred rows come back; the higher of them (70) is tailored now
    rows = {r["title"]: r for r in jobs_tab(sink)}
    assert rows["Software Engineer, Search"]["resume_type"] == "tailored" and "tailor_deferred" not in rows["Software Engineer, Search"]["flags"]
    assert "tailor_deferred" in rows["Software Engineer, Billing"]["flags"]

def test_reviewing_rows_get_technical_drafts_only(cfg, profile, monkeypatch):
    import jobpipe.sources.greenhouse as gh
    form = {"questions": [
        {"label": "First Name", "fields": [{"name": "first_name", "type": "input_text"}]},
        {"label": "Do you require visa sponsorship?", "fields": [{"type": "multi_value_single_select", "values": [{"label": "Yes"}]}]},
        {"label": "What exceptional work have you done?", "fields": [{"name": "q1", "type": "textarea"}]}]}
    monkeypatch.setattr(gh, "fetch_job_with_questions", lambda http, token, jid: form)
    sink = TabbedSink(MemoryStore())
    sink.setup()
    sink.upsert_jobs([{"job_id": "greenhouse:acme:1", "company": "Acme", "title": "Software Engineer", "url": "https://x.example/1"}])
    header = sink.store.read(JOBS)[0]
    sink.store.tabs[JOBS][1][header.index("status")] = "Reviewing"
    drafts = lambda p, s: {"answers": [{"q_index": 2, "answer": "I built a RAG system over 50,000 papers.", "status": "DRAFTED"}]}
    state = State(None)
    for _ in range(2):
        p = pipeline(cfg, profile, [], sink, handlers={"answers": drafts})
        p.state = state
        p._job_from_row = lambda row: mk("Software Engineer", "Acme")
        p.run()
    rows = sink.store.read(ANSWERS)
    assert len(rows) == 2 and "50,000" in str(rows[1])  # header + the one technical answer, drafted once
    assert "First Name" not in str(rows) and "sponsorship" not in str(rows)


def test_expired_seat_login_stops_the_run_without_error_rows(cfg, profile):
    from jobpipe.llm.gateway import LLMAuthError
    sink = TabbedSink(MemoryStore())
    def expired(prompt, schema):
        raise LLMAuthError("screen: the Claude CLI login expired")
    jobs = [mk(f"Software Engineer {i}", "Anthropic") for i in range(4)]
    p = pipeline(cfg, profile, [ListSource("d", jobs)], sink, handlers={"screen": expired})
    stats, _, _ = p.run()
    assert jobs_tab(sink) == []  # nothing half-done; all four are retried next run
    assert any(e.startswith("run: stopped") for e in stats.errors)
    assert p.state.get("baseline:d") is None




def test_rows_past_the_age_limit_are_not_retried(cfg, profile):
    from datetime import datetime, timedelta, timezone
    sink, state = TabbedSink(MemoryStore()), State(None)
    calls = []
    def screen(prompt, schema):
        calls.append(1)
        return mock_screen(prompt, schema)
    job = mk("Software Engineer, New Grad", "Anthropic", posted_at=datetime.now(timezone.utc) - timedelta(days=3))
    sink.setup()  # an earlier run left it waiting on the tailor cap; the posting is now past the 2-day limit
    sink.upsert_jobs([{"job_id": job.job_id, "company": job.company, "title": job.title, "decision": "base",
                       "flags": "tailor_deferred"}])
    p = pipeline(cfg, profile, [ListSource("anthropic", [job])], sink, handlers={"screen": screen})
    p.state = state
    stats, _, _ = p.run()
    assert calls == [] and stats.counts.get("too_old", 0) == 0  # not redone, and not counted as a new old posting

def test_local_base_resume_is_uploaded_once_drive_is_on(cfg, profile):
    class FakeDrive:
        def __init__(self):
            self.uploads = 0

        def upload_pdf(self, path, subfolder):
            self.uploads += 1
            return "id", f"https://drive.example/{path.name}"
    sink, state = TabbedSink(MemoryStore()), State(None)
    cfg = cfg.model_copy(update={"screen": cfg.screen.model_copy(update={"max_tailor_per_run": 0})})  # base resumes only
    jobs = [mk(f"Software Engineer {i}", "Anthropic") for i in range(3)]
    p = pipeline(cfg, profile, [ListSource("d", jobs[:1])], sink)
    p.state = state
    p.run()  # Drive off: local path
    drive = FakeDrive()
    p = pipeline(cfg, profile, [ListSource("d", jobs)], sink)
    p.state, p.drive = state, drive
    p.run()
    links = [r["resume_link"] for r in jobs_tab(sink)[1:]]
    assert drive.uploads == 1 and all(l.startswith("https://drive.example/") for l in links)


def test_filter_skips_are_rechecked_but_screen_skips_are_not(cfg, profile):
    sink, state = TabbedSink(MemoryStore()), State(None)
    calls = []
    def low(prompt, schema):
        calls.append(1)
        return {**mock_screen(prompt, schema), "fit_score": 5, "decision": "skip"}
    jobs = [mk("Office Coordinator"), mk("Software Engineer, New Grad")]
    for _ in range(2):
        p = pipeline(cfg, profile, [ListSource("s", jobs)], sink, handlers={"screen": low})
        p.state = state
        stats, _, _ = p.run()
    assert len(calls) == 1  # the screen skip was not screened again
    stages = [r[sink.store.read(SKIPPED)[0].index("stage")] for r in sink.store.read(SKIPPED)[1:]]
    assert sorted(stages) == ["prefilter", "screen"]  # rechecking added no duplicate rows
    assert stats.counts.get("new", 0) == 0 and stats.counts.get("filtered", 0) == 0


def test_old_postings_are_ignored_entirely(cfg, profile):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    sink = TabbedSink(MemoryStore())
    jobs = [mk("Software Engineer, New Grad", "Other", posted_at=now - timedelta(days=3)),
            mk("Software Engineer, New Grad", "Anthropic", posted_at=now - timedelta(days=1)),
            mk("Research Engineer", "Anthropic", posted_at=now - timedelta(days=5))]  # one 2-day limit for every company
    stats, _, _ = pipeline(cfg, profile, [ListSource("s", jobs)], sink).run()
    assert [(r["company"], r["title"]) for r in jobs_tab(sink)] == [("Anthropic", "Software Engineer, New Grad")]
    assert len(sink.store.read(SKIPPED)) <= 1  # nothing old lands in Skipped either
    assert stats.counts["too_old"] == 2


def test_prune_deletes_old_and_closed_rows_but_keeps_your_work(cfg):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from jobpipe.pipeline.prune import prune
    now = datetime.now(timezone.utc)
    sink = TabbedSink(MemoryStore())
    sink.setup()
    sink.upsert_jobs([{"job_id": i, "company": "Acme", "title": i, "url": "https://x.example/" + i, "source": "greenhouse",
                       "date_found": now.strftime("%Y-%m-%d")} for i in ("fresh", "old", "closed", "old-applied")]
                     + [{"job_id": "alert-new", "company": "Acme", "source": "gmail:linkedin", "date_found": now.strftime("%Y-%m-%d")},
                        {"job_id": "alert-old", "company": "Acme", "source": "gmail:linkedin",
                         "date_found": (now - timedelta(days=4)).strftime("%Y-%m-%d")},
                        {"job_id": "board-down", "company": "Initech", "source": "greenhouse", "date_found": now.strftime("%Y-%m-%d")},
                        {"job_id": "old-ticked", "company": "Acme", "source": "greenhouse", "date_found": now.strftime("%Y-%m-%d")}])
    header = sink.store.read(JOBS)[0]
    sink.store.tabs[JOBS][4][header.index("status")] = "Applied"
    sink.store.tabs[JOBS][8][header.index("applied")] = True  # ticked box: kept like status Applied
    sink.add_answers([{"job_id": "old", "q_index": 0, "question": "q"}, {"job_id": "fresh", "q_index": 0, "question": "q"}])
    posted = {"fresh": SimpleNamespace(posted_at=now),
              "old": SimpleNamespace(posted_at=now - timedelta(days=5)),
              "old-applied": SimpleNamespace(posted_at=now - timedelta(days=5)),
              "old-ticked": SimpleNamespace(posted_at=now - timedelta(days=5))}
    deleted = []
    sink.store.sheet_ids = lambda refresh=False: {JOBS: 1, ANSWERS: 2, SKIPPED: 3}
    sink.store.batch = lambda reqs: deleted.extend(reqs)
    checked = {"greenhouse|Acme"}  # Initech's board failed to load; alert emails can't be listed again
    report = prune(cfg, sink.store, posted, checked, apply=False)
    assert report[JOBS] == {"kept": 5, "too old": 2, "no longer open": 1} and report[ANSWERS]["job row deleted"] == 1
    assert deleted == []  # dry run
    prune(cfg, sink.store, posted, checked, apply=True)
    assert {r["deleteDimension"]["range"]["startIndex"] for r in deleted if r["deleteDimension"]["range"]["sheetId"] == 1} == {2, 6}  # rows 2-3 go in one range



def test_postings_are_read_before_any_claude_call(cfg, profile):
    prompts = []
    def screen(prompt, schema):
        prompts.append(prompt)
        return mock_screen(prompt, schema)
    visa = POSTING.replace("</p>", " We are not able to accept candidates on CPT/OPT.</p>")
    jobs = [stub("Software Engineer, New Grad", path="readable"), stub("Software Engineer Intern", path="js-only"),
            stub("New Grad Software Engineer", path="visa"),
            stub("Software Development Engineer Intern", "Amazon", path="js-amazon")]
    sink = TabbedSink(MemoryStore())
    stats, _, _ = pipeline(cfg, profile, [ListSource("simplify:internships", jobs)], sink, handlers={"screen": screen},
                           http=page_http(cfg, {"/readable": POSTING, "/visa": visa})).run()
    assert len(prompts) == 1 and "ML accelerators" in prompts[0]  # only the readable posting reached Claude
    rows = {r["title"]: r for r in jobs_tab(sink)}
    assert rows["Software Engineer, New Grad"]["fit_score"] != ""
    for title in ("Software Engineer Intern", "Software Development Engineer Intern"):  # any company: a base row, no fit
        assert rows[title]["fit_score"] == "" and rows[title]["resume_type"] == "base" and "no_posting_text" in rows[title]["flags"]
    skipped = sink.store.read(SKIPPED)
    h = skipped[0]
    why = {r[h.index("title")]: (r[h.index("stage")], r[h.index("reason")]) for r in skipped[1:]}
    assert why == {"New Grad Software Engineer": ("prefilter", "dealbreaker: no_cpt_opt")}
    assert stats.counts["unreadable"] == 2

def test_an_unreadable_row_is_redone_once_the_posting_reads(cfg, profile):
    sink, pages = TabbedSink(MemoryStore()), {}
    job = stub("Software Development Engineer Intern", "Amazon", path="later")
    src = [ListSource("simplify:internships", [job])]
    pipeline(cfg, profile, src, sink, http=page_http(cfg, pages)).run()
    assert jobs_tab(sink)[0]["fit_score"] == ""
    pages["/later"] = POSTING  # the next run (after the retry wait) can read it
    pipeline(cfg, profile, src, sink, http=page_http(cfg, pages)).run()
    rows = jobs_tab(sink)
    assert len(rows) == 1 and rows[0]["fit_score"] != "" and "no_posting_text" not in rows[0]["flags"]


def test_unreadable_rows_wait_for_their_retry(cfg, profile):
    sink, state, fetched = TabbedSink(MemoryStore()), State(None), []
    jobs = [stub("Software Development Engineer Intern", "Amazon", path="amazon-js"),
            stub("Software Engineer Intern", path="js")]
    http = page_http(cfg, {})
    http.client.event_hooks["request"].append(lambda req: fetched.append(req.url.path))
    src = [ListSource("simplify:internships", jobs)]
    pipeline(cfg, profile, src, sink, http=http, state=state).run()
    assert {"/amazon-js", "/js"} <= set(fetched)
    fetched.clear()
    stats, outcomes, _ = pipeline(cfg, profile, src, sink, http=http, state=state).run()
    assert outcomes == [] and fetched == []  # within 12 h: no fetch, no rewrite



def test_senior_jobs_are_skipped_at_every_company(cfg, profile):
    calls = []
    def screen(prompt, schema):
        calls.append(1)
        return mock_screen(prompt, schema)
    sink = TabbedSink(MemoryStore())
    pipeline(cfg, profile, [ListSource("anthropic", [mk("Senior Software Engineer", "Anthropic")])], sink,
             handlers={"screen": screen}).run()
    assert calls == [] and jobs_tab(sink) == []  # a free filter, before any Claude call
    skipped = sink.store.read(SKIPPED)
    assert skipped[1][skipped[0].index("reason")].startswith("seniority")

def test_a_row_skipped_on_retry_leaves_jobs_unless_worked_on(cfg, profile):
    sink = TabbedSink(MemoryStore())
    jobs = [mk("Fiber Engineer", "SpaceX"), mk("Splunk Engineer", "SpaceX")]
    sink.setup()  # last run: both waited on the tailor cap, and Teja wrote a note on the second
    sink.upsert_jobs([{"job_id": j.job_id, "company": j.company, "title": j.title, "decision": "base",
                       "flags": "role_type:ambiguous, tailor_deferred"} for j in jobs])
    header = sink.store.read(JOBS)[0]
    sink.store.tabs[JOBS][2][header.index("notes")] = "ask about Splunk"
    sink.add_answers([{"job_id": jobs[0].job_id, "q_index": 0, "question": "q"}])
    not_ours = lambda prompt, schema: {**mock_screen(prompt, schema), "role_type": ["other"]}
    pipeline(cfg, profile, [ListSource("spacex", jobs)], sink, handlers={"screen": not_ours}).run()
    rows = jobs_tab(sink)
    assert [(r["title"], r["decision"], r["notes"]) for r in rows] == [("Splunk Engineer", "skip", "ask about Splunk")]
    assert "tailor_deferred" not in rows[0]["flags"]  # so it isn't retried again
    assert sink.store.read(ANSWERS)[1:] == []  # answers go with their row
    assert {r[0] for r in sink.store.read(SKIPPED)[1:]} == {j.job_id for j in jobs}
    stats, outcomes, _ = pipeline(cfg, profile, [ListSource("spacex", jobs)], sink, handlers={"screen": not_ours}).run()
    assert outcomes == []





def test_strong_fits_alert_at_once_and_the_rest_are_batched(cfg, profile):
    cfg = cfg.model_copy(update={"notify": cfg.notify.model_copy(update={"quiet_hours": None})})
    fits = {"Software Engineer, Inference": 90, "Software Engineer, Billing": 50}
    screen = lambda prompt, schema: {**mock_screen(prompt, schema),
                                     "fit_score": next(f for t, f in fits.items() if t in prompt)}
    state, note = State(None), ConsoleNotifier()
    state.set("baseline:anthropic", {"at": "earlier"})  # not the source's first run
    p = pipeline(cfg, profile, [ListSource("anthropic", [mk(t, "Anthropic") for t in fits])], handlers={"screen": screen},
                 notifier=note, state=state)
    p.run()
    titles = [a.title for a in note.sent]
    assert titles == ["Strong fit: Anthropic - Software Engineer, Inference", "1 new jobs"]

def test_every_job_gets_the_same_base_resume_wherever_it_is(cfg, tmp_path):
    """One version per variant, showing the candidate's city, for Seattle and Menlo Park jobs alike."""
    from tests.test_render import profile_with
    sink = TabbedSink(MemoryStore())
    near = stub("Software Engineer Intern", "Meta", path="a").model_copy(update={"location": "Bellevue, WA"})
    far = stub("Software Engineer Intern, Infra", "Meta", path="b").model_copy(update={"location": "Menlo Park, CA"})
    pipeline(cfg, profile_with(tmp_path), [ListSource("simplify:internships", [near, far])], sink, http=page_http(cfg, {})).run()
    links = {r["location"]: r["resume_link"] for r in jobs_tab(sink)}  # unreadable postings: base rows
    assert links["Bellevue, WA"] == links["Menlo Park, CA"] and links["Bellevue, WA"].endswith("_Resume_SWE.pdf")
