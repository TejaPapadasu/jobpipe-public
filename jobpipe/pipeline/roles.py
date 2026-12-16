"""Role-type and seniority matching from title synonyms in role_taxonomy.yaml (free, no LLM)."""

from __future__ import annotations

import re
from functools import lru_cache

from jobpipe.config import RoleTaxonomy

TECH_HINT = re.compile(r"engineer|developer|programmer|scientist|technical staff|\bmts\b|\bsde\b|\bswe\b|architect|"
                       r"researcher|analyst|devops|\bsre\b|technologist|quant", re.I)
# Titles from other disciplines. They match no software role unless the title also has a clear software signal.
NON_SOFTWARE = re.compile(
    r"mechanical|electrical|civil|chemical|manufactur|hardware|\brf\b|propulsion|\bstructur|thermal|materials|metallurg|"
    r"weld|machin(ist|ing)|\bcnc\b|\bedm\b|technician|facilit|construction|hvac|avionics|optic|photonic|analog|\bpcb\b|"
    r"\basic\b|\bfpga\b|\bic\b|silicon|power electronics|power systems|battery|process engineer|industrial|"
    r"quality engineer|supply chain|procurement|logistics|buyer|planner|sourcing|recruit|account(ant|ing)|counsel|"
    r"attorney|legal|marketing|sales|designer|\bdesign engineer\b|specialist|coordinator|analyst|technical writer|"
    r"\bwriter\b|operations (engineer|associate)|launch|mission|test engineer|integration engineer|reliability engineer|"
    r"data center|network engineer|windows engineer|linux engineer|trader|trading operations|security officer|"
    r"verification engineer|\bdft\b|signal integrity|\bsoc\b|power architect",  # chip roles (NVIDIA)
    re.I,
)
SOFTWARE_SIGNAL = re.compile(
    r"software|developer|full[- ]?stack|back[- ]?end|front[- ]?end|data engineer|machine learning|\bml\b|\bai\b|llm|"
    r"devops|\bsre\b|site reliability|production engineer|infrastructure engineer|platform engineer|distributed|"
    r"member of technical staff|\bmts\b|\bswe\b|\bsde\b|quant(itative)? (developer|engineer)|research engineer|"
    r"applied ai|forward deployed|cloud engineer|security engineer|data scientist|analytics engineer|inference|"
    r"performance engineer|compiler|kernel",
    re.I,
)
# Seniority words that appear inside other phrases and must not count, e.g. "Graduate Teaching Assistant".
_SENIORITY_ORDER = ["staff_plus", "senior", "internship", "co_op", "residency_fellowship", "new_grad_entry", "mid_level"]


def _norm(title: str) -> str:
    t = title.lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9+#./ -]+", " ", t)
    return f" {re.sub(r'[\s,/|-]+', ' ', t).strip()} "


@lru_cache(maxsize=64)
def _compile(phrases: tuple[str, ...]) -> re.Pattern:
    alts = []
    for p in phrases:
        p = p.strip().lower()
        if p.startswith("re:"):
            alts.append(p[3:])
        else:
            alts.append(r"(?<![a-z0-9])" + re.escape(_norm(p).strip()) + r"(?![a-z0-9+#])")
    return re.compile("|".join(alts) or r"(?!x)x")


_HEAD = re.compile(r"[,(|–—]|\s-\s|\s/\s")
_ENGINEERING_HEAD = re.compile(r"\b(engineer|developer)\b", re.I)


def other_discipline(title: str) -> bool:
    """Judged on the title's head ("Product Designer" in "Product Designer, Developer Platform")."""
    head = _HEAD.split(title)[0]
    if NON_SOFTWARE.search(head) and not SOFTWARE_SIGNAL.search(head):
        return True
    # "New Graduate Engineer, Mechanical": the discipline comes after the comma.
    return bool(NON_SOFTWARE.search(title)) and not SOFTWARE_SIGNAL.search(title)


def _roles_in(text: str, taxonomy: RoleTaxonomy) -> list[str]:
    t = _norm(text)
    return [role for role, phrases in taxonomy.roles.items() if phrases and _compile(tuple(phrases)).search(t)]


def match_roles(title: str, taxonomy: RoleTaxonomy) -> list[str]:
    if other_discipline(title):
        # "Network Engineer - ML Infrastructure": an engineering head whose specialty names a software role
        # type is kept, and the screen judges it. "Recruiter, Applied AI" or "Mechanical Engineer, AI Satellites"
        # still drop.
        head = _HEAD.split(title)[0]
        if _ENGINEERING_HEAD.search(head):
            return _roles_in(title[len(head):], taxonomy)
        return []
    return _roles_in(title, taxonomy)


def match_seniority(title: str, taxonomy: RoleTaxonomy) -> str | None:
    t = _norm(title)
    for level in _SENIORITY_ORDER:
        phrases = taxonomy.seniority.get(level)
        if phrases and _compile(tuple(phrases)).search(t):
            return level
    return None


def looks_technical(title: str) -> bool:
    return bool(TECH_HINT.search(title)) and not other_discipline(title)
