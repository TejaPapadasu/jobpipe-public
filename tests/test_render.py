import os
import re
import shutil
from pathlib import Path

import pytest

from jobpipe.pipeline.render import (RenderError, base_filename, fit_and_compile, preamble, render_body, safe_name,
                                     tailored_filename, tex_escape, variant_content)
from tests.conftest import ROOT


def test_tex_escape():
    assert tex_escape("R&D 100% $5 #1 a_b {x} ~ ^") == r"R\&D 100\% \$5 \#1 a\_b \{x\} \textasciitilde{} \textasciicircum{}"
    assert tex_escape("1→4 — “q”") == r"1$\rightarrow$4 --- ``q''"
    assert tex_escape("back\\slash") == r"back\textbackslash{}slash"


def test_body_copies_facts_and_hides_tbd(cfg, profile):
    body = render_body(variant_content("swe", cfg, profile), profile)
    assert r"\entry{Acme Research}{Jan 2026 -- Apr 2026}" in body and r"\project{" in body
    order = [body.index(rf"\section{{{s}}}") for s in ("Education", "Technical Skills", "Experience", "Projects", "Awards \\& Publications")]
    assert order == sorted(order)  # the house style's section order: skills right after Education
    assert "TBD" not in body
    assert "3,000+" in body and r"\section{Awards \& Publications}" in body


def test_fit_cuts_lowest_ranked_bullet_until_one_page(cfg, profile, tmp_path):
    content = variant_content("swe", cfg, profile)
    before = content.bullet_count()
    fits = lambda tex, out: 1 if tex.count(r"\jpitem{") <= _items(cfg, profile) - 2 else 2
    _, n = fit_and_compile(content, profile, cfg, tmp_path / "x.pdf", compiler=fits)
    assert n == 1 and content.bullet_count() == before - 2  # the refill try didn't fit, so it stayed out
    assert len(content.projects[-1].bullets) == 1  # cut from the bottom first


def _items(cfg, profile):
    return (preamble() + render_body(variant_content("swe", cfg, profile), profile)).count(r"\jpitem{")


def test_fit_puts_back_a_cut_bullet_that_fits(cfg, profile, tmp_path):
    content = variant_content("swe", cfg, profile)
    before = content.bullet_count()
    order = []
    probe = variant_content("swe", cfg, profile)
    from jobpipe.pipeline.render import _drop_one
    for _ in range(2):
        container, item = _drop_one(probe)
        order.append(item[1])  # (source id, text)
    long_one = order[1]  # the second cut is the one that "overflows the page"
    fits = lambda tex, out: 2 if tex_escape(long_one.rstrip('.')) in tex else 1
    fit_and_compile(content, profile, cfg, tmp_path / "x.pdf", compiler=fits)
    texts = [t for e in content.experience + content.projects for _, t in e.bullets]
    assert content.bullet_count() == before - 1 and order[0] in texts and long_one not in texts


def test_file_names(cfg, profile):
    name = tailored_filename(cfg, profile, "Hudson River Trading", "Software Engineer (New Grad) / C++")
    assert re.fullmatch(r"Test_Person_Hudson_River_Trading_Software_Engineer_New_Grad_C_\d{8}\.pdf", name)
    assert safe_name("") == "Job"


def test_preamble_matches_reference_style(cfg):
    src = cfg.path(cfg.resume.house_style_tex).read_text()
    def norm(s):
        s = re.sub(r"\\ifdefined\\pdfgentounicode(.*)\\fi", r"\1", s)  # the one XeTeX guard
        lines = [re.sub(r"\s+%.*$", "", l).rstrip() for l in s.splitlines() if not l.lstrip().startswith("%")]
        return [l for l in lines if l.strip()]
    ref_pre = norm(src[src.index(r"\documentclass"):src.index(r"\begin{document}")])
    assert norm(preamble()) == ref_pre, "reference style changed: re-copy its preamble into jobpipe/templates/preamble.tex"


@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("JOBPIPE_INTEGRATION") != "1" or not shutil.which("tectonic"), reason="needs tectonic")
def test_real_compile_one_page(cfg, profile, tmp_path):
    _, pages = fit_and_compile(variant_content("swe", cfg, profile), profile, cfg, tmp_path / "r.pdf")
    assert pages == 1 and (tmp_path / "r.pdf").stat().st_size > 1000


def test_bullet_command_comes_after_the_verbatim_preamble():
    from jobpipe.pipeline.render import MEASURE, full_tex
    tex = full_tex("BODY")
    assert tex.index(preamble()) == 0 and tex.index(MEASURE) >= len(preamble())
    assert "\\item #1" in MEASURE and "vspace" not in MEASURE  # a plain item: no stray space for TeX to break at

@pytest.mark.integration
@pytest.mark.skipif(os.environ.get("JOBPIPE_INTEGRATION") != "1" or not shutil.which("tectonic") or not shutil.which("pdftotext"),
                    reason="needs tectonic and pdftotext")
def test_a_bullet_that_just_fits_leaves_no_blank_line(tmp_path):
    import subprocess
    from jobpipe.pipeline.render import full_tex, tectonic_compiler
    compile_pdf = tectonic_compiler()

    def gap(first: str) -> float:  # from the bullet's line to the next bullet's
        body = ("\\begin{document}\n\\project{P}{Python}{}\n\\begin{itemize}\n"
                f"\\jpitem{{FIRST {first}}}\n\\jpitem{{MARKER}}\n\\end{{itemize}}\n\\end{{document}}\n")
        compile_pdf(full_tex(body), tmp_path / "g.pdf")
        bbox = subprocess.run(["pdftotext", "-bbox", str(tmp_path / "g.pdf"), "-"], capture_output=True, text=True).stdout
        ys = dict((w, float(y)) for y, w in re.findall(r'yMin="([\d.]+)"[^>]*>(FIRST|MARKER)<', bbox))
        return ys["MARKER"] - ys["FIRST"]

    text = "Built a Brand Identity Knowledge Graph for 3,000+ brands from Wikidata APIs and GPT-4o annotations"
    gap(text)
    wd, lw = map(float, re.search(r"JPLINE ([\d.]+)pt/([\d.]+)pt", compile_pdf.last_log).groups())
    tight = f"{text}\\hspace{{{lw * 1.005 - wd:.2f}pt}}"  # 0.5% over: fits one line only by squeezing its spaces
    assert abs(gap(tight) - gap("short")) < 1  # Jake's macro once put an empty line after such a bullet


def test_every_publication_is_listed_once(cfg, profile):
    for variant in ("swe", "ai-engineer"):  # one variant lists a publication itself, one doesn't
        body = render_body(variant_content(variant, cfg, profile), profile)
        assert body.count("A Test Paper") == 1 and body.count("Another Test Paper") == 1




def test_bullets_have_no_bold_and_headings_show_the_stack(cfg, profile):
    body = render_body(variant_content("swe", cfg, profile), profile)
    items = [l for l in body.splitlines() if l.strip().startswith(r"\jpitem{")]
    assert items and not any(r"\textbf" in l for l in items)
    assert re.search(r"\\project\{Distributed Chat System\}\{[^}]*Java", body)  # the stack sits on the heading line

def test_skills_keep_languages_whole_and_other_rows_on_one_line(cfg, profile):
    from jobpipe.pipeline.render import SKILL_ROW_CHARS, ResumeContent, render_body as rb
    c = variant_content("swe", cfg, profile)
    c.skills = [("Languages", ["Python", "Java", "SQL"]), ("Tools", ["Docker", "MongoDB", "RabbitMQ", "ChromaDB / vector DBs",
                                                                    "AWS (EC2, S3)", "Linux/Unix", "REST APIs", "Git"] * 3),
                ("Concepts", ["System Design"])]
    body = rb(c, profile)
    skills = body[body.index(r"\section{Technical Skills}"):body.index(r"\section{Experience}")]
    assert r"\skillrow{Languages}{Python, Java, SQL}" in skills and "Concepts" not in skills
    order = re.split(r",\s(?![^()]*\))", re.search(r"\\skillrow\{Tools\}\{([^}]*)\}", skills).group(1))
    assert order == [i for i in dict.fromkeys(c.skills[1][1]) if i in order] and len(order) == len(set(order))  # plan order, no repeats
    assert len("Tools: " + ", ".join(order)) <= SKILL_ROW_CHARS  # one line

def test_gpa_is_off_unless_enabled(cfg, profile):
    c = variant_content("swe", cfg, profile)
    assert "GPA" not in render_body(c, profile)
    c.show_gpa = True
    assert "GPA 4.0/4.0" in render_body(c, profile)  # the test profile has a 4.0/4.0

def test_gpa_shown_only_when_strong():
    from jobpipe.pipeline.render import strong_gpa
    assert strong_gpa("4.0/4.0") and strong_gpa("3.5/4") and strong_gpa("8.7/10")
    assert not strong_gpa("6.7/10") and not strong_gpa(None) and not strong_gpa("TBD")


def test_the_page_is_never_shrunk_only_cut(cfg, profile, tmp_path):
    from jobpipe.pipeline.render import LAYOUTS
    content = variant_content("swe", cfg, profile)
    before = content.bullet_count()
    fits = lambda tex, out: 1 if tex.count(r"\jpitem{") < before else 2  # one bullet too many
    tex, _ = fit_and_compile(content, profile, cfg, tmp_path / "x.pdf", compiler=fits)
    assert LAYOUTS == ("",) and content.bullet_count() == before - 1  # a bullet goes; the font and margins stay
    assert tex.count("geometry}") == 1 and "addtolength" not in tex

def test_project_stack_puts_the_jobs_technologies_first_and_stays_on_one_line():
    from jobpipe.pipeline.render import HEADING_CHARS, _stack
    assert _stack("Chat", ["Java", "WebSocket", "MongoDB", "AWS (EC2)"], ["MongoDB"]).startswith("MongoDB, Java")
    title = "jobpipe — Automated Job-Search Pipeline"
    stack = _stack(title, ["Python", "Pydantic", "HTTPX", "SQLite", "Claude (Haiku 5.5, Opus 5.5)", "LaTeX", "Google Sheets API"], [])
    assert stack.startswith("Python") and len(title) + 3 + len(stack) <= HEADING_CHARS

def test_base_resume_is_tailored_to_its_role_family_once(cfg, profile):
    import json
    from jobpipe.llm.gateway import LLMGateway
    from jobpipe.llm.mock import MockBackend
    from jobpipe.pipeline.tailor import base_content
    from jobpipe.state import State
    seen = []
    def family_plan(prompt, schema):  # keeps the starting plan, minus the last project
        seen.append(prompt)
        start = prompt.split("Improve it for this job:\n", 1)[1].split("\n\n", 1)[0]
        plan = json.loads(start)
        plan["projects"] = plan["projects"][:-1]
        return plan
    state, gw = State(None), LLMGateway(MockBackend({"base": family_plan}))
    content, tag = base_content("swe", cfg, profile, gw, state)
    assert tag != "hand" and len(seen) == 1 and "distributed systems" in seen[0]  # the role-family brief
    hand, _ = base_content("swe", cfg, profile, None, None)
    assert len(content.projects) == len(hand.projects) - 1 and "AWS" in content.emphasis
    again, tag2 = base_content("swe", cfg, profile, gw, state)
    assert tag2 == tag and len(seen) == 1 and len(again.projects) == len(content.projects)  # cached per profile version
    broken = LLMGateway(MockBackend({"base": lambda prompt, schema: {"experience": [], "projects": []}}))
    fallback, tag3 = base_content("ai-engineer", cfg, profile, broken, State(None))
    assert tag3 == "hand" and fallback.projects  # a failed plan falls back to the hand-picked variant


def test_prompts_carry_the_bullet_rules():
    from jobpipe.llm.gateway import load_prompt
    tailor, condense = load_prompt("tailor"), load_prompt("condense")
    assert "XYZ form" in tailor and "Context first" in tailor and "names its subject" in tailor
    assert "XYZ form" in condense and "Never drop the subject" in condense
    assert "150 to 210" in tailor and "150 to 210" in condense and "bold" not in tailor  # the house style's two-line bullets


def test_spilled_finds_stray_words_on_a_last_line():
    from jobpipe.pipeline.render import spilled
    log = "JPLINE 600.0pt/500.0pt\nJPLINE 900.0pt/500.0pt\nJPLINE 400.0pt/500.0pt\nJPLINE 1050.0pt/500.0pt"
    assert spilled(log) == [0, 3]  # 1.2 lines and 2.1 lines spill; 1.8 lines and one line are fine


def test_a_bullet_spilling_a_stray_word_gets_its_one_line_version(cfg, profile, tmp_path):
    from jobpipe.pipeline.render import fit_and_compile
    c = variant_content("swe", cfg, profile)
    bid = c.experience[0].bullets[0][0]
    c.experience[0].bullets[0] = (bid, "Built " + "a" * 118)  # about 1.15 lines at 4.9pt a character
    c.one_line[bid] = "Built the short one-line version"
    def compile_pdf(tex, out):
        items = re.findall(r"^\s+\\jpitem\{(.*)\}$", tex, re.M)
        compile_pdf.last_log = "\n".join(f"JPLINE {len(i) * 4.9:.2f}pt/530.0pt" for i in items)
        return 1
    tex, _ = fit_and_compile(c, profile, cfg, tmp_path / "r.pdf", compiler=compile_pdf)
    assert c.experience[0].bullets[0][1] == "Built the short one-line version" and "a" * 114 not in tex


def profile_with(tmp_path, **identity):
    """The fixture profile with entry places: a `city` on the education entry, "Remote" on the internship."""
    import yaml
    from jobpipe.profile_index import load_profile
    from tests.conftest import FIXTURES
    data = yaml.safe_load((FIXTURES / "profile.yaml").read_text())
    data["identity"].update(identity)
    data["education"][0].update(location="USA", city="Seattle, WA")
    data["experience"][0]["location"] = "Remote"
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_profile(path=path)


def test_every_resume_shows_the_city(cfg, tmp_path):
    """Every resume shows identity.location and the entries' places, wherever the job is."""
    profile = profile_with(tmp_path)
    body = render_body(variant_content("swe", cfg, profile), profile)
    assert "Seattle, WA $|$" in body.split(r"\section{Education}")[0]  # on the contact line
    assert r"\entry{Example University}{Seattle, WA}" in body and "USA" not in body  # the entry's city, not its location
    assert "{Remote}" in body  # an entry without a city keeps its location
    assert base_filename(profile, "swe") == "Test_Person_Resume_SWE.pdf"  # one version, no city in the name


def test_no_city_in_the_profile_means_no_resume(cfg, tmp_path):
    profile = profile_with(tmp_path, location="TBD")
    with pytest.raises(RenderError, match="identity.location"):
        render_body(variant_content("swe", cfg, profile), profile)


def test_leftover_space_is_filled_from_unused_profile_bullets(cfg, profile, tmp_path):
    from jobpipe.pipeline.render import reserve_bullets
    c = variant_content("swe", cfg, profile)
    for e in c.experience + c.projects:
        del e.bullets[1:]  # a plan that leaves room on the page
    c.reserve = reserve_bullets(c, profile, None)
    shown = set(c.bullet_ids())
    assert c.reserve and not {bid for _, bid, _ in c.reserve} & shown  # nothing already on the page
    assert len({rid for rid, _, _ in c.reserve[:2]}) == 2  # one entry at a time, in page order
    room = c.bullet_count() + 2
    fits = lambda tex, out: 1 if tex.count(r"\jpitem{") <= room else 2
    fit_and_compile(c, profile, cfg, tmp_path / "x.pdf", compiler=fits)
    assert c.bullet_count() == room  # filled up to the page, no further
    added = [t for e in c.experience + c.projects for bid, t in e.bullets if bid not in shown]
    assert len(added) == 2 and all(len(t) <= 105 for t in added)


def test_no_fill_after_a_cut(cfg, profile, tmp_path):
    c = variant_content("swe", cfg, profile)
    c.reserve = [(c.projects[0].record_id, "extra#1", "Built one more thing")]
    before = c.bullet_count()
    fits = lambda tex, out: 1 if tex.count(r"\jpitem{") < before else 2  # one bullet too many
    tex, _ = fit_and_compile(c, profile, cfg, tmp_path / "x.pdf", compiler=fits)
    assert c.bullet_count() == before - 1 and len(c.reserve) == 1 and "one more thing" not in tex  # the page is full


def test_the_plans_ranking_decides_what_fills_the_page(cfg, profile):
    from jobpipe.pipeline.render import reserve_bullets
    c = variant_content("swe", cfg, profile)
    for e in c.experience + c.projects:
        del e.bullets[1:]
    spare = [b.id for e in c.projects for b in profile.records[e.record_id].bullets][1:]
    ranked = list(reversed(spare)) + ["not-a-bullet", c.bullet_ids()[0]]  # unknown and already-used IDs are ignored
    reserve = reserve_bullets(c, profile, None, ranked)
    expected = [b for b in reversed(spare) if b not in c.bullet_ids()]
    assert expected and [bid for _, bid, _ in reserve][:len(expected)] == expected  # the plan's order first
    assert len({bid for _, bid, _ in reserve}) == len(reserve)  # each bullet once


def test_filling_never_takes_a_project_past_five_bullets(cfg, profile, tmp_path):
    from jobpipe.pipeline.render import FILL_CAP
    c = variant_content("swe", cfg, profile)
    big, small = c.projects[0], c.projects[-1]
    del small.bullets[1:]
    big.bullets[:] = [(f"big#{i}", f"Built part {i}") for i in range(FILL_CAP - 1)]
    c.reserve = [(big.record_id, f"big#x{i}", f"Built extra part {i}") for i in range(3)] + [(small.record_id, "small#x", "Built more")]
    before = len(big.bullets)
    fit_and_compile(c, profile, cfg, tmp_path / "x.pdf", compiler=lambda tex, out: 1)  # room for everything
    assert len(big.bullets) == FILL_CAP == before + 1 and small.bullets[-1][1] == "Built more"  # the cap, then the next entry


def test_a_project_with_a_repo_links_to_it_from_its_heading(cfg, profile):
    """Teja, 2026-12-16: a project whose repo is in profile.yaml shows a "GitHub" link at the right of its heading."""
    chat = profile.records["chat-system"]
    chat.raw = {**(chat.raw or {}), "links": {"github": "https://github.com/example/chat"}}
    profile.records["rag-search"].raw = {**(profile.records["rag-search"].raw or {}), "links": {"github": "TBD"}}
    body = render_body(variant_content("swe", cfg, profile), profile)
    assert re.search(r"\\project\{Distributed Chat System\}\{[^}]*\}\{\\href\{https://github.com/example/chat\}\{GitHub\}\}", body)
    assert not re.search(r"\\project\{RAG Search\}\{[^}]*\}\{\\href", body)  # TBD: no link
