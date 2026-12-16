import yaml

from jobpipe.llm.gateway import LLMGateway
from jobpipe.llm.mock import MockBackend
from jobpipe.models import PlanBullet, PlanEntry, PlanSkillRow, TailorPlan
from jobpipe.pipeline import condense
from jobpipe.pipeline.render import LONG_MIN, MAX_LONG, ONE_LINE, TWO_LINES, variant_content
from jobpipe.pipeline.tailor import check_lengths
from jobpipe.profile_index import load_profile
from tests.conftest import FIXTURES

LONG = ("Structured data for 3,000+ brands into a knowledge graph via a Python pipeline using GPT-4o annotations, "
        "then doubled archive coverage from 160k to 320k pages for 170 brands by adding sub-page search to the same "
        "Python pipeline for the research team.")  # over two lines
MID = "Designed a fan-out architecture decoupling WebSocket broadcast from MongoDB persistence for the chat system."


def long_profile(tmp_path):
    data = yaml.safe_load((FIXTURES / "profile.yaml").read_text())
    data["experience"][0]["bullets"].append(LONG)
    data["projects"][0]["bullets"][0] = MID
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return load_profile(path=path)


def handler(short_for, long_for=None):
    def h(prompt, schema):
        import json, re
        items = json.loads(re.search(r"(\[.*?\n\])", prompt, re.S).group(1))
        return {"bullets": [{"id": i["id"], "short": short_for(i["text"]), "long": (long_for or (lambda t: ""))(i["text"])
                             if "long" in i["return"] else ""} for i in items]}
    return h


def test_long_bullets_get_checked_short_and_long_versions(cfg, tmp_path):
    prof = long_profile(tmp_path)
    need = condense.missing(prof, {})
    assert {len(b.text) > TWO_LINES for b in need} == {True, False} and all(len(b.text) > ONE_LINE for b in need)
    short = lambda t: "Structured data for 3,000+ brands into a knowledge graph via a Python pipeline" if "3,000+" in t \
        else "Designed a fan-out architecture decoupling WebSocket broadcast from MongoDB"
    long = lambda t: "Structured data for 3,000+ brands into a knowledge graph via a Python pipeline; doubled archive coverage from 160k to 320k pages for 170 brands by adding sub-page search"
    store = condense.condense(cfg, prof, LLMGateway(MockBackend({"condense": handler(short, long)})), {})
    assert set(store) == {b.id for b in need} and not condense.missing(prof, store)
    condense.save(cfg, store)
    assert condense.load(cfg, prof) == store  # round-trips and re-checks clean


def test_fabricated_versions_are_rejected(cfg, tmp_path):
    prof = long_profile(tmp_path)
    bad = lambda t: "Structured data for 9,000+ brands into a knowledge graph via a Kafka pipeline"
    store = condense.condense(cfg, prof, LLMGateway(MockBackend({"condense": handler(bad, bad)})), {})
    assert store == {}  # both tries failed the truth check: bullets keep their full text


def test_hand_edits_that_break_the_rules_are_dropped_on_load(cfg, tmp_path):
    prof = long_profile(tmp_path)
    b = next(x for x in condense.missing(prof, {}) if len(x.text) <= TWO_LINES)
    condense.save(cfg, {b.id: {"short": "Designed a fan-out architecture with 12 Kafka brokers", "long": ""}})
    assert condense.load(cfg, prof) == {}


def test_bullet_text_picks_the_version_for_its_lines():
    from jobpipe.pipeline.render import bullet_text
    store = {"r#1": {"short": "S", "long": "L"}, "r#2": {"short": "S2", "long": ""}}
    assert bullet_text(LONG, "r#1", False, store) == "S" and bullet_text(LONG, "r#1", True, store) == "L"
    assert bullet_text(MID, "r#2", True, store) == "S2"  # would spill a word onto line two: one-line version
    assert bullet_text(MID, "r#2", False, store) == "S2"
    assert bullet_text(LONG, "r#9", False, store) == LONG  # nothing condensed yet: full text, the fitter copes


def test_tailored_plans_keep_to_the_line_limits():
    def plan(lengths):
        bullets = [PlanBullet(source_id=f"r#{i}", text="x" * n) for i, n in enumerate(lengths)]
        return TailorPlan(experience=[PlanEntry(record_id="r", bullets=bullets)], projects=[],
                          skills=[PlanSkillRow(label="Languages", items=["Python"])])
    assert check_lengths(plan([100] * 10 + [200] * MAX_LONG)) == []
    assert check_lengths(plan([100] * 10 + [200] * (MAX_LONG + 1)))
    assert any("two lines" in p for p in check_lengths(plan([TWO_LINES + 1])))
    assert any("second line" in p for p in check_lengths(plan([LONG_MIN - 20])))  # a stray word on line two
    assert check_lengths(plan([LONG_MIN])) == []
