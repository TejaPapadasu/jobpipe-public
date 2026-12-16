"""Technical application questions and answer drafts.

Only open-ended questions about Teja's technical work are kept: accomplishments, projects, research, skills and
fit for the role. Everything else (name, links, visa and sponsorship, dates, location, demographics, agreements,
"why us") is dropped in code before any Claude call, because Teja answers those faster by hand. Claude drafts
the rest from profile.yaml, can still SKIP a question that turns out not to be technical, and every draft is
checked against the profile.
"""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from jobpipe.config import Config
from jobpipe.llm.gateway import LLMError, LLMGateway, load_prompt, untrusted
from jobpipe.models import Answer, Job, Question
from jobpipe.pipeline.normalize import html_to_text
from jobpipe.pipeline.truth_check import check_free_text
from jobpipe.profile_index import ProfileIndex

DEMOGRAPHIC = re.compile(r"gender|sex\b|sexual orientation|race|ethnic|hispanic|latin[oa]|veteran|disabilit|pronoun|"
                         r"transgender|lgbt|demographic|age range|date of birth|marital|religio|personal preferences|"
                         r"preferred name|self-identif|eeo", re.I)
AGREEMENT = re.compile(r"arbitrat|agreement|consent|acknowledg|certif(y|ication that)|attest|privacy (policy|notice)|"
                       r"ai policy|terms|non-?compete|background check|i understand|i confirm|i agree", re.I)
# Common form questions Teja answers by hand. Matched on the label only, and kept specific so technical
# questions ("high availability", "a major challenge", "your graduate research") are not caught.
NOT_TECHNICAL = re.compile(
    r"\bname\b|e-?mail|phone|(home|mailing|street|current|your) address|^address|zip|postal|"
    r"(your|current|preferred|work|office) location|^location|where (are you|do you) (live|located|based|reside)|"
    r"(city|state|country) of (residence|citizenship)|^(city|state|country)\b|relocat|commut|"
    r"linkedin|github|website|portfolio|scholar|twitter|\bx profile|profile url|"
    r"visa|sponsor|authori[sz]ed|work authori[sz]ation|citizen|immigration|clearance|export control|\bitar\b|"
    r"salary|compensation|pay expectation|desired pay|start date|start your|start working|when can you start|earliest|"
    r"deadlines?\b|timeline consideration|competing offer|"
    r"availab(le|ility) to (start|work|begin|intern)|your availability|graduation|when (will|do) you graduate|"
    r"\bgpa\b|grade point|sat score|act score|test score|highest degree|degree (type|level|program)|field of study|"
    r"which (school|university|college)|refer(red|ral)|hear about|how did you (hear|find|learn)|"
    r"(worked|interviewed|applied) (with|for|at|to) (us|[a-z]+) before|(previously|currently) (worked|employed|interviewed|applied)|"
    r"employed by|relatives? (who|working|employed)|family member|conflict of interest|notice period|cover letter|"
    r"additional information|anything else|"
    r"why (do you want|are you interested|would you like|us\b|join|this (company|team|role))|interest(ed)? in (working|joining)|"
    r"^why [\w .&-]+\?$|signature|today'?s date", re.I)
_LIMIT = re.compile(r"(\d{2,5})\s*(characters|chars|character)", re.I)
_WORDS = re.compile(r"(\d{2,4})\s*words", re.I)


class DraftItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q_index: int
    answer: str = Field(max_length=4000)
    status: Literal["DRAFTED", "NEEDS YOU", "SKIP"]
    evidence: list[str] = []


class DraftAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: list[DraftItem]


def _char_limit(label: str, description: str) -> int | None:
    text = f"{label} {description}"
    if m := _LIMIT.search(text):
        return int(m.group(1))
    if m := _WORDS.search(text):
        return int(m.group(1)) * 6
    return None


def greenhouse_questions(raw: dict) -> list[Question]:
    out: list[Question] = []

    def add(q: dict, category: str) -> None:
        fields = q.get("fields") or []
        types = [f.get("type", "") for f in fields]
        if types and all(t == "input_hidden" for t in types):
            return
        field_type = "input_file" if "input_file" in types else (types[0] if types else "input_text")
        options = [v.get("label", "") for f in fields for v in f.get("values") or []]
        desc = html_to_text(q.get("description"))
        label = q.get("label", "").strip()
        out.append(Question(q_index=len(out), label=label, description=desc[:500], field_type=field_type,
                            required=bool(q.get("required")), options=options, char_limit=_char_limit(label, desc),
                            category=category))

    for q in raw.get("questions") or []:
        add(q, "standard" if (q.get("fields") or [{}])[0].get("name") in ("first_name", "last_name", "email", "phone", "resume", "cover_letter") else "custom")
    for q in raw.get("location_questions") or []:
        add(q, "location")
    for block in raw.get("compliance") or []:
        for q in block.get("questions") or []:
            add(q, "demographic")
    demo = raw.get("demographic_questions") or {}
    for q in (demo.get("questions") if isinstance(demo, dict) else demo) or []:
        add({"label": q.get("label"), "required": q.get("required"),
             "fields": [{"type": q.get("type", "multi_value_single_select"), "values": [{"label": a.get("label")} for a in q.get("answer_options") or []]}]},
            "demographic")
    return out


def technical_questions(questions: list[Question]) -> list[Question]:
    """Open-ended questions that may be about technical work; every common form question is dropped here."""
    out = []
    for q in questions:
        if q.category in ("demographic", "location", "standard") or q.options or q.field_type not in ("textarea", "input_text"):
            continue
        label = q.label.strip()
        if DEMOGRAPHIC.search(label) or AGREEMENT.search(label) or NOT_TECHNICAL.search(label):
            continue
        if q.field_type == "input_text" and len(label.split()) < 5 and not (q.char_limit and q.char_limit >= 300):
            continue  # short single-line fields are facts, not essays
        out.append(q)
    return out


def _limit(q: Question, cfg: Config) -> int:
    return min(q.char_limit or cfg.answers.max_answer_chars, cfg.answers.max_answer_chars)


def build_prompt(job: Job, cfg: Config, profile: ProfileIndex, questions: list[Question]) -> str:
    # Claude is shown 90% of the real limit, so a near miss still fits.
    qs = [{"q_index": q.q_index, "question": q.label, "details": q.description[:300],
           "char_limit": int(_limit(q, cfg) * 0.9), "required": q.required} for q in questions]
    meta = {"company": job.company, "title": job.title, "location": job.location}
    return "\n\n".join([
        "Candidate profile (JSON):\n" + profile.llm_view(),
        "<job_meta>\n" + json.dumps(meta, ensure_ascii=False) + "\n</job_meta>",
        untrusted("job_posting", job.description[:8000]),
        untrusted("questions", json.dumps(qs, ensure_ascii=False)),
        "Return answers for exactly these q_index values.",
    ])


def _validator(questions: list[Question], cfg: Config, profile: ProfileIndex, approved: str = ""):
    by_index = {q.q_index: q for q in questions}

    def check(d: DraftAnswers) -> list[str]:
        problems = []
        got = {a.q_index for a in d.answers}
        if got != set(by_index):
            problems.append(f"answer exactly q_index {sorted(by_index)} (got {sorted(got)})")
        for a in d.answers:
            q = by_index.get(a.q_index)
            if q is None or a.status != "DRAFTED":
                continue
            limit = _limit(q, cfg)
            if len(a.answer) > limit:
                problems.append(f"q_index {a.q_index}: {len(a.answer)} characters, limit {limit}")
            for p in check_free_text(a.answer, profile, approved):
                problems.append(f"q_index {a.q_index}: {p}")
        return problems

    return check


def draft_answers(job: Job, cfg: Config, profile: ProfileIndex, gateway: LLMGateway, questions: list[Question]) -> list[Answer]:
    """Drafts for the technical questions only (DRAFTED, or NEEDS YOU when the profile lacks the facts)."""
    if not questions:
        return []
    check = _validator(questions, cfg, profile, job.title)
    try:
        drafts = gateway.call(task=f"answers:{job.job_id}", system=load_prompt("answers"),
                              prompt=build_prompt(job, cfg, profile, questions), output=DraftAnswers,
                              model=cfg.llm.answers_model, effort=cfg.llm.answers_effort, retries=1, validate=check)
        failed: dict[int, str] = {}
    except LLMError as e:
        if not isinstance(e.last, DraftAnswers):
            return [Answer(q_index=q.q_index, answer="", status="NEEDS YOU", note=f"draft failed: {str(e)[:160]}")
                    for q in questions]
        drafts = e.last  # keep the answers that passed; only the failing ones become NEEDS YOU
        failed = {}
        for p in check(drafts):
            if m := re.match(r"q_index (\d+): (.*)", p):
                failed[int(m.group(1))] = m.group(2)
        drafts.answers = [d for d in drafts.answers if d.q_index in {q.q_index for q in questions}]
        for q in questions:
            if q.q_index not in {d.q_index for d in drafts.answers}:
                failed[q.q_index] = "no draft returned"
                drafts.answers.append(DraftItem(q_index=q.q_index, answer="", status="NEEDS YOU"))
    out = []
    for d in sorted(drafts.answers, key=lambda d: d.q_index):
        if d.q_index in failed:
            out.append(Answer(q_index=d.q_index, answer="", status="NEEDS YOU", note=f"draft failed checks: {failed[d.q_index][:160]}"))
            continue
        if d.status == "SKIP":
            continue
        note = ("draft from " + ", ".join(d.evidence[:4])) if d.evidence and d.status == "DRAFTED" else \
               (d.answer[:200] if d.status == "NEEDS YOU" else "draft")
        out.append(Answer(q_index=d.q_index, answer=d.answer if d.status == "DRAFTED" else "", status=d.status, note=note))
    return out
