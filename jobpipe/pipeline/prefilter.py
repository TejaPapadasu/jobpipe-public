"""Free filters before any Claude call: age, role type, seniority, location, keywords, work-authorization
dealbreakers and internships that need a return to school after the candidate's graduation.

- Age (`too_old`) comes first and applies to every source: an old posting is ignored entirely, never written.
- Every company faces the same filters (no company has been treated specially since 2026-12-15).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from jobpipe.config import Config
from jobpipe.models import Job, JobState
from jobpipe.pipeline.roles import looks_technical, match_roles, match_seniority

def too_old(job: Job, cfg: Config) -> bool:
    """Posted more than filters.max_age_days ago. No date: kept."""
    if job.posted_at is None:
        return False
    return datetime.now(timezone.utc) - job.posted_at > timedelta(days=cfg.filters.max_age_days)


# "This employer will not sponsor a work visa (H-1B)". Only a flag: a student can still work on CPT/OPT.
NO_SPONSORSHIP = re.compile(
    r"(unable|not able|cannot|can ?not|will not|won'?t|do(es)? not|are not able to|is not able to)\s+(to\s+)?"
    r"(offer\s+|provide\s+)?(visa\s+|employment\s+|immigration\s+|h-?1b\s+)?sponsor"
    r"|no\s+(visa|h-?1b|immigration|employment)\s+sponsorship"
    r"|sponsorship\s+(is\s+|will\s+)?not\s+(be\s+)?(available|provided|offered|possible)"
    r"|without\s+(the\s+need\s+for\s+)?(current\s+or\s+future\s+|now\s+or\s+in\s+the\s+future\s+)?(visa\s+|employer\s+|employment\s+)?sponsorship"
    r"|not\s+eligible\s+for\s+(visa\s+)?sponsorship",
    re.I,
)
# An explicit "no CPT/OPT / no F-1 students": the visa statement that rules out a CPT/OPT candidate (with citizens-only).
_CPT_OPT = r"(?:cpt\s*/\s*opt|opt\s*/\s*cpt|stem\s+opt|cpt|opt(?![\s-]+(?:in|out)\b)|f-?1(?:\s+(?:visa|students?|status))?)"
NO_CPT_OPT = re.compile(
    rf"(?:not|un)\s*(?:able|eligible|accepting|accept|considering|consider|support|supporting|hire|hiring)\w*\s+"
    rf"(?:to\s+)?(?:\w+\s+){{0,3}}?(?:candidates?\s+|students?\s+|applicants?\s+)?(?:on|with|for|under|in)?\s*{_CPT_OPT}\b"
    rf"|\b{_CPT_OPT}\s+(?:\w+\s+){{0,3}}?(?:is|are)\s+not\s+(?:accepted|eligible|supported|considered|available)"
    rf"|\bno\s+{_CPT_OPT}\b"
    rf"|\b{_CPT_OPT}\s+(?:candidates|students|applicants|holders)\s+(?:will\s+not|cannot|can\s?not)\b",
    re.I,
)
CITIZENS_ONLY = re.compile(
    r"(must|required to)\s+be\s+(a\s+)?u\.?s\.?\s+citizens?"
    r"|u\.?s\.?\s+citizenship\s+(is\s+)?(required|mandatory)"
    r"|requires?\s+u\.?s\.?\s+citizenship"
    r"|u\.?s\.?\s+citizens?\s+only"
    r"|only\s+u\.?s\.?\s+citizens"
    r"|(us|u\.s\.) person\s+status\s+(is\s+)?required",
    re.I,
)
# ITAR and other US-person rules: citizens, green-card holders, refugees and asylees only, so F-1 and OPT can't
# qualify. SpaceX and xAI carry an "ITAR requirements" block. "We may apply for an export license" (Databricks) or
# "may need to meet certain legal status requirements" (OpenAI) is not a bar and doesn't match.
US_PERSON = re.compile(
    r"\bitar\s+requirements\b"
    r"|must\s+be\s+(?:a\s+)?\(i\)\s+u\.?s\.?\s+citizen"
    r"|\bu\.?s\.?\s+persons?\s+(?:status\s+)?(?:is\s+|are\s+)?(?:required|only)\b"
    r"|(?:must|required\s+to)\s+be\s+(?:a\s+)?u\.?s\.?\s+persons?\b",
    re.I,
)
# A clearance the role needs. Checked line by line: a line or heading that makes it welcome rather than required
# ("beneficial, but not necessary", "Preferred", a pay differential for those who hold one) doesn't count.
CLEARANCE = re.compile(r"\b(?:security|secret|top\s+secret|sci|doe(?:\s+level)?\s+q)\s+clearance\b|\bts/sci\b"
                       r"|\bactive\s+clearance\b", re.I)
CLEARANCE_WELCOME = re.compile(r"prefer|beneficial|not\s+(?:necessary|required)|\ba\s+plus\b|nice\s+to\s+have|bonus"
                               r"|encourage|differential|may\s+provide|\bif\s+so\b|those\s+with", re.I)
WELCOME_HEADING = re.compile(r"prefer|nice\s+to\s+have|bonus|\bplus\b|desired", re.I)
YEARS = re.compile(r"(\d{1,2})\+?\s*(?:-\s*\d{1,2}\s*)?years?\s+(?:of\s+)?(?:professional\s+|industry\s+|relevant\s+|"
                   r"hands-on\s+|full-time\s+)?(?:work\s+)?experience", re.I)


def needs_clearance(text: str) -> bool:
    heading = ""
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith(("-", "*", "\u2022")) and len(s) < 80:
            heading = s  # a short line that isn't a bullet: the section it starts
        if CLEARANCE.search(s) and not CLEARANCE_WELCOME.search(s) and not (heading != s and WELCOME_HEADING.search(heading)):
            return True
    return False


INTERN_TITLE = re.compile(r"\b(?:interns?|internships?|co-?ops?|co op)\b", re.I)
_SEASON = r"(?:winter|spring|summer|fall|autumn)"
# "Summer 2027", "Summer '27", and lists such as "Spring or Summer 2027" or "Spring/Summer 2027" (every season counts).
TERM = re.compile(rf"\b({_SEASON}(?:\s*(?:/|,|&|\bor\b|\band\b)\s*{_SEASON})*)\s+(?:(?:term|semester|quarter|session)\s+)?"
                  r"(?:of\s+)?(?:(20\d\d)\b|'(\d\d)\b)", re.I)
SEASON_START = {"winter": 1, "spring": 1, "summer": 5, "fall": 9, "autumn": 9}
# The posting needs the intern enrolled again after the internship ends.
RETURN_TO_SCHOOL = re.compile(
    r"\breturn(?:ing)?\s+to\s+(?:school|university|college|(?:your\s+)?(?:studies|academic\s+program|degree\s+program))"
    r"|\bat\s+least\s+one\s+(?:more\s+|additional\s+|full\s+)?(?:academic\s+)?(?:semester|quarter|term)\s+"
    r"(?:of\s+(?:school|study|studies|coursework)\s+)?(?:remaining|left|to\s+complete)"
    r"|\bcontinu\w*\s+(?:in\s+)?(?:the\s+same\s+|your\s+)?(?:course\s+of\s+study|education|studies|degree|enrollment)\s+"
    r"(?:after|following)\s+(?:the\s+)?(?:completion\s+of\s+(?:the\s+)?)?internship",
    re.I,
)


def _terms(text: str) -> list[tuple[int, int]]:
    """(year, month) each named term starts, such as "Summer 2027" -> (2027, 5)."""
    out = []
    for m in TERM.finditer(text):
        year = int(m.group(2)) if m.group(2) else 2000 + int(m.group(3))
        out += [(year, SEASON_START[s.lower()]) for s in re.findall(_SEASON, m.group(1), re.I)]
    return out


def needs_return_after_graduation(job: Job, cfg: Config) -> bool:
    """An internship whose posting requires returning to school after it, when the candidate would already have
    graduated (timeline.fulltime_graduation).

    An internship whose term starts before graduation is kept: the candidate returns to school after it. One that
    starts at or after graduation is skipped, because the candidate can take it but can't return to school
    afterwards. A posting that names no term is skipped too, and one without a return requirement is always kept.
    The title's terms decide; without any, the posting's."""
    if job.seniority not in ("internship", "co_op") and not INTERN_TITLE.search(job.title):
        return False
    if not RETURN_TO_SCHOOL.search(job.description or ""):
        return False
    year, month = (int(x) for x in str(cfg.timeline.fulltime_graduation).split("-")[:2])
    terms = _terms(job.title) or _terms(job.description or "")
    return not any(t < (year, month) for t in terms)


@dataclass
class FilterOutcome:
    kept: list[Job]
    filtered: list[tuple[Job, str]]


def info_flags(job: Job) -> list[str]:
    """Worth knowing, never a reason to skip."""
    return ["visa:no_sponsorship"] if NO_SPONSORSHIP.search(job.description or "") else []


def dealbreaker_flags(job: Job, cfg: Config) -> list[str]:
    text = job.description or ""
    flags = []
    if cfg.dealbreakers.no_cpt_opt and NO_CPT_OPT.search(text):
        flags.append("dealbreaker:no_cpt_opt")
    if cfg.dealbreakers.citizens_only and CITIZENS_ONLY.search(text):
        flags.append("dealbreaker:citizens_only")
    if cfg.dealbreakers.us_person_only and US_PERSON.search(text):
        flags.append("dealbreaker:us_person")
    if cfg.dealbreakers.security_clearance and needs_clearance(text):
        flags.append("dealbreaker:clearance")
    if cfg.dealbreakers.return_to_school and needs_return_after_graduation(job, cfg):
        flags.append("dealbreaker:return_to_school")
    if cfg.dealbreakers.too_many_years:
        years = [int(m.group(1)) for m in YEARS.finditer(text)]
        if years and min(years) > cfg.dealbreakers.max_years_required:
            flags.append(f"dealbreaker:years_{min(years)}+")
    return flags


def _keyword_hit(words: list[str], text: str) -> str | None:
    for w in words:
        if re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", text):
            return w
    return None


def _country_ok(job: Job, cfg: Config) -> bool:
    if job.country is None:
        return cfg.locations.keep_unknown_location
    allowed = {c.upper() for c in cfg.locations.countries}
    return job.country.upper() in allowed


def _remote_ok(job: Job, cfg: Config) -> bool:
    policy = cfg.locations.remote
    if policy == "any" or job.remote == "unknown":
        return True
    if policy == "remote_only":
        return job.remote == "remote"
    return job.remote in ("remote", "hybrid")


def classify(job: Job, cfg: Config) -> None:
    """Fill role_types and seniority from the title."""
    assert cfg.taxonomy is not None
    job.role_types = match_roles(job.title, cfg.taxonomy)
    job.seniority = match_seniority(job.title, cfg.taxonomy)


def prefilter(jobs: list[Job], cfg: Config) -> FilterOutcome:
    selected_roles = cfg.selected_roles
    selected_levels = cfg.selected_seniority
    kept: list[Job] = []
    filtered: list[tuple[Job, str]] = []

    for job in jobs:
        classify(job, cfg)
        role_hit = bool(set(job.role_types) & selected_roles)
        ambiguous = not job.role_types and looks_technical(job.title)
        if ambiguous:
            job.add_flag("role_type:ambiguous")
        role_ok = role_hit or ambiguous
        country_ok = _country_ok(job, cfg)
        if job.country is None:
            job.add_flag("location:unknown_country")

        reason = None
        text = f"{job.title}\n{job.description}".lower()
        if not role_ok:
            reason = "role type not selected"
        elif job.seniority and job.seniority not in selected_levels:
            reason = f"seniority: {job.seniority}"
        elif not country_ok:
            reason = f"outside {','.join(cfg.locations.countries)} ({job.location})"
        elif not _remote_ok(job, cfg):
            reason = f"remote policy: {job.remote}"
        elif (hit := _keyword_hit(cfg.filters.exclude_title_keywords, job.title.lower())):
            reason = f"excluded title keyword: {hit}"
        elif (hit := _keyword_hit(cfg.filters.exclude_keywords, text)):
            reason = f"excluded keyword: {hit}"
        elif cfg.filters.include_keywords and not _keyword_hit(cfg.filters.include_keywords, text):
            reason = "no include keyword"
        else:
            flags = dealbreaker_flags(job, cfg)
            if flags:
                reason = flags[0].replace("dealbreaker:", "dealbreaker: ")
                for f in flags:
                    job.add_flag(f)
        for f in info_flags(job):
            job.add_flag(f)
        if reason:
            job.state = JobState.FILTERED
            filtered.append((job, reason))
        else:
            kept.append(job)
    return FilterOutcome(kept, filtered)
