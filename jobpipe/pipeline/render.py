"""Render resumes in the house style (ReferenceResumeStyle/teja/TejaResume.tex) and compile them with tectonic,
one page enforced in code.

Contact details, education, org names, titles and dates are copied verbatim from profile.yaml. Only the
selection, order and (for tailored resumes) checked rephrasing of bullets vary.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Callable

import yaml

from jobpipe.config import Config
from jobpipe.log import get_logger
from jobpipe.profile_index import ProfileIndex, Record, canon, split_atoms

log = get_logger(__name__)

_SPECIAL = {
    "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
    "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
}
_UNICODE = {
    "→": r"$\rightarrow$", "←": r"$\leftarrow$", "↔": r"$\leftrightarrow$", "⇒": r"$\Rightarrow$",
    "—": "---", "–": "--", "“": "``", "”": "''", "‘": "`", "’": "'", "•": r"\textbullet{}",
    "≥": r"$\geq$", "≤": r"$\leq$", "×": r"$\times$", "…": r"\ldots{}", "\u00a0": "~", "≈": r"$\approx$",
    "°": r"\textdegree{}", "™": r"\texttrademark{}", "®": r"\textregistered{}", "é": r"\'e", "è": r"\`e",
}


def tex_escape(text: str) -> str:
    out = []
    quote_open = True
    for ch in str(text):
        if ch in _SPECIAL:
            out.append(_SPECIAL[ch])
        elif ch in _UNICODE:
            out.append(_UNICODE[ch])
        elif ch == '"':
            out.append("``" if quote_open else "''")
            quote_open = not quote_open
        elif ord(ch) < 128:
            out.append(ch)
        else:
            out.append("")  # drop glyphs Charter may not have rather than break the build
    return "".join(out)


# Bullet layout: one line holds about 113 characters in the house style (108-120 by measurement), so one-line
# bullets stop at 105. At most MAX_LONG bullets per resume may run two lines (210 characters), for the work that
# needs context. A two-line bullet must fill most of its second line (LONG_MIN): one that spills only a word or two
# is shortened instead.
ONE_LINE = 105
TWO_LINES = 210
LONG_MIN = 150
MAX_LONG = 3
SPILL = 0.35  # a rendered second line shorter than this share of the line is a stray word or two


@dataclass
class Entry:
    record_id: str
    bullets: list[tuple[str, str]]  # (bullet source id, text)
    tools: list[str] = field(default_factory=list)


@dataclass
class ResumeContent:
    experience: list[Entry]
    projects: list[Entry]
    skills: list[tuple[str, list[str]]]
    awards: list[list[str]]
    variant: str = "tailored"
    emphasis: list[str] = field(default_factory=list)  # technologies the job asks for; first in project stacks
    show_gpa: bool = False
    one_line: dict[str, str] = field(default_factory=dict)  # bullet id -> its checked one-line version
    reserve: list[tuple[str, str, str]] = field(default_factory=list)  # (record id, bullet id, one-line text): fills spare room

    def bullet_count(self) -> int:
        return sum(len(e.bullets) for e in self.experience + self.projects)

    def bullet_ids(self) -> list[str]:
        return [b for e in self.experience + self.projects for b, _ in e.bullets]


# ---------------------------------------------------------------------------------------------
# Base variants
# ---------------------------------------------------------------------------------------------
def load_variants(cfg: Config) -> dict[str, dict]:
    data = yaml.safe_load(cfg.path(cfg.resume.variants_file).read_text(encoding="utf-8")) or {}
    return data.get("variants", {})


def bullet_text(text: str, bid: str, long: bool, condensed: dict[str, dict] | None) -> str:
    """The source text if it fits the bullet's lines, else its condensed version (or the source as a last resort).
    A two-line slot needs at least LONG_MIN characters; a shorter long bullet uses its one-line version."""
    if long and ONE_LINE < len(text) < LONG_MIN:
        long = False
    if len(text) <= (TWO_LINES if long else ONE_LINE):
        return text
    versions = (condensed or {}).get(bid) or {}
    return versions.get("long" if long else "short") or (versions.get("short") if long else None) or text


def one_line_versions(bids: list[str], profile: ProfileIndex, condensed: dict[str, dict] | None) -> dict[str, str]:
    """Each bullet's one-line text: the source when it fits, else its checked short version."""
    out = {}
    for bid in bids:
        src = profile.bullets.get(bid)
        short = src.text if src and len(src.text) <= ONE_LINE else ((condensed or {}).get(bid) or {}).get("short")
        if short:
            out[bid] = short
    return out


def reserve_bullets(content: ResumeContent, profile: ProfileIndex, condensed: dict[str, dict] | None,
                    preferred: list[str] | None = None) -> list[tuple[str, str, str]]:
    """Profile bullets of the entries already on the page that the resume doesn't use yet, in their one-line versions:
    what fills leftover space. The plan's own ranking (`preferred`) comes first; the rest follow one entry at a time
    in page order. A tailored bullet uses its source's ID, so a fact already shown is never added again."""
    used = set(content.bullet_ids())
    shown = {e.record_id for e in content.experience + content.projects}
    first = []
    for bid in preferred or []:
        src = profile.bullets.get(bid)
        text = one_line_versions([bid], profile, condensed).get(bid) if src and src.record_id in shown and bid not in used else None
        if text:
            first.append((src.record_id, bid, text))
            used.add(bid)
    queues = []
    for e in content.experience + content.projects:
        rec = profile.records.get(e.record_id)
        lines = one_line_versions([b.id for b in rec.bullets if b.id not in used], profile, condensed) if rec else {}
        queues.append([(e.record_id, bid, text) for bid, text in lines.items()])
    out = first
    while any(queues):
        out += [q.pop(0) for q in queues if q]
    return out


def variant_content(name: str, cfg: Config, profile: ProfileIndex, condensed: dict[str, dict] | None = None) -> ResumeContent:
    """A base variant. Bullets listed under an entry's `long` may run two lines (at most MAX_LONG per resume);
    every other bullet uses its one-line version from `condensed`."""
    variants = load_variants(cfg)
    if name not in variants:
        raise KeyError(f"resume variant {name!r} not in {cfg.resume.variants_file}")
    v = variants[name]
    long_left = MAX_LONG

    def entries(items: list[dict], kind: str) -> list[Entry]:
        nonlocal long_left
        out = []
        for item in items or []:
            rec = profile.records.get(item["id"])
            if rec is None or rec.kind != kind:
                log.warning("variant %s: %s %r is not in profile.yaml; skipped", name, kind, item["id"])
                continue
            idx = item.get("bullets")
            idx = list(idx if idx is not None else range(len(rec.bullets)))
            bullets = []
            for i in idx:
                if i >= len(rec.bullets):
                    continue
                b = rec.bullets[i]
                long = i in (item.get("long") or []) and long_left > 0
                long_left -= long
                bullets.append((b.id, bullet_text(b.text, b.id, long, condensed)))
            out.append(Entry(rec.id, bullets, list(item.get("tools") or rec.tools[:6])))
        return out

    content = ResumeContent(
        experience=entries(v.get("experience"), "experience"),
        projects=entries(v.get("projects"), "project"),
        skills=[(row["label"], list(row["items"])) for row in v.get("skills", [])],
        awards=[list(line) for line in v.get("awards", [])],
        variant=name,
        show_gpa=cfg.resume.show_gpa,
    )
    content.one_line = one_line_versions(content.bullet_ids(), profile, condensed)
    content.reserve = reserve_bullets(content, profile, condensed)
    return content


# ---------------------------------------------------------------------------------------------
# LaTeX body
# ---------------------------------------------------------------------------------------------
def _known(value) -> bool:
    return bool(value) and str(value).strip().upper() != "TBD"


def _where(rec: Record) -> str:
    """An entry's place: its `city` from profile.yaml ("Boston, MA") when it has one, else its location ("Remote")."""
    city = rec.raw.get("city")
    return str(city) if _known(city) else rec.location


def header(profile: ProfileIndex) -> str:
    """The house style's header: the name in small caps, then email, phone, city, LinkedIn and GitHub.
    Every resume shows the candidate's city, identity.location in profile.yaml."""
    ident = profile.identity
    if not _known(ident.get("location")):
        raise RenderError("profile.yaml has no identity.location: every resume shows the candidate's city")
    links = ident.get("links") or {}
    parts = []
    if _known(ident.get("email")):
        e = str(ident["email"])
        parts.append(rf"\href{{mailto:{e}}}{{{tex_escape(e)}}}")
    if _known(ident.get("phone")):
        parts.append(tex_escape(ident["phone"]))
    parts.append(tex_escape(ident["location"]))
    for key, label in (("linkedin", "LinkedIn"), ("github", "GitHub"), ("portfolio", "Portfolio")):
        if _known(links.get(key)):
            parts.append(rf"\href{{{links[key]}}}{{{label}}}")
    return ("\\begin{center}\n"
            rf"  {{\Huge \scshape {tex_escape(profile.full_name)}}} \\ \vspace{{2pt}}" "\n  "
            + " $|$\n  ".join(parts) + "\n\\end{center}")


_SKILL_GROUPS_SKIPPED = re.compile(r"concept", re.I)


def _bullet(text: str) -> str:
    return tex_escape(text.rstrip().rstrip("."))  # no end periods, and no bold: project headings show the stack


def _items(bullets: list[tuple[str, str]]) -> list[str]:
    if not bullets:
        return []
    return [r"\begin{itemize}"] + [f"  \\jpitem{{{_bullet(t)}}}" for _, t in bullets] + [r"\end{itemize}"]


HEADING_CHARS = 100  # a project heading (name | stack) stays on one line


LINK_LABEL = "GitHub"  # a project's repo, at the right of its heading line (Teja, 2026-12-16)


def _stack(title: str, tools: list[str], emphasis: list[str], room: int = HEADING_CHARS) -> str:
    """The project heading's stack: the job's technologies first, then as many as fit on the line."""
    wanted = {canon(t) for t in emphasis}
    ordered = sorted(dict.fromkeys(tools), key=lambda t: not ({canon(a) for a in split_atoms(t)} & wanted or canon(t) in wanted))
    kept: list[str] = []
    for t in ordered:
        if len(title) + 3 + len(", ".join(kept + [t])) <= room:
            kept.append(t)
    return tex_escape(", ".join(kept))


def project_link(rec: Record) -> str:
    """The project's GitHub repo from profile.yaml, as a link for the right of its heading; "" when unknown (TBD)."""
    url = ((rec.raw or {}).get("links") or {}).get("github")
    if not _known(url):
        return ""
    safe = str(url).strip().replace("%", r"\%").replace("#", r"\#")
    return rf"\href{{{safe}}}{{{LINK_LABEL}}}"


def _award_item(rid: str, profile: ProfileIndex) -> tuple[str, str] | None:
    """(bold label, text) for one achievement, certification or publication."""
    rec = profile.records.get(rid)
    if rec is None:
        return None
    if rec.kind == "publication":
        status = f" ({rec.detail})" if rec.detail else ""
        return "Publication", f"``{tex_escape(rec.title)},'' {tex_escape(rec.org)}{tex_escape(status)}"
    if rec.kind == "achievement":
        name, _, rest = rec.title.partition(" — ")
        return tex_escape(name.strip()), tex_escape(rest.strip() or rec.detail.split(".")[0])
    if rec.kind == "certification":
        return "Certification", f"{tex_escape(rec.title)} ({tex_escape(rec.org)})"
    return None


def _publications_item(pubs: list[Record]) -> tuple[str, str]:
    """Several publications share one line to save space: one status label, then title and venue for each."""
    statuses = {p.detail for p in pubs}
    shared = len(statuses) == 1 and pubs[0].detail
    label = f"Publications ({tex_escape(pubs[0].detail.lower())})" if shared else "Publications"
    parts = []
    for p in pubs:
        venue = re.sub(r"\s+Conference\b", "", p.org)  # "IEEE AIIoT Conference 2026" -> "IEEE AIIoT 2026"
        status = "" if shared or not p.detail else f" ({tex_escape(p.detail)})"
        parts.append(f"``{tex_escape(p.title)},'' {tex_escape(venue)}{status}")
    return label, "; ".join(parts)


def strong_gpa(gpa: object) -> bool:
    """Shown only when strong: at least 85% of its scale (3.4/4, 8.5/10)."""
    m = re.fullmatch(r"\s*([\d.]+)\s*/\s*([\d.]+)\s*", str(gpa or ""))
    return bool(m) and float(m.group(2)) > 0 and float(m.group(1)) / float(m.group(2)) >= 0.85


SKILL_ROW_CHARS = 100  # a skills row other than Languages stays on one line (the bold label is wider)


def skill_rows(content: ResumeContent) -> list[tuple[str, list[str]]]:
    """At most 3 rows. Languages stays whole. Other rows keep the plan's order (most relevant first) and stop at one
    line; empty rows and concept rows go."""
    rows = []
    for label, items in content.skills:
        if _SKILL_GROUPS_SKIPPED.search(label):
            continue
        if not re.search(r"language", label, re.I):
            kept, width = [], len(label) + 2
            for i in dict.fromkeys(items):
                if width + len(i) + 2 <= SKILL_ROW_CHARS:
                    kept.append(i)
                    width += len(i) + 2
            items = kept
        if items:
            rows.append((label, items))
    return rows[:3]


def render_body(content: ResumeContent, profile: ProfileIndex) -> str:
    """The layout in docs/RESUME_STYLE.md: Education, Technical Skills, Experience, Projects, Awards & Publications,
    using the house style's \\entry, \\project and \\skillrow commands."""
    out = [r"\begin{document}", "", header(profile), "", r"\section{Education}"]
    for i, rec in enumerate(profile.by_kind("education")):
        if i:
            out += ["", r"\vspace{3pt}"]  # a paragraph break and a little space: otherwise the schools run together
        degree = tex_escape(rec.title)
        if content.show_gpa and strong_gpa(rec.raw.get("gpa")):
            degree += f", GPA {tex_escape(rec.raw['gpa'])}"
        where = tex_escape(_where(rec))
        out += [rf"\entry{{{tex_escape(rec.org)}}}{{{where}}}", rf"      {{{degree}}}{{{tex_escape(rec.dates)}}}"]
    out.append(r"\vspace{1pt}")
    skills = skill_rows(content)
    if skills:
        out += ["", r"\section{Technical Skills}", r"\begin{itemize}[leftmargin=0in, label={}, itemsep=0pt, topsep=1pt]"]
        out += [rf"  \skillrow{{{tex_escape(label)}}}{{{tex_escape(', '.join(items))}}}" for label, items in skills]
        out.append(r"\end{itemize}")
    if content.experience:
        out += ["", r"\section{Experience}"]
        for i, e in enumerate(content.experience):
            rec: Record = profile.records[e.record_id]
            where = tex_escape(_where(rec))
            out += ([""] if i else []) + [rf"\entry{{{tex_escape(rec.org)}}}{{{tex_escape(rec.dates)}}}",
                                          rf"      {{{tex_escape(rec.title)}}}{{{where}}}"] + _items(e.bullets)
    if content.projects:
        out += ["", r"\section{Projects}"]
        for e in content.projects:
            rec = profile.records[e.record_id]
            link = project_link(rec)
            room = HEADING_CHARS - (len(LINK_LABEL) + 3 if link else 0)  # the link takes part of the line
            stack = _stack(rec.title, list(e.tools) or rec.tools, content.emphasis, room)
            out += ["", rf"\project{{{tex_escape(rec.title)}}}{{{stack}}}{{{link}}}"] + _items(e.bullets)
    # Every publication is always listed, in profile order; award lines hold achievements and certifications only.
    pubs = profile.by_kind("publication")
    rows: list[tuple[str, str]] = []
    for line in content.awards:
        items = [x for x in (_award_item(r, profile) for r in line if r not in {p.id for p in pubs}) if x]
        if items:
            rows.append((items[0][0], "; ".join([items[0][1]] + [rf"\textbf{{{l}:}} {t}" for l, t in items[1:]])))
    if len(pubs) == 1:
        rows.append(_award_item(pubs[0].id, profile))  # type: ignore[arg-type]
    elif pubs:
        rows.append(_publications_item(pubs))
    if rows:
        out += ["", r"\section{Awards \& Publications}", r"\begin{itemize}"]
        out += [rf"  \item \textbf{{{label}:}} {text}" for label, text in rows] + [r"\end{itemize}"]
    out += ["", r"\end{document}", ""]
    return "\n".join(out)


def preamble() -> str:
    return resources.files("jobpipe.templates").joinpath("preamble.tex").read_text(encoding="utf-8")


def render_tex(content: ResumeContent, profile: ProfileIndex) -> str:
    return preamble() + "\n" + render_body(content, profile)


# ---------------------------------------------------------------------------------------------
# Compile and fit to one page
# ---------------------------------------------------------------------------------------------
Compiler = Callable[[str, Path], int]  # (tex source, output pdf path) -> page count


class RenderError(Exception):
    pass


def tectonic_compiler(tectonic_bin: str = "tectonic") -> Compiler:
    def compile_pdf(tex: str, out_pdf: Path) -> int:
        with tempfile.TemporaryDirectory(prefix="jobpipe-tex-") as tmp:
            src = Path(tmp) / "resume.tex"
            src.write_text(tex, encoding="utf-8")
            try:
                proc = subprocess.run([tectonic_bin, "--keep-logs", "--outdir", tmp, str(src)],
                                      capture_output=True, text=True, timeout=300)
            except FileNotFoundError as e:
                raise RenderError(f"'{tectonic_bin}' not found; install tectonic") from e
            log_path = Path(tmp) / "resume.log"
            if proc.returncode != 0 or not (Path(tmp) / "resume.pdf").exists():
                raise RenderError(f"tectonic failed: {(proc.stderr or proc.stdout)[-500:]}")
            log_text = log_path.read_text(errors="ignore") if log_path.exists() else ""
            compile_pdf.last_log = log_text  # type: ignore[attr-defined]
            m = re.search(r"Output written on .*?\((\d+) pages?", log_text)
            pages = int(m.group(1)) if m else 1
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(tmp) / "resume.pdf", out_pdf)
            return pages

    return compile_pdf


def _drop_one(content: ResumeContent) -> tuple[list, object] | None:
    """Cut the lowest-ranked bullet: the last bullet of the last entry that has more than one.
    Returns (container, item) so the cut can be put back."""
    for section in (content.projects, content.experience):
        for entry in reversed(section):
            if len(entry.bullets) > 1:
                return entry.bullets, entry.bullets.pop()
    if len(content.projects) > 1:
        return content.projects, content.projects.pop()
    return None


# The house style never shrinks the font or the margins (docs/RESUME_STYLE.md): a page that overflows loses its
# lowest-ranked bullet instead. One layout, kept as a list so the fitting code stays general.
LAYOUTS = ("",)


def layout(level: int) -> str:
    return "".join(LAYOUTS[: level + 1])


# Added after the verbatim preamble: no word is split across lines (hyphenation off), and the bullet command, an
# \item that first logs the bullet's natural width against the line width, so code can see which bullets wrap.
MEASURE = ("\\hyphenpenalty=10000\\exhyphenpenalty=10000\n"
           "\\newcommand{\\jpitem}[1]{\\setbox0=\\hbox{#1}\\typeout{JPLINE \\the\\wd0/\\the\\linewidth}\\item #1}\n")


def full_tex(body: str, level: int = 0) -> str:
    return preamble() + layout(level) + MEASURE + "\n" + body


def spilled(log: str) -> list[int]:
    """Indexes (in page order) of bullets whose second line holds only a stray word or two."""
    out = []
    for i, (wd, lw) in enumerate(re.findall(r"JPLINE ([\d.]+)pt/([\d.]+)pt", log)):
        over = float(wd) / float(lw) - 1
        if 0 < over % 1 < SPILL and over < 2:
            out.append(i)
    return out


def _shorten_spills(content: ResumeContent, log: str) -> bool:
    """Swap each bullet that spills a word or two onto another line for its one-line version. True if any did."""
    slots = [(e.bullets, i) for e in content.experience + content.projects for i in range(len(e.bullets))]
    changed = False
    for idx in spilled(log):
        if idx >= len(slots):
            break
        bullets, i = slots[idx]
        bid, text = bullets[i]
        short = content.one_line.get(bid)
        if short and len(short) < len(text):
            bullets[i] = (bid, short)
            changed = True
    return changed


def fit_and_compile(content: ResumeContent, profile: ProfileIndex, cfg: Config, out_pdf: Path,
                    compiler: Compiler | None = None, max_rounds: int = 20, refill_tries: int = 4) -> tuple[str, int]:
    """Fit one page without shrinking the font or the margins: cut the lowest-ranked bullet until the page fits,
    then try putting cut bullets back. A page that fits with room to spare is filled from the reserve instead.

    The character budget is a cheap pre-check that skips compiles for bodies clearly too long; the page count
    from tectonic is the real test.
    """
    compiler = compiler or tectonic_compiler(cfg.resume.tectonic_bin)
    budget = cfg.resume.char_budget * 1.12
    top = len(LAYOUTS) - 1
    level = 0
    cuts: list[tuple[list, object]] = []

    def fits(body: str, lvl: int) -> bool:
        return len(body) <= budget and compiler(full_tex(body, lvl), out_pdf) <= 1

    for _ in range(max_rounds):
        body = render_body(content, profile)
        if fits(body, level):
            break
        if len(body) <= budget and level < top:
            level += 1  # make room before cutting anything
            continue
        cut = _drop_one(content)
        if cut is None:
            raise RenderError("cannot fit one page")
        cuts.append(cut)
    else:
        raise RenderError("gave up fitting to one page")
    # Cutting a whole bullet can free more room than needed. The last cut is what made the page fit, so try the
    # other cut bullets, best-ranked first, one at a time.
    for container, item in list(reversed(cuts[:-1]))[:refill_tries]:
        container.append(item)
        trial = render_body(content, profile)
        if fits(trial, level):
            body = trial
            cuts.remove((container, item))
            continue
        container.remove(item)
    # Use the mildest layout that still fits the final content.
    for lvl in range(level):
        if fits(body, lvl):
            level = lvl
            break
    if not cuts:  # the page has room: use it rather than leave the bottom empty
        body = _fill(content, profile, body, level, fits)
    compiler(full_tex(body, level), out_pdf)  # leave the chosen version on disk
    for _ in range(2):  # a bullet that spills a stray word onto its last line gets its one-line version
        if not _shorten_spills(content, getattr(compiler, "last_log", "")):
            break
        body = render_body(content, profile)
        compiler(full_tex(body, level), out_pdf)  # shorter bullets never make the page longer
    if cuts or level:
        log.info("fit %s to one page: layout step %d, %d item(s) cut", out_pdf.name, level, len(cuts))
    return full_tex(body, level), 1


FILL_CAP = 5  # filling never takes an entry past this many bullets (Teja, 2026-11-22)


def _fill(content: ResumeContent, profile: ProfileIndex, body: str, level: int, fits: Callable[[str, int], bool]) -> str:
    """Add reserve bullets, one at a time, while the page still fits. They are all one line, so the first that
    overflows means the page is full. An entry with FILL_CAP bullets gets no more, so one project can't take over."""
    entries = {e.record_id: e for e in content.experience + content.projects}
    while content.reserve:
        rid, bid, text = content.reserve[0]
        entry = entries.get(rid)
        if entry is not None and len(entry.bullets) < FILL_CAP:
            entry.bullets.append((bid, text))
            trial = render_body(content, profile)
            if not fits(trial, level):
                entry.bullets.pop()
                break
            content.one_line[bid] = text
            body = trial
        content.reserve.pop(0)
    return body


def safe_name(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return s[:limit].rstrip("_") or "Job"


def tailored_filename(cfg: Config, profile: ProfileIndex, company: str, role: str, when: date | None = None) -> str:
    when = when or date.today()
    return cfg.resume.file_pattern.format(name=safe_name(profile.full_name), company=safe_name(company, 30),
                                          role=safe_name(role, 40), date=when.strftime("%Y%m%d"))


def base_filename(profile: ProfileIndex, variant: str) -> str:
    """Jane_Doe_Resume_SWE.pdf"""
    return f"{safe_name(profile.full_name)}_Resume_{safe_name(variant).upper()}.pdf"


def base_key(cfg: Config, profile: ProfileIndex, variant: str, condensed: dict[str, dict] | None = None) -> str:
    """Changes whenever anything that affects the base PDF changes."""
    h = hashlib.sha256()
    h.update(repr(sorted((condensed or {}).items())).encode())
    h.update(profile.version.encode())
    h.update(cfg.path(cfg.resume.variants_file).read_bytes())
    h.update(preamble().encode())
    h.update(Path(__file__).read_bytes())  # layout changes rebuild the base PDFs too
    h.update(variant.encode())
    return h.hexdigest()[:12]
