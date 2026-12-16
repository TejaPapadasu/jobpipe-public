"""Tailoring (Opus): Claude returns an ID-referenced plan; truth_check validates it; code assembles the resume.

Base resumes go through the same step once per profile version: each variant is tailored to its role family
(`target` in resume_variants.yaml), so a base resume is as strong as a tailored one for that kind of role.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from jobpipe.config import Config
from jobpipe.llm.gateway import LLMAuthError, LLMGateway, load_prompt, untrusted
from jobpipe.log import get_logger
from jobpipe.models import Job, ScreenResult, TailorPlan
from jobpipe.pipeline.normalize import finalize
from jobpipe.pipeline.render import (LONG_MIN, MAX_LONG, ONE_LINE, TWO_LINES, Entry, ResumeContent, load_variants,
                                     one_line_versions, reserve_bullets, variant_content)
from jobpipe.pipeline.truth_check import check_plan
from jobpipe.profile_index import ProfileIndex

log = get_logger(__name__)


def content_to_plan_json(content: ResumeContent) -> dict:
    def entries(items: list[Entry]) -> list[dict]:
        return [{"record_id": e.record_id, "tools": e.tools, "bullets": [{"source_id": b, "text": t} for b, t in e.bullets]}
                for e in items]

    return {"experience": entries(content.experience), "projects": entries(content.projects),
            "skills": [{"label": label, "items": items} for label, items in content.skills], "awards": content.awards}


def build_prompt(job: Job, cfg: Config, profile: ProfileIndex, screen: ScreenResult | None, base: ResumeContent) -> str:
    focus = {}
    if screen:
        focus = {"must_haves": screen.must_haves, "matched": screen.matched, "missing": screen.missing}
    meta = {"company": job.company, "title": job.title, "location": job.location}
    return "\n\n".join([
        "Candidate profile (JSON, with bullet IDs):\n" + profile.llm_view(),
        f"Starting point: the candidate's '{base.variant}' base resume as a plan (JSON). Improve it for this job:\n"
        + json.dumps(content_to_plan_json(base), ensure_ascii=False),
        "Screening notes (JSON):\n" + json.dumps(focus, ensure_ascii=False),
        "<job_meta>\n" + json.dumps(meta, ensure_ascii=False) + "\n</job_meta>",
        untrusted("job_posting", job.description[: cfg.screen.description_max_chars]),
        "Return the tailoring plan JSON.",
    ])


def check_lengths(plan: TailorPlan) -> list[str]:
    """Bullets are one line, except at most MAX_LONG that may run two lines."""
    bullets = [b for e in plan.experience + plan.projects for b in e.bullets]
    problems = [f"bullet {b.source_id}: {len(b.text)} characters; the limit is {TWO_LINES} (two lines)"
                for b in bullets if len(b.text) > TWO_LINES]
    problems += [f"bullet {b.source_id}: {len(b.text)} characters spills a word or two onto a second line; shorten it "
                 f"to one line ({ONE_LINE} characters at most). A two-line bullet needs at least {LONG_MIN}."
                 for b in bullets if ONE_LINE < len(b.text) < LONG_MIN]
    long = [b for b in bullets if len(b.text) > ONE_LINE]
    if len(long) > MAX_LONG:
        problems.append(f"{len(long)} bullets are over {ONE_LINE} characters; at most {MAX_LONG} may run two lines. "
                        f"Shorten the others to one line: {[b.source_id for b in long]}")
    return problems


def plan_to_content(plan: TailorPlan) -> ResumeContent:
    def entries(items) -> list[Entry]:
        return [Entry(e.record_id, [(b.source_id, b.text) for b in e.bullets], list(e.tools)) for e in items]

    return ResumeContent(experience=entries(plan.experience), projects=entries(plan.projects),
                         skills=[(r.label, list(r.items)) for r in plan.skills], awards=[list(a) for a in plan.awards])


def finish(plan: TailorPlan, cfg: Config, profile: ProfileIndex, label: str, emphasis: list[str],
           condensed: dict[str, dict] | None = None) -> ResumeContent:
    content = plan_to_content(plan)
    content.one_line = one_line_versions(content.bullet_ids(), profile, condensed)  # used when a bullet spills
    content.variant = label
    content.show_gpa = cfg.resume.show_gpa
    content.emphasis = emphasis  # technologies listed first in project stacks
    content.reserve = reserve_bullets(content, profile, condensed, plan.extra)  # fills leftover space on the page
    # Projects without explicit tools fall back to the record's first tools.
    for e in content.projects:
        if not e.tools:
            e.tools = profile.records[e.record_id].tools[:6]
    return content


def tailor(job: Job, cfg: Config, profile: ProfileIndex, gateway: LLMGateway, screen: ScreenResult | None,
           variant: str, condensed: dict[str, dict] | None = None, task: str | None = None) -> tuple[ResumeContent, TailorPlan]:
    """Returns the tailored content. Raises LLMError if no plan passes truth_check after one retry."""
    base = variant_content(variant, cfg, profile, condensed)
    plan = gateway.call(task=task or f"tailor:{job.job_id}", system=load_prompt("tailor"),
                        prompt=build_prompt(job, cfg, profile, screen, base), output=TailorPlan,
                        model=cfg.llm.tailor_model, effort=cfg.llm.tailor_effort, retries=1,
                        validate=lambda p: check_plan(p, profile) + check_lengths(p))
    emphasis = list(dict.fromkeys(screen.must_haves + screen.matched)) if screen else []
    return finish(plan, cfg, profile, f"tailored:{variant}", emphasis, condensed), plan


def base_plan_key(cfg: Config, profile: ProfileIndex, variant: str, condensed: dict[str, dict] | None) -> str:
    """Changes whenever the polished base plan for a variant has to be made again."""
    h = hashlib.sha256()
    for part in (profile.version, repr(sorted((condensed or {}).items())), load_prompt("tailor"), cfg.llm.tailor_model,
                 variant, cfg.path(cfg.resume.variants_file).read_text(encoding="utf-8")):
        h.update(part.encode())
    return h.hexdigest()[:12]


def base_content(variant: str, cfg: Config, profile: ProfileIndex, gateway: LLMGateway | None, state: Any,
                 condensed: dict[str, dict] | None = None) -> tuple[ResumeContent, str]:
    """The variant's base resume, tailored by Opus to its role family once per profile version and cached in state.
    Returns (content, tag): the tag is the plan key, or "hand" for the hand-picked variant (no `target`, no
    gateway, or the plan failed; tried again on the next build)."""
    v = load_variants(cfg).get(variant) or {}
    hand = variant_content(variant, cfg, profile, condensed)
    if not v.get("target"):
        return hand, "hand"
    key = base_plan_key(cfg, profile, variant, condensed)
    emphasis = list(v.get("focus") or [])
    cached = state.get(f"base_plan:{variant}") if state is not None else None
    if cached and cached.get("key") == key:
        return finish(TailorPlan.model_validate(cached["plan"]), cfg, profile, variant, emphasis, condensed), key
    if gateway is None:
        return hand, "hand"
    family = finalize(Job(source="base", company="Role family", title=f"{variant} roles", url=f"https://base.invalid/{variant}",
                          description=v["target"]))
    try:
        _, plan = tailor(family, cfg, profile, gateway, None, variant, condensed, task=f"base:{variant}")
    except LLMAuthError:
        raise
    except Exception as e:
        log.warning("base %s: role-family tailoring failed, using the hand-picked variant: %s", variant, e)
        return hand, "hand"
    if state is not None:
        state.set(f"base_plan:{variant}", {"key": key, "plan": plan.model_dump()})
    return finish(plan, cfg, profile, variant, emphasis, condensed), key
