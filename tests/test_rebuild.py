from jobpipe.pipeline.rebuild import rebuild
from jobpipe.sinks.table import JOBS, MemoryStore, TabbedSink
from tests.test_pipeline import POSTING, jobs_tab, page_http, pipeline
from tests.test_truth_check import plan


def test_rebuild_redoes_open_rows_and_keeps_sent_resumes(cfg, profile):
    sink = TabbedSink(MemoryStore())
    sink.setup()
    row = {"company": "Acme", "title": "Software Engineer", "location": "Austin, TX", "decision": "tailor",
           "matched": "OldProject", "source": "simplify:new_grad"}
    sink.upsert_jobs([{**row, "job_id": "h:open", "url": "https://jobs.example/open", "resume_type": "tailored",
                       "resume_link": "old-open"},
                      {**row, "job_id": "h:sent", "url": "https://jobs.example/sent", "resume_type": "tailored",
                       "resume_link": "old-sent"},
                      {**row, "job_id": "h:base", "url": "https://jobs.example/base", "resume_type": "base",
                       "resume_link": "old-base", "role_type": "swe_backend"}])
    header = sink.store.read(JOBS)[0]
    sink.store.update(JOBS, [(3, header.index("status") + 1, ["Applied"])])  # Teja sent the second one
    short = [{"record_id": "acme-intern", "bullets": [{"source_id": profile.records["acme-intern"].bullets[0].id,
              "text": "Structured data for 3,000+ brands into a knowledge graph via a Python pipeline using GPT-4o"}]}]
    tailor = {"tailor": lambda prompt, schema: plan(profile, experience=short).model_dump()}
    p = pipeline(cfg, profile, [], sink, handlers=tailor, http=page_http(cfg, {"/open": POSTING}))

    listed = rebuild(p)  # no --apply: lists, writes nothing
    assert [(r.job_id, r.result) for r in listed] == [("h:open", "would rebuild"), ("h:base", "would relink")]
    assert {r["job_id"]: r["resume_link"] for r in jobs_tab(sink)} == {"h:open": "old-open", "h:sent": "old-sent",
                                                                        "h:base": "old-base"}
    done = {r.job_id: r.result for r in rebuild(p, apply=True)}
    rows = {r["job_id"]: r for r in jobs_tab(sink)}
    assert done["h:open"] == "rebuilt" and rows["h:open"]["resume_type"] == "tailored"
    assert rows["h:open"]["resume_link"].endswith(".pdf") and "OldProject" not in rows["h:open"]["matched"]
    assert rows["h:base"]["resume_link"].endswith("_Resume_SWE.pdf") and done["h:base"] == "relinked to base swe"
    assert rows["h:sent"]["resume_link"] == "old-sent"  # the resume Teja sent stays
