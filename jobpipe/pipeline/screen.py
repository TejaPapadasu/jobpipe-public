"""Claude screen (Haiku) and the decision rule. Claude's decision is advisory; code applies the thresholds."""

from __future__ import annotations

import json
import re

from jobpipe.config import Config
from jobpipe.llm.gateway import LLMGateway, load_prompt, untrusted
from jobpipe.models import Decision, Job, ScreenResult
from jobpipe.pipeline.prefilter import CLEARANCE_WELCOME
from jobpipe.profile_index import ProfileIndex

SENIORITY_KEYS = {"internship", "co_op", "new_grad_entry", "residency_fellowship", "mid_level", "senior", "staff_plus"}


def candidate_context(cfg: Config) -> dict:
    t = cfg.timeline
    return {
        "work_authorization": cfg.candidate.work_authorization,
        "timeline": {
            "internship_or_coop_earliest_start": t.internship_earliest_start,
            "graduation_if_taking_an_internship": t.internship_graduation,
            "full_time_earliest_start": t.fulltime_earliest_start,
            "graduation_without_internship": t.fulltime_graduation,
        },
        "seeking_seniority": sorted(cfg.selected_seniority),
        "allowed_role_types": sorted(cfg.taxonomy.roles) if cfg.taxonomy else [],
    }


def build_prompt(job: Job, cfg: Config, profile: ProfileIndex) -> str:
    meta = {"company": job.company, "title": job.title, "location": job.location, "remote": job.remote,
            "employment_type": job.employment_type, "departments": job.departments}
    desc = job.description[: cfg.screen.description_max_chars]
    return "\n\n".join([
        "Candidate profile (JSON):\n" + profile.llm_view(),
        "Candidate context (JSON):\n" + json.dumps(candidate_context(cfg)),
        "<job_meta>\n" + json.dumps(meta, ensure_ascii=False) + "\n</job_meta>",
        untrusted("job_posting", desc or "(no description available; judge from the title only and say so)"),
        "Return the screening JSON for this posting.",
    ])


def _validate(cfg: Config):
    allowed = set(cfg.taxonomy.roles) | {"other"} if cfg.taxonomy else None

    def check(r: ScreenResult) -> list[str]:
        problems = []
        if allowed is not None:
            bad = [x for x in r.role_type if x not in allowed]
            if bad:
                problems.append(f"role_type has unknown keys {bad}; use only the allowed role list")
        if r.seniority and r.seniority not in SENIORITY_KEYS | {"unclear"}:
            problems.append(f"seniority '{r.seniority}' is not one of the allowed values")
        return problems

    return check


def screen_job(job: Job, cfg: Config, profile: ProfileIndex, gateway: LLMGateway) -> ScreenResult:
    return gateway.call(task=f"screen:{job.job_id}", system=load_prompt("screen"), prompt=build_prompt(job, cfg, profile),
                        output=ScreenResult, model=cfg.llm.screen_model, effort=cfg.llm.screen_effort,
                        validate=_validate(cfg))


def pick_variant(job: Job, cfg: Config, result: ScreenResult | None = None) -> str:
    roles = (result.role_type if result else []) + job.role_types
    for role in roles:
        if role in cfg.resume.variant_for_role:
            return cfg.resume.variant_for_role[role]
    return cfg.resume.default_variant


CITIZEN_FLAG = re.compile(r"citizen|u\.?s\.?[\s-]persons?\b|\bitar\b", re.I)
CPT_OPT_FLAG = re.compile(r"\b(cpt|opt|f-?1)\b", re.I)  # the screen is told to flag only explicit CPT/OPT exclusions
CLEARANCE_FLAG = re.compile(r"clearance", re.I)
# A flag counts only when it states the job's rule, not a remark about the candidate ("may need sponsorship later (candidate is
# F-1)", "candidate is not a US citizen"): it has to say who is required or excluded.
REQUIRED = re.compile(r"requir|\bonly\b|\bmust\b|restrict|\bitar\b|green\s+card|export", re.I)
EXCLUDED = re.compile(r"\bno\b|\bnot\s+(?:accepted|eligible|allowed|considered|supported)|ineligible|exclud|without|"
                      r"cannot|can't|won't|unable", re.I)


def blocks_f1(flag: str, cfg: Config) -> bool:
    """A screen flag that names a work-authorization dealbreaker (citizens or US persons only, no CPT/OPT, clearance)."""
    d = cfg.dealbreakers
    return bool((d.citizens_only and CITIZEN_FLAG.search(flag) and REQUIRED.search(flag))
                or (d.no_cpt_opt and CPT_OPT_FLAG.search(flag) and EXCLUDED.search(flag))
                or (d.security_clearance and CLEARANCE_FLAG.search(flag) and not CLEARANCE_WELCOME.search(flag)))


def decide(job: Job, result: ScreenResult, cfg: Config) -> Decision:
    """Skip, base or tailor, the same for every company. "tailor" means tailoring is wanted: the orchestrator tailors the
    highest fits first, up to screen.max_tailor_per_run, and gives the rest the base resume for now."""
    flags = list(result.flags) + [f"timing:{t}" for t in result.timing_flags]
    variant = pick_variant(job, cfg, result)

    # An unclear title is settled by the screen (SPEC.md, Role types).
    if "role_type:ambiguous" in job.flags and not (set(result.role_type) & cfg.selected_roles):
        return Decision(decision="skip", reason=f"role type {result.role_type} not selected", flags=flags)
    if result.fit_score < cfg.screen.skip_threshold:
        return Decision(decision="skip", reason=f"fit {result.fit_score} < {cfg.screen.skip_threshold}: {result.reason}", flags=flags)
    if result.seniority in SENIORITY_KEYS and result.seniority not in cfg.selected_seniority:
        return Decision(decision="skip", reason=f"seniority {result.seniority}: {result.reason}", flags=flags)
    if any(blocks_f1(f, cfg) for f in result.flags):
        return Decision(decision="skip", reason=f"dealbreaker from screen: {result.flags}", flags=flags)
    if result.base_resume_coverage >= cfg.screen.base_coverage_threshold and not cfg.screen.tailor_all:
        return Decision(decision="base", resume_type="base", variant=variant, reason=result.reason, flags=flags)
    return Decision(decision="tailor", resume_type="tailored", variant=variant, reason=result.reason, flags=flags)
