"""Job-alert emails through the Gmail API (read-only), with pluggable per-sender parsers from config.yaml.

LinkedIn alerts: title, company, location and link are taken from the email; the LinkedIn page is never
fetched. If the same job is on a company's ATS board fetched this run, dedupe keeps the ATS copy; otherwise
the row keeps the LinkedIn link with source_note "manual: LinkedIn only".
Adding a company's alert format = adding a parser entry (and, if needed, a parser function), not a pipeline change.
"""

from __future__ import annotations

import base64
import html
import re
from datetime import datetime, timezone
from typing import Any, Callable

from jobpipe.config import Config, GmailParser
from jobpipe.log import get_logger
from jobpipe.models import Job
from jobpipe.pipeline.normalize import finalize, html_to_text
from jobpipe.sources.jsearch import match_company

log = get_logger(__name__)
API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
_ANCHOR = re.compile(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_LI_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html_to_text(fragment)).strip()


_BLOCK_END = re.compile(r"</(?:div|p|td|tr|li|h\d)>|<br\s*/?>", re.I)
_LI_BUTTON = re.compile(r"(?i)^(view|apply|see all|easy apply|view job)\b")
# LinkedIn appends badges after the location: "Actively recruiting", "36 company alumni", "$5K-$7K / month"...
_LI_BADGES = re.compile(
    r"\s+(?:Actively recruiting|Fast growing|Easy Apply|Promoted|Be an early applicant|Top applicant|Viewed|"
    r"\d+ (?:company|school) alumni|\d+ connections?|\d+ applicants?|"
    r"\$[\d.,]+[KkMm]?(?:\s*-\s*\$[\d.,]+[KkMm]?)?\s*/\s*(?:yr|year|month|mo|hr|hour)).*$", re.I)


def _blocks(fragment: str) -> list[str]:
    return [t for t in (_text(part) for part in _BLOCK_END.split(fragment)) if t]


def parse_linkedin(html_body: str, parser: GmailParser, cfg: Config) -> list[Job]:
    """LinkedIn alert: each job card links to /jobs/view/<id>.

    Two card layouts exist: the title is the link text with "Company · Location" right after the link, or the whole
    card (title, then "Company · Location", then badges) sits inside one link. Both are read block by block.
    """
    anchors = [(m.start(), m.end(), html.unescape(m.group(1)), m.group(2)) for m in _ANCHOR.finditer(html_body)]
    cards: dict[str, list[str]] = {}
    for i, (start, end, href, inner) in enumerate(anchors):
        m = _LI_JOB.search(href)
        if not m:
            continue
        blocks = cards.setdefault(m.group(1), [])
        nxt = anchors[i + 1][0] if i + 1 < len(anchors) else min(len(html_body), end + 1500)
        for b in _blocks(inner) + _blocks(html_body[end:nxt]):
            if not _LI_BUTTON.match(b) and b not in blocks:
                blocks.append(b)
    jobs = []
    for jid, blocks in cards.items():
        if not blocks:
            continue
        title, rest = blocks[0], blocks[1:]
        company, location = "", ""
        line = next((b for b in rest if " · " in b), None)
        if line is not None:
            company, _, location = line.partition(" · ")
        elif rest:
            company = rest[0]
            location = rest[1] if len(rest) > 1 else ""
        company, location = company.strip(), _LI_BADGES.sub("", location).strip()
        matched = match_company(cfg, company) if company else None
        jobs.append(finalize(Job(
            source="gmail:linkedin",
            company=matched.name if matched else company or "Unknown company",
            title=title,
            location=location,
            url=f"https://www.linkedin.com/jobs/view/{jid}",
            source_note="manual: LinkedIn only",
        )))
    return jobs


def parse_generic(html_body: str, parser: GmailParser, cfg: Config) -> list[Job]:
    """Company alert emails: job links with the job title as the link text."""
    company = cfg.company(parser.company) if parser.company else None
    jobs, seen = [], set()
    for m in _ANCHOR.finditer(html_body):
        href, text = html.unescape(m.group(1)), _text(m.group(2))
        if not text or len(text) < 6 or re.match(r"(?i)^(view|see|unsubscribe|manage|privacy|apply|search|learn)", text):
            continue
        if not re.search(r"/(job|jobs|careers|position|details)/", href) or href in seen:
            continue
        seen.add(href)
        jobs.append(finalize(Job(source=f"gmail:{parser.name}", company=company.name if company else (parser.company or "Unknown"),
                                 title=text, url=href,
                                 source_note=f"from {parser.name} alert email")))
    return jobs


PARSERS: dict[str, Callable[[str, GmailParser, Config], list[Job]]] = {"linkedin": parse_linkedin, "generic": parse_generic}


def _html_parts(payload: dict) -> list[str]:
    out = []
    stack = [payload]
    while stack:
        part = stack.pop()
        stack.extend(part.get("parts") or [])
        data = (part.get("body") or {}).get("data")
        if data and part.get("mimeType") in ("text/html", "text/plain"):
            raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="ignore")
            out.append(raw if part.get("mimeType") == "text/html" else html.escape(raw).replace("\n", "<br>"))
    return out


class GmailAlertsSource:
    name = "gmail"

    def __init__(self, cfg: Config, creds: Any, state: Any = None) -> None:
        self.cfg = cfg
        self.creds = creds
        self.state = state

    def _parser_for(self, sender: str) -> GmailParser | None:
        sender = sender.lower()
        return next((p for p in self.cfg.gmail.parsers if any(f.lower() in sender for f in p.from_contains)), None)

    def fetch(self) -> list[Job]:
        froms = sorted({f for p in self.cfg.gmail.parsers for f in p.from_contains})
        if not froms:
            return []
        q = f"from:({' OR '.join(froms)}) newer_than:{self.cfg.gmail.window_days}d"
        listing = self.creds.request("GET", API, params={"q": q, "maxResults": str(self.cfg.gmail.max_messages)}).json()
        jobs: list[Job] = []
        for ref in listing.get("messages") or []:
            msg = self.creds.request("GET", f"{API}/{ref['id']}", params={"format": "full"}).json()
            headers = {h["name"].lower(): h["value"] for h in (msg.get("payload") or {}).get("headers") or []}
            parser = self._parser_for(headers.get("from", ""))
            if parser is None:
                continue
            for body in _html_parts(msg.get("payload") or {}):
                try:
                    found = PARSERS[parser.kind](body, parser, self.cfg)
                except Exception as e:  # one odd email never stops the source
                    log.info("gmail parser %s failed on a message: %s", parser.name, e)
                    continue
                for j in found:
                    j.posted_at = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, tz=timezone.utc)
                jobs.extend(found)
                if found:
                    break
        return jobs
