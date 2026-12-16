import httpx
import pytest

from jobpipe.config import HttpConfig
from jobpipe.net.safe_http import BlockedRequest, SafeHttp, SourceBlocked, WriteRule, check_policy
from tests.conftest import mock_client


def make(handler, **kw):
    return SafeHttp(HttpConfig(per_host_delay_seconds=0, max_retries=2), "test", client=mock_client(handler),
                    sleep=lambda s: None, **kw)


@pytest.mark.parametrize("url", ["https://www.linkedin.com/jobs/view/123", "https://linkedin.com/x", "https://lnkd.in/abc"])
def test_linkedin_is_never_fetched(url):
    with pytest.raises(BlockedRequest, match="LinkedIn"):
        check_policy("GET", url)


@pytest.mark.parametrize("method,url", [
    ("POST", "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"),
    ("POST", "https://api.lever.co/v0/postings/acme/abc?key=x"),
    ("POST", "https://jobs.ashbyhq.com/acme/abc/application"),
    ("POST", "https://careers.example.com/jobs/1/apply"),
    ("PUT", "https://example.com/applications/1"),
])
def test_apply_endpoints_are_refused(method, url):
    allow_everything = (WriteRule(method, url.split("/")[2], r".*"),)
    with pytest.raises(BlockedRequest):
        check_policy(method, url, allow_everything)


def test_post_needs_allowlist():
    with pytest.raises(BlockedRequest, match="allowlist"):
        check_policy("POST", "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/careers/jobs")
    rule = (WriteRule("POST", "acme.wd1.myworkdayjobs.com", r"^/wday/cxs/acme/careers/jobs$"),)
    check_policy("POST", "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/careers/jobs", rule)


def test_robots_disallow_raises_source_blocked():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api/")
        return httpx.Response(200, json={})
    http = make(handler)
    with pytest.raises(SourceBlocked, match="robots.txt"):
        http.get("https://careers.example.com/api/jobs")
    assert http.get("https://careers.example.com/careers").status_code == 200


def test_official_api_skips_robots():
    seen = []
    def handler(req):
        seen.append(req.url.path)
        return httpx.Response(200, json={"jobs": []})
    make(handler).get_json("https://boards-api.greenhouse.io/v1/boards/acme/jobs")
    assert "/robots.txt" not in seen


def test_403_blocks_and_429_retries():
    calls = {"n": 0}
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls["n"] += 1
        if req.url.path == "/blocked":
            return httpx.Response(403)
        return httpx.Response(429 if calls["n"] < 3 else 200, headers={"retry-after": "1"}, json={"ok": True})
    http = make(handler)
    with pytest.raises(SourceBlocked):
        http.get("https://site.example/blocked")
    assert http.get_json("https://site.example/ok") == {"ok": True}


def test_per_host_delay():
    waits = []
    t = {"now": 0.0}
    http = SafeHttp(HttpConfig(per_host_delay_seconds=2.0), "t", client=mock_client(lambda r: httpx.Response(200)),
                    sleep=waits.append, clock=lambda: t["now"], check_robots=False)
    http.get("https://a.example/1")
    http.get("https://a.example/2")
    assert waits and waits[-1] == pytest.approx(2.0)


def test_robots_longest_match_wins():
    from jobpipe.net.safe_http import Robots
    r = Robots("User-agent: *\nDisallow: /\nAllow: /$\nAllow: /careers\nAllow: /api/apply\n")
    assert r.can_fetch("jobpipe", "https://x.example/careers?query=swe")
    assert r.can_fetch("jobpipe", "https://x.example/api/apply/v2/jobs?domain=x.com")
    assert r.can_fetch("jobpipe", "https://x.example/")
    assert not r.can_fetch("jobpipe", "https://x.example/candidate/profile")
    r2 = Robots("User-agent: googlebot\nDisallow: /\n\nUser-agent: *\nDisallow: /private\nAllow: /private/ok$\n")
    assert r2.can_fetch("jobpipe", "https://x.example/jobs")
    assert not r2.can_fetch("jobpipe", "https://x.example/private/x")
    assert r2.can_fetch("jobpipe", "https://x.example/private/ok")
    assert not r2.can_fetch("jobpipe", "https://x.example/private/ok/more")
