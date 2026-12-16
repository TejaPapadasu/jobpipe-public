"""Index profile.yaml for screening, tailoring and truth checks, without editing the file.

- Bullet IDs are derived as `<record-id>#<hash of the bullet text>`: the same text always gets the same ID,
  and edited text gets a new one.
- Skill atoms split composite entries such as "AWS (EC2, ALB, S3)" into single skills.
- The view sent to Claude leaves out phone, email and origin.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from jobpipe.config import Config
from jobpipe.log import get_logger

log = get_logger(__name__)

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
LLM_HIDDEN_IDENTITY = {"phone", "email", "origin", "location"}

# Common spellings that mean the same skill. Keys and values are compared case-insensitively.
ALIASES = {
    "k8s": "kubernetes",
    "js": "javascript",
    "ts": "typescript",
    "postgres": "postgresql",
    "golang": "go",
    "sklearn": "scikit-learn",
    "scikit learn": "scikit-learn",
    "torch": "pytorch",
    "node": "node.js",
    "nodejs": "node.js",
    "reactjs": "react",
    "react.js": "react",
    "amazon web services": "aws",
    "chroma db": "chromadb",
    "chroma": "chromadb",
    "c plus plus": "c++",
    "cpp": "c++",
    "llm": "llms",
    "large language models": "llms",
    "retrieval-augmented generation": "rag",
    "retrieval augmented generation": "rag",
    "rest": "rest apis",
    "restful apis": "rest apis",
    "rest api": "rest apis",
    "unix": "linux/unix",
    "linux": "linux/unix",
    "websockets": "websocket",
    "mongo": "mongodb",
    "gpt4o": "gpt-4o",
    "ci/cd": "ci/cd",
}


def canon(term: str) -> str:
    t = re.sub(r"\s+", " ", term.strip().lower())
    return ALIASES.get(t, t)


def bullet_id(record_id: str, text: str) -> str:
    return f"{record_id}#{hashlib.sha1(text.strip().encode()).hexdigest()[:6]}"


def split_atoms(entry: str) -> list[str]:
    """Split a composite skill entry into single skills.

    'AWS (EC2, ALB, IoT Core)' -> AWS (EC2, ALB, IoT Core), AWS, EC2, ALB, IoT Core
    'Role-Based Access Control (RBAC) / authentication' -> ..., RBAC, Role-Based Access Control, authentication
    """
    entry = re.sub(r"\s+#.*$", "", str(entry)).strip()
    if not entry:
        return []
    atoms = [entry]
    for inner in re.findall(r"\(([^()]*)\)", entry):
        atoms += [p.strip() for p in re.split(r",|;", inner) if p.strip() and not re.match(r"^(e\.g\.|etc)", p.strip())]
    outer = re.sub(r"\s*\([^()]*\)", "", entry).strip()
    if outer and outer != entry:
        atoms.append(outer)
    if "/" in outer and not outer.upper().startswith("CI/CD"):
        atoms += [p.strip() for p in outer.split("/") if p.strip()]
    return atoms


def skill_item_ok(item: str, atoms: set[str]) -> bool:
    """A resume skill item is fine if it is a profile skill, or every piece of it is ('LLMs & RAG', 'AWS (EC2, S3)')."""
    if canon(item) in atoms:
        return True
    parts: list[str] = []
    for inner in re.findall(r"\(([^()]*)\)", item):
        parts += re.split(r",|;", inner)
    outer = re.sub(r"\s*\([^()]*\)", "", item).strip()
    if outer and canon(outer) not in atoms:
        parts += re.split(r"\s*/\s*|\s+&\s+|\s+and\s+", outer)
    parts = [p.strip() for p in parts if p.strip()]
    return bool(parts) and all(canon(p) in atoms for p in parts)


def fmt_date(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if s.lower() == "present":
        return "Present"
    m = re.fullmatch(r"(\d{4})-(\d{2})", s)
    if m:
        return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
    m = re.fullmatch(r"(\d{4})-(Spring|Summer|Fall|Autumn|Winter)", s, re.I)
    if m:
        return f"{m.group(2).capitalize()} {m.group(1)}"
    return s


def date_range(start: Any, end: Any) -> str:
    a, b = fmt_date(start), fmt_date(end)
    return f"{a} -- {b}" if a and b else a or b


@dataclass
class Bullet:
    id: str
    record_id: str
    text: str
    index: int


@dataclass
class Record:
    id: str
    kind: str  # experience | project | education | publication | achievement | certification | extracurricular
    title: str
    org: str = ""
    dates: str = ""
    location: str = ""
    tools: list[str] = field(default_factory=list)
    bullets: list[Bullet] = field(default_factory=list)
    detail: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class ProfileIndex:
    path: Path
    version: str
    data: dict
    records: dict[str, Record]
    bullets: dict[str, Bullet]
    skill_entries: dict[str, list[str]]  # section -> display strings as written
    atoms: set[str]  # canonical lowercase single skills (skills section + every record's tools)

    @property
    def identity(self) -> dict:
        return self.data.get("identity", {}) or {}

    @property
    def full_name(self) -> str:
        return str(self.identity.get("full_name") or "Candidate")

    def by_kind(self, kind: str) -> list[Record]:
        return [r for r in self.records.values() if r.kind == kind]

    def record_atoms(self, record_id: str) -> set[str]:
        rec = self.records[record_id]
        out: set[str] = set()
        for t in rec.tools:
            out |= {canon(a) for a in split_atoms(t)}
        return out

    def all_text(self) -> str:
        parts = []
        for r in self.records.values():
            parts += [r.title, r.org, r.detail] + [b.text for b in r.bullets]
        return "\n".join(parts)

    def llm_view(self) -> str:
        """Compact JSON of the profile for prompts: bullet IDs included, contact details and origin excluded."""
        ident = {k: v for k, v in self.identity.items() if k not in LLM_HIDDEN_IDENTITY and v != "TBD"}
        if isinstance(ident.get("links"), dict):
            ident["links"] = {k: v for k, v in ident["links"].items() if v and v != "TBD"}
        about = self.data.get("about", {}) or {}
        view: dict[str, Any] = {"identity": ident, "about": {"summary": about.get("summary", "")}}
        for kind in ("experience", "project", "education", "publication", "achievement", "certification", "extracurricular"):
            items = []
            for r in self.by_kind(kind):
                item: dict[str, Any] = {"id": r.id, "title": r.title}
                if r.org:
                    item["org"] = r.org
                if r.dates:
                    item["dates"] = r.dates
                if r.tools:
                    item["tools"] = r.tools
                if r.detail:
                    item["detail"] = r.detail
                if r.bullets:
                    item["bullets"] = [{"id": b.id, "text": b.text} for b in r.bullets]
                if kind == "education":
                    cw = [c.get("name") for c in r.raw.get("coursework", []) or [] if c.get("category") == "CS"]
                    if cw:
                        item["cs_coursework"] = cw
                    if r.raw.get("gpa"):
                        item["gpa"] = r.raw["gpa"]
                items.append(item)
            view[kind] = items
        view["skills"] = self.skill_entries
        return json.dumps(view, ensure_ascii=False, separators=(",", ":"))


def resolve_profile_path(cfg: Config) -> Path:
    """The one profile: `profile.path` in config.yaml, kept out of git. In CI the workflow writes the PROFILE_YAML
    secret to a temporary file and points JOBPIPE_PROFILE at it."""
    path = Path(os.environ["JOBPIPE_PROFILE"]) if os.environ.get("JOBPIPE_PROFILE") else cfg.path(cfg.profile.path)
    if not path.exists():
        raise FileNotFoundError(f"profile.yaml not found at {path}")
    return path


def load_profile(cfg: Config | None = None, path: Path | None = None) -> ProfileIndex:
    if path is None:
        assert cfg is not None
        path = resolve_profile_path(cfg)
    raw_bytes = Path(path).read_bytes()
    data = yaml.safe_load(raw_bytes) or {}
    return build_index(data, Path(path), hashlib.sha256(raw_bytes).hexdigest()[:12])


def _bullets(record_id: str, items: Any) -> list[Bullet]:
    out = []
    for i, text in enumerate(items or []):
        text = str(text).strip()
        if text:
            out.append(Bullet(bullet_id(record_id, text), record_id, text, i))
    return out


def build_index(data: dict, path: Path, version: str) -> ProfileIndex:
    records: dict[str, Record] = {}

    def add(rec: Record) -> None:
        if rec.id in records:
            raise ValueError(f"profile.yaml: duplicate id {rec.id!r}")
        records[rec.id] = rec

    for e in data.get("experience", []) or []:
        add(Record(e["id"], "experience", e.get("title", ""), e.get("org", ""), date_range(e.get("start"), e.get("end")),
                   e.get("location", ""), [str(t) for t in e.get("tools", []) or []], _bullets(e["id"], e.get("bullets")), raw=e))
    for p in data.get("projects", []) or []:
        add(Record(p["id"], "project", p.get("title", ""), p.get("org", ""), fmt_date(p.get("date")), "",
                   [str(t) for t in p.get("tools", []) or []], _bullets(p["id"], p.get("bullets")), raw=p))
    for ed in data.get("education", []) or []:
        add(Record(ed["id"], "education", ed.get("degree", ""), ed.get("institution", ""),
                   date_range(ed.get("start"), ed.get("end")), ed.get("location", ""), raw=ed))
    for pub in data.get("publications", []) or []:
        add(Record(pub["id"], "publication", pub.get("title", ""), pub.get("venue", ""), str(pub.get("year", "")),
                   detail=str(pub.get("status", "")), raw=pub))
    for a in data.get("achievements", []) or []:
        add(Record(a["id"], "achievement", a.get("title", ""), dates=str(a.get("year", "") or ""),
                   tools=[str(t) for t in a.get("tools", []) or []], detail=str(a.get("detail", "")).strip(), raw=a))
    for c in data.get("certifications", []) or []:
        add(Record(c["id"], "certification", c.get("title", ""), c.get("platform", ""), raw=c))
    for x in data.get("extracurricular", []) or []:
        add(Record(x["id"], "extracurricular", x.get("title", ""), x.get("org", ""), date_range(x.get("start"), x.get("end")),
                   bullets=_bullets(x["id"], x.get("bullets")), raw=x))

    skill_entries: dict[str, list[str]] = {}
    atoms: set[str] = set()
    for section, items in (data.get("skills", {}) or {}).items():
        skill_entries[section] = [str(i) for i in items or []]
        for item in items or []:
            atoms |= {canon(a) for a in split_atoms(str(item))}
    for rec in records.values():
        for t in rec.tools:
            atoms |= {canon(a) for a in split_atoms(t)}

    bullets = {b.id: b for r in records.values() for b in r.bullets}
    return ProfileIndex(path, version, data, records, bullets, skill_entries, atoms)
