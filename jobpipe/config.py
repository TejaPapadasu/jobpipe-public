"""Load and strictly validate config.yaml and role_taxonomy.yaml; read secrets from the environment.

On/off switches accept only 1, 0, yes or no. Anything else (true, false, 2, "maybe") is an error
that names the key. Unknown keys are rejected so typos never pass silently.
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """Raised with a human-readable message when config is invalid."""


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader without implicit booleans, so `yes`/`true` reach the Flag validator as text."""


_StrictLoader.yaml_implicit_resolvers = {
    key: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load_yaml_strict(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=_StrictLoader)  # noqa: S506 - SafeLoader subclass


def _flag(value: Any) -> bool:
    if isinstance(value, bool):  # programmatic construction (tests)
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("yes", "no"):
        return value.strip().lower() == "yes"
    raise ValueError(f"must be 1, 0, yes or no (got {value!r})")


Flag = Annotated[bool, BeforeValidator(_flag)]
Effort = Literal["low", "medium", "high"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileConfig(_Base):
    path: str = "profile.yaml"  # your profile, kept out of git; CI points JOBPIPE_PROFILE at a copy from a secret


class LLMConfig(_Base):
    backend: Literal["claude_code", "mock"] = "claude_code"
    screen_model: str = "claude-haiku-5-5"
    tailor_model: str = "claude-opus-5-5"
    answers_model: str = "claude-opus-5-5"
    screen_effort: Effort = "low"
    tailor_effort: Effort = "high"
    answers_effort: Effort = "high"
    timeout_seconds: int = Field(420, ge=10, le=900)
    concurrency: int = Field(3, ge=1, le=6)
    claude_bin: str = "claude"


class LocationConfig(_Base):
    countries: list[str] = ["US"]
    preferred: list[str] = []
    remote: Literal["any", "hybrid_or_remote", "remote_only"] = "any"
    keep_unknown_location: Flag = True


class FilterConfig(_Base):
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []
    exclude_title_keywords: list[str] = []
    max_age_days: int = Field(2, ge=1)  # older postings are ignored entirely (never written)


class Dealbreakers(_Base):
    no_cpt_opt: Flag = True  # skip only an explicit "no CPT/OPT / no F-1"; "no sponsorship" is just a flag
    citizens_only: Flag = True
    us_person_only: Flag = True
    security_clearance: Flag = True
    return_to_school: Flag = True  # internship needing a return to school, when it starts after fulltime_graduation or names no term
    too_many_years: Flag = False
    max_years_required: int = 3


class ScreenConfig(_Base):
    skip_threshold: int = Field(40, ge=0, le=100)
    base_coverage_threshold: float = Field(0.75, ge=0, le=1)
    tailor_all: Flag = False  # every job that passes the screen gets a tailored resume
    notify_fit_threshold: int = Field(80, ge=0, le=100)
    max_screen_per_run: int = Field(80, ge=0)  # the rest wait, unwritten, for the next run
    max_tailor_per_run: int = Field(15, ge=0)  # highest fits first; the rest get a base resume and a later retry
    description_max_chars: int = Field(12000, ge=1000)


IsoDate = Annotated[str, BeforeValidator(lambda v: v.isoformat() if isinstance(v, date) else v)]


class Timeline(_Base):
    internship_earliest_start: IsoDate
    internship_graduation: IsoDate
    fulltime_earliest_start: IsoDate
    fulltime_graduation: IsoDate


class CandidateConfig(_Base):
    work_authorization: str | None = None  # told to the screen so it can flag visa and timing problems


class AnswersConfig(_Base):
    """Drafts for technical application questions only."""
    mode: Literal["eager", "on_review"] = "eager"
    max_answer_chars: int = Field(1200, ge=100)


class ResumeConfig(_Base):
    variants_file: str = "resume_variants.yaml"
    condensed_file: str = "condensed_bullets.yaml"  # one- and two-line bullet versions, made by pipeline/condense.py
    house_style_tex: str = "ReferenceResumeStyle/teja/TejaResume.tex"  # the style resumes copy
    show_gpa: Flag = False  # a strong GPA as a third education row
    variant_for_role: dict[str, str] = {}
    default_variant: str = "swe"
    char_budget: int = Field(5800, ge=1000)
    out_dir: str = "out"
    file_pattern: str = "{name}_{company}_{role}_{date}.pdf"
    tectonic_bin: str = "tectonic"


class Company(_Base):
    name: str
    ats: Literal["greenhouse", "lever", "ashby", "eightfold", "workday", "alerts_only"]
    board_token: str | None = None
    site: str | None = None  # eightfold: careers host; workday: full myworkdayjobs URL
    domain: str | None = None  # eightfold `domain` query parameter
    enabled: Flag = True
    careers_url: str | None = None
    jsearch_query: str | None = None
    search_text: str | None = None  # eightfold/workday keyword search
    search_terms: list[str] = []  # several searches per poll (eightfold/workday); workday without any: newest first
    facets: dict[str, list[str]] = {}  # workday: the site's own filters by name, {locationHierarchy1: [United States of America]}
    api: Literal["pcsx", "v2"] | None = None  # eightfold API flavour (default pcsx)

    @model_validator(mode="after")
    def _locator(self) -> "Company":
        if self.ats in ("greenhouse", "lever", "ashby") and not self.board_token:
            raise ValueError(f"{self.name}: ats '{self.ats}' needs board_token")
        if self.ats in ("eightfold", "workday") and not self.site:
            raise ValueError(f"{self.name}: ats '{self.ats}' needs site")
        return self

    @property
    def key(self) -> str:
        return slug(self.name)


class JSearchConfig(_Base):
    enabled: Flag = False
    provider: Literal["rapidapi", "openwebninja"] = "rapidapi"
    queries: list[str] = []
    date_posted: Literal["all", "today", "3days", "week", "month"] = "week"
    country: str = "us"
    max_calls_per_run: int = Field(6, ge=0)
    monthly_call_budget: int = Field(180, ge=0)
    cache_hours: int = Field(12, ge=0)
    company_backstop: Flag = True  # one query per alerts-only company, rotating


class SimplifyList(_Base):
    name: str
    repo: str  # "SimplifyJobs/Summer2027-Internships"
    branch: str = "dev"
    path: str = ".github/scripts/listings.json"


class SimplifyConfig(_Base):
    enabled: Flag = False
    terms: list[str] = []  # internship terms to keep, e.g. "Winter 2027"; postings with no term are kept; [] = all
    cache_hours: int = Field(3, ge=0)  # the lists change a few times a day; don't refetch 13 MB every poll
    lists: list[SimplifyList] = []


class GmailParser(_Base):
    name: str
    kind: Literal["linkedin", "generic"]
    from_contains: list[str]
    company: str | None = None


class GmailConfig(_Base):
    enabled: Flag = False
    window_days: int = Field(3, ge=1, le=30)
    max_messages: int = Field(50, ge=1)
    parsers: list[GmailParser] = []


class GoogleConfig(_Base):
    enabled: Flag = False
    sheet_title: str = "jobpipe"
    sheet_id: str | None = None
    drive_folder_name: str = "jobpipe resumes"
    drive_folder_id: str | None = None


class QuietHours(_Base):
    start: str = "23:00"
    end: str = "07:00"
    tz: str = "America/Los_Angeles"


class NotifyConfig(_Base):
    enabled: Flag = False
    server: str = "https://ntfy.sh"
    quiet_hours: QuietHours | None = None
    max_batch_items: int = 15


class HttpConfig(_Base):
    user_agent: str = "jobpipe/0.1 (personal job search; read-only)"
    per_host_delay_seconds: float = Field(1.0, ge=0)
    timeout_seconds: float = Field(30, ge=1)
    max_retries: int = Field(3, ge=0, le=6)


class ScheduleConfig(_Base):
    min_poll_minutes: int = Field(60, ge=60, description="Runs are never scheduled closer than this")
    full_run_cron: list[str] = ["17 2 * * *", "17 6 * * *", "17 10 * * *", "17 14 * * *", "17 18 * * *", "17 22 * * *"]


class Config(_Base):
    profile: ProfileConfig = ProfileConfig()
    llm: LLMConfig = LLMConfig()
    role_types: dict[str, Flag]
    seniority_levels: dict[str, Flag]
    locations: LocationConfig = LocationConfig()
    filters: FilterConfig = FilterConfig()
    dealbreakers: Dealbreakers = Dealbreakers()
    screen: ScreenConfig = ScreenConfig()
    timeline: Timeline
    candidate: CandidateConfig = CandidateConfig()
    answers: AnswersConfig = AnswersConfig()
    resume: ResumeConfig = ResumeConfig()
    companies: list[Company] = []
    jsearch: JSearchConfig = JSearchConfig()
    simplify: SimplifyConfig = SimplifyConfig()
    gmail: GmailConfig = GmailConfig()
    google: GoogleConfig = GoogleConfig()
    notify: NotifyConfig = NotifyConfig()
    http: HttpConfig = HttpConfig()
    schedule: ScheduleConfig = ScheduleConfig()

    # Filled from role_taxonomy.yaml, not from config.yaml.
    taxonomy: "RoleTaxonomy | None" = None
    root: str = str(ROOT)

    @property
    def selected_roles(self) -> set[str]:
        return {k for k, v in self.role_types.items() if v}

    @property
    def selected_seniority(self) -> set[str]:
        return {k for k, v in self.seniority_levels.items() if v}

    def company(self, name_or_key: str) -> Company | None:
        k = slug(name_or_key)
        return next((c for c in self.companies if c.key == k), None)

    def path(self, p: str) -> Path:
        """Resolve a config path: `~` expands, relative paths are relative to the repo root."""
        path = Path(os.path.expanduser(p))
        return path if path.is_absolute() else Path(self.root) / path


class RoleTaxonomy(_Base):
    roles: dict[str, list[str]]
    seniority: dict[str, list[str]]


Config.model_rebuild()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _format_errors(source: str, err: ValidationError) -> str:
    lines = [f"{source} is invalid:"]
    for e in err.errors():
        where = ".".join(str(p) for p in e["loc"]) or "(top level)"
        msg = e["msg"].removeprefix("Value error, ")
        if e["type"] == "extra_forbidden":
            msg = "unknown key (typo?)"
        lines.append(f"  - {where}: {msg}")
    return "\n".join(lines)


def load_config(path: Path | str | None = None, taxonomy_path: Path | str | None = None) -> Config:
    cfg_path = Path(path) if path else ROOT / "config.yaml"
    tax_path = Path(taxonomy_path) if taxonomy_path else cfg_path.parent / "role_taxonomy.yaml"
    try:
        raw = load_yaml_strict(cfg_path) or {}
        tax_raw = load_yaml_strict(tax_path) or {}
    except FileNotFoundError as e:
        raise ConfigError(f"missing file: {e.filename}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML syntax error: {e}") from e
    try:
        taxonomy = RoleTaxonomy.model_validate(tax_raw)
    except ValidationError as e:
        raise ConfigError(_format_errors(tax_path.name, e)) from e
    try:
        cfg = Config.model_validate({**raw, "root": str(cfg_path.parent.resolve())})
    except ValidationError as e:
        raise ConfigError(_format_errors(cfg_path.name, e)) from e
    cfg.taxonomy = taxonomy
    _cross_checks(cfg)
    return cfg


def _cross_checks(cfg: Config) -> None:
    assert cfg.taxonomy is not None
    problems = []
    for key in cfg.role_types:
        if key not in cfg.taxonomy.roles:
            problems.append(f"role_types.{key}: not in role_taxonomy.yaml (add its title synonyms there)")
    for key in cfg.seniority_levels:
        if key not in cfg.taxonomy.seniority:
            problems.append(f"seniority_levels.{key}: not in role_taxonomy.yaml")
    names = [c.key for c in cfg.companies]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        problems.append(f"companies: '{dup}' is listed more than once")
    for role, variant in cfg.resume.variant_for_role.items():
        if role not in cfg.taxonomy.roles:
            problems.append(f"resume.variant_for_role.{role}: unknown role type")
    for t in ("internship_earliest_start", "internship_graduation", "fulltime_earliest_start", "fulltime_graduation"):
        value = getattr(cfg.timeline, t)
        if not re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", str(value)):
            problems.append(f"timeline.{t}: use YYYY-MM or YYYY-MM-DD (got {value!r})")
    if problems:
        raise ConfigError("config.yaml is invalid:\n" + "\n".join(f"  - {p}" for p in problems))


def env(name: str, required: bool = False) -> str | None:
    value = os.environ.get(name) or None
    if required and not value:
        raise ConfigError(f"missing secret {name} (set it in .env locally or as a GitHub Actions secret)")
    return value


def load_dotenv(path: Path | None = None) -> None:
    """Tiny .env loader: KEY=VALUE lines; existing environment variables win."""
    p = path or ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        if value and key.strip() not in os.environ:
            os.environ[key.strip()] = value


def today() -> date:
    return date.today()
