from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from jobpipe.config import Company
from jobpipe.net.safe_http import SafeHttp
from jobpipe.pipeline.dedupe import dedupe
from jobpipe.pipeline.normalize import html_to_text, primary_country
from jobpipe.sources import ashby, greenhouse, lever
from jobpipe.sources.detect import detect, job_from_text, parse_ats_url
from jobpipe.sources.eightfold import EightfoldSource
from jobpipe.sources.jsearch import JSearchSource, parse_item
from jobpipe.sources.workday import WorkdaySource
from jobpipe.state import State
from tests.conftest import load_json, mock_client


def http_for(cfg, handler):
    return SafeHttp(cfg.http, "test", client=mock_client(handler), sleep=lambda s: None)


def test_greenhouse_parses_recorded_jobs(cfg):
    data = load_json("greenhouse_jobs.json")
    jobs = [greenhouse.parse_job(j, "anthropic", "Anthropic") for j in data["jobs"]]
    assert all(j.ats == "greenhouse" and j.job_id.startswith("greenhouse:anthropic:") for j in jobs)
    london = [j for j in jobs if "London" in j.location]
    assert london and london[0].country == "GB"
    us = [j for j in jobs if "San Francisco" in j.location]
    assert us and us[0].country == "US" and us[0].description and "<" not in us[0].description[:200]


def test_lever_and_ashby_parse(cfg):
    jobs = [lever.parse_posting(p, "palantir", "Palantir") for p in load_json("lever_postings.json")]
    assert {j.country for j in jobs} >= {"US", "SG"}
    assert all(j.apply_url and j.apply_url.endswith("/apply") for j in jobs)
    a = [ashby.parse_job(j, "openai", "OpenAI") for j in load_json("ashby_jobs.json")["jobs"]]
    assert a and all(j.country == "US" for j in a)


def test_ats_copy_wins_over_aggregator(cfg):
    gh = greenhouse.parse_job(load_json("greenhouse_jobs.json")["jobs"][0], "anthropic", "Anthropic")
    copy = parse_item({"employer_name": "Anthropic", "job_title": gh.title, "job_city": gh.location.split(",")[0],
                       "job_apply_link": "https://www.linkedin.com/jobs/view/1", "job_description": "short"}, cfg)
    merged = dedupe([copy, gh])
    assert len(merged) == 1 and merged[0].source == "greenhouse" and "jsearch" in merged[0].alt_sources


def test_dedupe_fills_a_missing_date_from_another_copy(cfg):
    from datetime import datetime, timezone
    gh = greenhouse.parse_job(load_json("greenhouse_jobs.json")["jobs"][0], "anthropic", "Anthropic")
    gh.posted_at = None
    when = datetime(2026, 10, 1, tzinfo=timezone.utc)
    copy = parse_item({"employer_name": "Anthropic", "job_title": gh.title, "job_city": gh.location.split(",")[0],
                       "job_apply_link": "https://www.linkedin.com/jobs/view/1", "job_description": "short",
                       "job_posted_at_datetime_utc": when.isoformat()}, cfg)
    merged = dedupe([copy, gh])
    assert merged[0].source == "greenhouse" and merged[0].posted_at == when


def test_jsearch_rotation_cache_and_budget(cfg, monkeypatch):
    monkeypatch.setenv("JSEARCH_API_KEY", "test-key-123456")
    calls = []
    def handler(req):
        calls.append(req.url.params["query"])
        assert req.headers["x-rapidapi-key"] == "test-key-123456"
        return httpx.Response(200, json={"data": [{"employer_name": "Acme", "job_title": "Software Engineer, New Grad",
                                                   "job_city": "Austin", "job_state": "TX", "job_country": "US",
                                                   "job_apply_link": "https://acme.example/jobs/1",
                                                   "job_description": "x" * 800}]})
    state = State(None)
    src = JSearchSource(cfg, http_for(cfg, handler), state)
    jobs = src.fetch()
    assert len(calls) == cfg.jsearch.max_calls_per_run and jobs[0].company == "Acme"
    src.fetch()
    assert calls[2] != calls[0]  # rotated to the next queries
    state.set(f"jsearch:usage:{__import__('datetime').datetime.now(__import__('datetime').timezone.utc):%Y-%m}", cfg.jsearch.monthly_call_budget)
    before = len(calls)
    src.fetch()
    assert len(calls) == before  # budget reached (cached queries may still be served)


def test_detect_ats_urls():
    assert parse_ats_url("https://job-boards.greenhouse.io/anthropic/jobs/123").token == "anthropic"
    ref = parse_ats_url("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd")
    assert ref.ats == "lever" and ref.job_id
    assert parse_ats_url("https://jobs.ashbyhq.com/openai").ats == "ashby"
    assert parse_ats_url("https://acme.wd5.myworkdayjobs.com/en-US/External").site == "https://acme.wd5.myworkdayjobs.com/External"
    assert detect("https://www.example.com/careers").ats == "alerts_only"


def test_detect_from_page(cfg):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text='<iframe src="https://boards.greenhouse.io/embed/job_board?for=acmeco"></iframe>')
    assert detect("https://acme.example/careers", http_for(cfg, handler)).token == "acmeco"


def test_workday_adapter_only_posts_to_search(cfg):
    seen = []
    def handler(req):
        seen.append((req.method, req.url.path))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /admin")
        if req.method == "POST":
            return httpx.Response(200, json={"total": 1, "jobPostings": [{"title": "Software Engineer", "locationsText": "Austin, TX",
                                                                          "externalPath": "/job/Austin/SWE_R1",
                                                                          "postedOn": "Posted 3 Days Ago"}]})
        return httpx.Response(200, json={"jobPostingInfo": {"title": "Software Engineer", "location": "Austin, TX",
                                                            "jobDescription": "<p>Build things</p>", "jobReqId": "R1"}})
    company = Company(name="Acme", ats="workday", site="https://acme.wd1.myworkdayjobs.com/External")
    src = WorkdaySource(cfg, company, None)
    src.http.client = mock_client(handler)
    src.http.sleep = lambda s: None
    jobs = src.fetch()
    assert jobs[0].title == "Software Engineer" and jobs[0].country == "US" and jobs[0].description_truncated
    assert 2.9 < (datetime.now(timezone.utc) - jobs[0].posted_at).total_seconds() / 86400 < 3.1
    assert not any(m == "GET" and "/job/" in p for m, p in seen)  # details are fetched lazily
    src.hydrate(jobs[0])
    assert jobs[0].description == "Build things"
    assert [m for m, _ in seen if m == "POST"] == ["POST"]
    assert ("POST", "/wday/cxs/acme/External/jobs") in seen


def test_workday_browses_newest_first_with_facets_until_the_age_limit(cfg):
    """No search terms: an empty search (Workday sorts it by date), the site's own US filter, stop past the age limit."""
    bodies = []
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationHierarchy1", "values": [
            {"descriptor": "United States of America", "id": "us-id", "count": 900},
            {"descriptor": "Israel", "id": "il-id", "count": 100}]}]}]
    ages = ["Posted Today"] * 20 + ["Posted Yesterday"] * 20 + ["Posted 3 Days Ago"] * 20 + ["Posted Today"] * 20

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /External/")
        body = json.loads(req.content)
        bodies.append(body)
        page = ages[body["offset"]: body["offset"] + 20]
        return httpx.Response(200, json={"total": 500, "facets": facets, "jobPostings": [
            {"title": f"Software Engineer {body['offset'] + i}", "locationsText": "US, CA, Santa Clara",
             "externalPath": f"/job/US-CA-Santa-Clara/SWE_JR{body['offset'] + i}", "postedOn": a} for i, a in enumerate(page)]})

    company = Company(name="Acme", ats="workday", site="https://acme.wd1.myworkdayjobs.com/External",
                      facets={"locationHierarchy1": ["united states of america", "Atlantis"]})
    src = WorkdaySource(cfg, company, None)
    src.http.client = mock_client(handler)
    src.http.sleep = lambda s: None
    jobs = src.fetch()
    assert all(b["searchText"] == "" for b in bodies)
    assert bodies[0]["appliedFacets"] == {} and bodies[1]["appliedFacets"] == {"locationHierarchy1": ["us-id"]}
    assert [b["offset"] for b in bodies] == [0, 0, 20, 40]  # the page reaching 3 days old (limit 2) is the last
    assert len(jobs) == 60 and src.http.cfg.per_host_delay_seconds >= 4


def test_workday_posted_on():
    from jobpipe.sources.workday import posted_on
    now = datetime(2026, 10, 31, tzinfo=timezone.utc)
    assert posted_on("Posted Today", now) == now
    assert posted_on("Posted Yesterday", now) == now - timedelta(days=1)
    assert posted_on("Posted 30+ Days Ago", now) == now - timedelta(days=30)
    assert posted_on("", now) is None


def test_eightfold_pcsx_adapter(cfg):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\nAllow: /api/pcsx\nAllow: /careers")
        if req.url.path == "/api/pcsx/search":
            assert req.url.params["domain"] == "acme.com"
            return httpx.Response(200, json={"status": 200, "data": {"positions": [
                {"id": 7, "name": "Software Engineer", "standardizedLocations": ["Redmond, WA, US"], "postedTs": 1792189913,
                 "positionUrl": "/careers/job/7", "workLocationOption": "onsite"}]}})
        return httpx.Response(200, json={"status": 200, "data": {"jobDescription": "<p>Ship services.</p>",
                                                                  "efcustomTextEmploymentType": ["Full-Time"]}})
    company = Company(name="Acme", ats="eightfold", site="https://careers.acme.example", domain="acme.com")
    src = EightfoldSource(cfg, company, None)
    src.http.client = mock_client(handler)
    src.http.sleep = lambda s: None
    jobs = src.fetch()
    assert jobs[0].country == "US" and jobs[0].description_truncated
    src.hydrate(jobs[0])
    assert jobs[0].description == "Ship services." and jobs[0].employment_type == "Full-Time"


def test_html_and_country_helpers():
    assert html_to_text("&lt;p&gt;Hello&amp;nbsp;world&lt;/p&gt;") == "Hello world"
    assert primary_country("Remote-Friendly, United States") == "US"
    assert primary_country("San Francisco, CA | London, UK") == "US"
    assert primary_country("Paris, France") == "FR"


def test_simplify_lists(cfg):
    import time
    from jobpipe.config import SimplifyList
    from jobpipe.sources.simplify import SimplifySource, clean_url
    now = int(time.time())
    listing = [
        {"active": True, "is_visible": True, "company_name": "Anthropic", "title": "Software Engineer Intern",
         "locations": ["San Francisco, CA"], "url": "https://job-boards.greenhouse.io/anthropic/jobs/123?utm_source=Simplify&ref=Simplify",
         "date_posted": now - 1 * 86400, "sponsorship": "Other", "terms": ["Summer 2027"], "category": "Software", "id": "a"},
        {"active": True, "is_visible": True, "company_name": "Anthropic", "title": "Research Engineer Intern",
         "locations": ["San Francisco, CA"], "url": "https://job-boards.greenhouse.io/anthropic/jobs/124",
         "date_posted": now - 3 * 86400, "terms": ["Summer 2027"], "id": "a2"},
        {"active": True, "is_visible": True, "company_name": "Fall Co", "title": "SWE Intern", "locations": ["Austin, TX"],
         "url": "https://fallco.example/jobs/1", "date_posted": now - 3600, "terms": ["Fall 2026"], "id": "f"},
        {"active": True, "is_visible": True, "company_name": "Pocket", "title": "Software Engineer, New Grad",
         "locations": ["SF"], "url": "https://jobs.ashbyhq.com/pocket/dcb3b89f-d6b9-4c2d-aa70-4b8d01bf0848/application?embed=true",
         "date_posted": now - 86400, "sponsorship": "Does Not Offer Sponsorship", "terms": None, "category": "Software", "id": "b"},
        {"active": True, "is_visible": True, "company_name": "Old Co", "title": "SWE Intern", "locations": ["Austin, TX"],
         "url": "https://oldco.example/jobs/1", "date_posted": now - 400 * 86400, "id": "c"},
        {"active": False, "is_visible": True, "company_name": "Closed Co", "title": "SWE Intern", "locations": ["Austin, TX"],
         "url": "https://closed.example/jobs/1", "date_posted": now, "id": "d"},
    ]
    http = SafeHttp(cfg.http, "t", client=mock_client(lambda req: httpx.Response(200, json=listing)))
    cfg = cfg.model_copy(update={"simplify": cfg.simplify.model_copy(update={"terms": ["Winter 2027", "Spring 2027", "Summer 2027"]})})
    src = SimplifySource(cfg, SimplifyList(name="internships", repo="SimplifyJobs/Summer2027-Internships"), http, State(None))
    jobs = {j.company: j for j in src.fetch()}
    assert sorted(j.title for j in src.fetch()) == ["Software Engineer Intern", "Software Engineer, New Grad"]
    # dropped: closed, a 400-day-old post, a 3-day-old post (limit 2, for every company), a Fall 2026 internship
    a, p = jobs["Anthropic"], jobs["Pocket"]
    assert a.job_id == "greenhouse:anthropic:123"  # merges with the board's own copy
    assert p.url == "https://jobs.ashbyhq.com/pocket/dcb3b89f-d6b9-4c2d-aa70-4b8d01bf0848"  # no application form link
    assert "Does Not Offer Sponsorship" in p.description and p.description_truncated
    assert clean_url("https://x.example/job?id=7&utm_source=Simplify") == "https://x.example/job?id=7"
    assert src.fetch()  # second call is served from the cache


def test_read_posting_from_structured_data_or_page_text(cfg):
    from jobpipe.sources.posting import PostingUnreadable, read_posting
    body = "Responsibilities: build reliable services. " * 20
    ld = json.dumps({"@context": "https://schema.org", "@type": "JobPosting", "title": "SWE", "description": f"<p>{body}</p>"})
    pages = {"/ld": f'<html><script type="application/ld+json">{ld}</script><body>Loading</body></html>',
             "/plain": f"<html><nav>Home Jobs</nav><main><h1>SWE Intern</h1><p>{body}</p></main><footer>Legal</footer></html>",
             "/js": '<html><body><div id="root"></div><script>app()</script></body></html>'}
    app = {"loaderData": {"jobDetails": {"jobsData": {"postingTitle": "SWE", "jobSummary": body, "description": "Ship it.",
                                                      "minimumQualifications": "C++"}}}}
    pages["/apple"] = f"<html><script>window.__staticRouterHydrationData = JSON.parse({json.dumps(json.dumps(app))});</script></html>"
    oracle = {"items": [{"Title": "SWE", "ExternalDescriptionStr": f"<p>{body}</p>", "ExternalQualificationsStr": "<li>C++</li>"}]}
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        if req.url.path == "/blocked":
            return httpx.Response(403)
        if req.url.path.startswith("/hcmRestApi/"):
            assert 'Id="123"' in req.url.params["finder"] and "siteNumber=CX_1" in req.url.params["finder"]
            return httpx.Response(200, json=oracle)
        return httpx.Response(200, text=pages.get(req.url.path, ""))
    http = http_for(cfg, handler)
    assert read_posting("https://jobs.example/ld", http).startswith("Responsibilities")
    text = read_posting("https://jobs.example/plain", http)
    assert "SWE Intern" in text and "Home Jobs" not in text and "Legal" not in text
    assert "Ship it." in read_posting("https://jobs.example/apple", http)
    assert "C++" in read_posting("https://acme.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/123", http)
    for url in ("https://jobs.example/js", "https://jobs.example/private", "https://www.linkedin.com/jobs/view/1",
                "https://jobs.example/blocked"):
        with pytest.raises(PostingUnreadable):
            read_posting(url, http)


def test_a_pasted_posting_is_a_full_posting():
    from jobpipe.sources.posting import has_posting

    job = job_from_text("  We build EHR software.\nWhat you bring: C#, Angular.  ", "Senior Full Stack Developer",
                        "Example Co", "Remote, Canada")
    assert has_posting(job) and job.description.startswith("We build")
    assert job.source == "manual" and job.job_id.startswith("h:") and job.country == "CA"
