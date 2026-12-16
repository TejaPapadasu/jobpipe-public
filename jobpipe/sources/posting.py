"""Read a job's full posting from its page, so the screen, tailoring and answers always work from the real text.

Sources such as Simplify, alert emails and JSearch often list a job with only a title. Before any Claude call,
the posting is read from the job's link:
- Greenhouse, Lever and Ashby links go through their public APIs.
- Oracle Cloud career sites go through their public read-only job API.
- Any other page: the posting's structured data (schema.org JobPosting in JSON-LD, which Workday, Eightfold,
  Microsoft, Stripe and many others publish), else the job data a React page embeds (Apple), else the page's
  own text when it reads like a posting (Amazon, SmartRecruiters, TikTok...).
- Everything goes through SafeHttp: robots.txt, per-host delays, no LinkedIn. A site that refuses us (403,
  robots.txt) or only fills the page with JavaScript (Meta) is unreadable; that is never worked around.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from jobpipe.models import Job
from jobpipe.net.safe_http import BlockedRequest, SafeHttp, SourceBlocked
from jobpipe.pipeline.normalize import html_to_text
from jobpipe.sources.detect import fetch_job_by_url, parse_ats_url

MIN_POSTING_CHARS = 400  # page text shorter than this is not a posting
MAX_POSTING_CHARS = 20000
API_ATS = ("greenhouse", "lever", "ashby")
_JSONLD = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
_CHROME = re.compile(r"(?is)<(nav|header|footer|noscript|svg|form|button)\b.*?</\1>")
_MAIN = re.compile(r"(?is)<main\b[^>]*>(.*?)</main>")
_HYDRATION = re.compile(r'__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)')
_ORACLE = re.compile(r"/hcmUI/CandidateExperience/[^/]+/sites/([^/]+)/(?:job|requisitions/preview)/(\d+)")
# Fields of an embedded job record, in reading order.
_EMBEDDED_FIELDS = ("jobSummary", "description", "responsibilities", "minimumQualifications", "preferredQualifications",
                    "qualifications")
_ORACLE_FIELDS = ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")
_POSTING_WORDS = re.compile(r"qualifications?|requirements|responsibilit|what you.?ll do|you will|about the (role|team|job)"
                            r"|experience (with|in)", re.I)


class PostingUnreadable(Exception):
    """The posting's text can't be read politely (blocked, robots.txt, JavaScript-only page, LinkedIn)."""


def has_posting(job: Job) -> bool:
    """The job carries its full posting: its source gave the whole text (job boards), or it was read from the page."""
    return bool(job.description.strip()) and not job.description_truncated


def _jsonld_description(page: str) -> str:
    for blob in _JSONLD.findall(page):
        try:
            data = json.loads(blob.strip())
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and "JobPosting" in str(item.get("@type")):
                return html_to_text(item.get("description") or "")
    return ""


def _embedded_description(page: str) -> str:
    """The job record a React Router page embeds as JSON (Apple's job pages)."""
    m = _HYDRATION.search(page)
    if not m:
        return ""
    try:
        data = json.loads(json.loads(m.group(1)))
    except ValueError:
        return ""
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            parts = [str(node[k]) for k in _EMBEDDED_FIELDS if isinstance(node.get(k), str) and node[k].strip()]
            if len(parts) >= 2:
                return html_to_text("\n\n".join(parts))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return ""


def _oracle_description(url: str, http: SafeHttp) -> str | None:
    """Oracle Cloud (HCM) career sites: the public job-details API. None when the link isn't one."""
    m = _ORACLE.search(urlsplit(url).path)
    if not m:
        return None
    site, job_id = m.groups()
    api = (f"https://{urlsplit(url).netloc}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
           f'?expand=all&onlyData=true&finder=ById;Id="{job_id}",siteNumber={site}')
    item = (http.get_json(api).get("items") or [{}])[0]
    return html_to_text("\n\n".join(str(item[k]) for k in _ORACLE_FIELDS if item.get(k)))


def _page_text(page: str) -> str:
    page = _CHROME.sub(" ", page)
    main = _MAIN.search(page)
    text = html_to_text(main.group(1)) if main else ""
    return text if len(text) >= MIN_POSTING_CHARS else html_to_text(page)


def read_posting(url: str, http: SafeHttp) -> str:
    """The posting's full text, or PostingUnreadable saying why not."""
    ref = parse_ats_url(url)
    try:
        if ref and ref.ats in API_ATS and ref.token and ref.job_id:
            text = fetch_job_by_url(url, http).description
        elif (oracle := _oracle_description(url, http)) is not None:
            text = oracle
        else:
            resp = http.get(url)
            resp.raise_for_status()
            text = _jsonld_description(resp.text) or _embedded_description(resp.text) or _page_text(resp.text)
    except BlockedRequest as e:
        raise PostingUnreadable(f"never fetched: {e}") from e
    except SourceBlocked as e:
        raise PostingUnreadable(f"the site refused us: {e}") from e
    if len(text) < MIN_POSTING_CHARS or not _POSTING_WORDS.search(text):
        raise PostingUnreadable("no posting text on the page (it may load it with JavaScript)")
    return text[:MAX_POSTING_CHARS]


def fill_posting(job: Job, http: SafeHttp) -> None:
    """Put the posting's text in job.description; whatever the list said (category, terms) stays below it."""
    text = read_posting(job.url, http)
    job.description = text + ("\n\n" + job.description if job.description else "")
    job.description_truncated = False
