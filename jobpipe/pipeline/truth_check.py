"""Code-level guard against fabrication in tailored resumes (and answer drafts).

A tailoring plan passes only if:
- every record and bullet ID exists in profile.yaml, and each bullet belongs to its record;
- every number in a rephrased bullet appears in its source bullet;
- every technology named in a rephrased bullet appears in its source bullet or its record (title, tools or any of
  the record's bullets: "Evaluated the RAG system" may name RAG when another bullet of that project does);
- every acronym in a rephrased bullet appears, as a whole word, in its source bullet or record;
- every skill item is a profile skill (or made only of profile skills); every project tool is that record's tool;
- every award line names achievements, publications or certifications that exist.
Org, title and dates are never in the plan: code copies them from profile.yaml.
"""

from __future__ import annotations

import re
from functools import lru_cache
from importlib import resources

from jobpipe.models import TailorPlan
from jobpipe.profile_index import ProfileIndex, canon, skill_item_ok, split_atoms

_NUMBER = re.compile(r"(?<![A-Za-z0-9.@])(\d[\d,]*(?:\.\d+)?)\s*([kKmMbB]|[xX×](?![A-Za-z]))?(?![A-Za-z0-9])")
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{1,}[a-z]?s?\b")
ACRONYM_OK = {"API", "APIs", "US"}


@lru_cache(maxsize=1)
def base_lexicon() -> frozenset[str]:
    text = resources.files("jobpipe.data").joinpath("tech_lexicon.txt").read_text(encoding="utf-8")
    return frozenset(canon(l) for l in text.splitlines() if l.strip() and not l.startswith("#"))


def numbers(text: str) -> set[str]:
    out = set()
    for m in _NUMBER.finditer(text):
        value = m.group(1).replace(",", "").rstrip(".")
        suffix = (m.group(2) or "").lower()
        out.add(value + suffix)
    return out


def _term_pattern(term: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9+#])", re.I)


@lru_cache(maxsize=4096)
def _compiled(term: str) -> re.Pattern:
    return _term_pattern(term)


def tech_terms(text: str, lexicon: frozenset[str]) -> set[str]:
    return {t for t in lexicon if len(t) > 1 and _compiled(t).search(text)}


def lexicon_for(profile: ProfileIndex) -> frozenset[str]:
    """Base lexicon plus the profile's own named skills and tools (those written with a capital, digit or symbol)."""
    names = set()
    entries = sum(profile.skill_entries.values(), []) + [t for r in profile.records.values() for t in r.tools]
    for entry in entries:
        for atom in split_atoms(entry):
            if len(atom) > 1 and re.search(r"[A-Z0-9+#./]", atom):
                names.add(canon(atom))
    return base_lexicon() | frozenset(names)


def record_text(rec) -> str:
    """What a rephrased bullet may draw technologies and acronyms from, besides its source bullet: the record's
    title, org, tools and all of its bullets. Numbers still come only from the source bullet."""
    return " ".join([rec.title, rec.org] + list(rec.tools) + [b.text for b in rec.bullets])


def _names_word(acronym: str, haystack: str) -> bool:
    """The acronym (or its plural) appears as a whole word: "RAG" in "(RAG)", not inside "storage"."""
    stem = re.escape(acronym.lower().rstrip("s"))
    return re.search(rf"(?<![a-z0-9]){stem}s?(?![a-z0-9])", haystack) is not None


def check_bullet(new: str, source: str, record_text: str, record_atoms: set[str], lexicon: frozenset[str]) -> list[str]:
    problems = []
    extra_numbers = numbers(new) - numbers(source)
    if extra_numbers:
        problems.append(f"adds or changes numbers {sorted(extra_numbers)} not in the source bullet")
    allowed = tech_terms(source, lexicon) | tech_terms(record_text, lexicon) | record_atoms
    extra_tech = {t for t in tech_terms(new, lexicon) - allowed if not any(t in a or a in t for a in allowed if len(a) > 2)}
    if extra_tech:
        problems.append(f"mentions {sorted(extra_tech)}, which the source bullet and record do not")
    haystack = f"{source} {record_text}".lower()
    extra_acr = {a for a in _ACRONYM.findall(new) if a not in ACRONYM_OK and not _names_word(a, haystack)}
    if extra_acr:
        problems.append(f"introduces acronyms {sorted(extra_acr)} not in the source")
    return problems


def check_plan(plan: TailorPlan, profile: ProfileIndex) -> list[str]:
    lexicon = lexicon_for(profile)
    problems: list[str] = []
    for entries, kind in ((plan.experience, "experience"), (plan.projects, "project")):
        seen: set[str] = set()
        for entry in entries:
            rec = profile.records.get(entry.record_id)
            if rec is None or rec.kind != kind:
                problems.append(f"{kind} record_id {entry.record_id!r} does not exist in profile.yaml")
                continue
            if entry.record_id in seen:
                problems.append(f"{entry.record_id} appears twice")
            seen.add(entry.record_id)
            rec_atoms = profile.record_atoms(rec.id)
            rec_text = record_text(rec)
            if not entry.bullets:
                problems.append(f"{entry.record_id} has no bullets")
            used: set[str] = set()
            for b in entry.bullets:
                src = profile.bullets.get(b.source_id)
                if src is None or src.record_id != rec.id:
                    problems.append(f"bullet source_id {b.source_id!r} is not a bullet of {rec.id}")
                    continue
                if b.source_id in used:
                    problems.append(f"bullet {b.source_id} used twice")
                used.add(b.source_id)
                for p in check_bullet(b.text, src.text, rec_text, rec_atoms, lexicon):
                    problems.append(f"bullet {b.source_id}: {p}")
            for tool in entry.tools:
                pieces = {canon(a) for a in split_atoms(tool)}
                if not (pieces & rec_atoms) and canon(tool) not in rec_atoms:
                    problems.append(f"{rec.id}: tool {tool!r} is not one of this record's tools")
    for row in plan.skills:
        for item in row.items:
            if not skill_item_ok(item, profile.atoms):
                problems.append(f"skill {item!r} is not in profile.yaml")
    for line in plan.awards:
        for rid in line:
            rec = profile.records.get(rid)
            if rec is None or rec.kind not in ("achievement", "publication", "certification"):
                problems.append(f"award {rid!r} is not an achievement, publication or certification in profile.yaml")
    return problems


def check_free_text(text: str, profile: ProfileIndex, approved: str = "") -> list[str]:
    """For answer drafts: numbers and technologies must appear somewhere in profile.yaml.

    `approved` holds other facts Claude was given and may repeat, such as the job title.
    """
    corpus = profile.all_text() + " " + " ".join(sum(profile.skill_entries.values(), []))
    problems = []
    extra_numbers = numbers(text) - numbers(corpus) - numbers(approved)
    if extra_numbers:
        problems.append(f"uses numbers {sorted(extra_numbers)} that are not in profile.yaml")
    lexicon = lexicon_for(profile)
    extra = tech_terms(text, lexicon) - tech_terms(corpus, lexicon) - profile.atoms
    if extra:
        problems.append(f"mentions {sorted(extra)}, which profile.yaml does not")
    return problems
