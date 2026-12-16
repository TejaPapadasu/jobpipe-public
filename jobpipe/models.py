"""Data types that travel between pipeline stages."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Higher wins when the same job arrives from several sources: the ATS copy has the full text and questions.
SOURCE_PRIORITY = {
    "greenhouse": 100,
    "lever": 100,
    "ashby": 100,
    "workday": 90,
    "eightfold": 90,
    "jsearch": 50,
    "simplify": 40,
    "gmail": 30,
    "fixture": 10,
}


class JobState(str, Enum):
    NEW = "new"
    FILTERED = "filtered"  # prefilter dropped it (Skipped tab)
    SCREENED = "screened"
    SKIPPED = "skipped"  # screen decided skip (Skipped tab)
    READY = "ready"  # resume chosen, row written
    ERROR = "error"


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = ""
    source: str
    company: str
    title: str
    location: str = ""
    country: str | None = None
    remote: Literal["remote", "hybrid", "onsite", "unknown"] = "unknown"
    url: str
    apply_url: str | None = None
    description: str = ""
    description_truncated: bool = False
    posted_at: datetime | None = None
    ats: str | None = None
    ats_job_id: str | None = None
    board_token: str | None = None
    source_note: str = ""
    departments: list[str] = []
    employment_type: str | None = None
    # Filled in by later stages.
    role_types: list[str] = []
    seniority: str | None = None
    flags: list[str] = []
    alt_sources: list[str] = []
    state: JobState = JobState.NEW

    @property
    def priority(self) -> int:
        return SOURCE_PRIORITY.get(self.source.split(":")[0], 0)

    def add_flag(self, flag: str) -> None:
        if flag and flag not in self.flags:
            self.flags.append(flag)


class ScreenResult(BaseModel):
    """What the screen model returns. Its `decision` is advisory; code applies the rule."""

    model_config = ConfigDict(extra="forbid")

    fit_score: int = Field(ge=0, le=100)
    must_haves: list[str] = []
    matched: list[str] = []
    missing: list[str] = []
    base_resume_coverage: float = Field(ge=0, le=1)
    flags: list[str] = []
    seniority: str = ""
    role_type: list[str] = []
    job_type: Literal["internship", "co_op", "full_time", "contract", "unknown"] = "unknown"
    timing_flags: list[str] = []
    decision: Literal["skip", "base", "tailor"]
    reason: str = Field(max_length=400)

    @field_validator("must_haves", "matched", "missing", "flags", "timing_flags")
    @classmethod
    def _short_items(cls, v: list[str]) -> list[str]:
        return [s.strip()[:120] for s in v if s and s.strip()][:15]


class Decision(BaseModel):
    decision: Literal["skip", "base", "tailor"]
    resume_type: Literal["base", "tailored", "none"] = "none"
    variant: str | None = None
    reason: str = ""
    flags: list[str] = []


class PlanBullet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    text: str = Field(min_length=10, max_length=400)


class PlanEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    tools: list[str] = []  # projects only: which of the record's tools to show
    bullets: list[PlanBullet]


class PlanSkillRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=2, max_length=40)
    items: list[str] = Field(min_length=1, max_length=16)


class TailorPlan(BaseModel):
    """ID-referenced selection plan. Code copies org, title and dates from profile.yaml verbatim."""

    model_config = ConfigDict(extra="forbid")
    experience: list[PlanEntry]
    projects: list[PlanEntry]
    skills: list[PlanSkillRow] = Field(min_length=1, max_length=6)
    awards: list[list[str]] = Field(default_factory=list, max_length=4)
    extra: list[str] = Field(default_factory=list, max_length=12)  # bullet IDs that fill leftover space, best first
    rationale: str = Field(default="", max_length=600)


class Question(BaseModel):
    q_index: int
    label: str
    description: str = ""
    field_type: str = "input_text"
    required: bool = False
    options: list[str] = []
    char_limit: int | None = None
    category: Literal["standard", "custom", "demographic", "location"] = "custom"


class Answer(BaseModel):
    q_index: int
    answer: str
    status: Literal["DRAFTED", "NEEDS YOU"]
    note: str = ""


class RunStats(BaseModel):
    run_id: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: datetime | None = None
    mode: str = "full"
    dry_run: bool = False
    counts: dict[str, int] = {}
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    est_cost_usd: float = 0.0
    errors: list[str] = []
    notes: list[str] = []

    def bump(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n


def normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", s.lower())).strip()


def hash_job_id(company: str, title: str, location: str) -> str:
    key = "|".join(normalize_text(x) for x in (company, title, location))
    return "h:" + hashlib.sha1(key.encode()).hexdigest()[:16]
