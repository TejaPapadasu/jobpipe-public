from jobpipe.models import TailorPlan
from jobpipe.pipeline.truth_check import check_free_text, check_plan, numbers


def bid(profile, rec, i):
    return profile.records[rec].bullets[i].id


def plan(profile, **override):
    data = {
        "experience": [{"record_id": "acme-intern", "bullets": [
            {"source_id": bid(profile, "acme-intern", 0), "text": "Built a Python pipeline with GPT-4o annotations that structured data for 3,000+ brands into a knowledge graph."}]}],
        "projects": [{"record_id": "chat-system", "tools": ["Java", "WebSocket"], "bullets": [
            {"source_id": bid(profile, "chat-system", 1), "text": "Raised write throughput 240% by scaling from 1 to 4 instances."}]}],
        "skills": [{"label": "Languages", "items": ["Python", "Java"]}, {"label": "Tools", "items": ["Docker", "AWS (EC2, S3)"]}],
        "awards": [["ml-challenge"], ["pub-one"]],
    }
    data.update(override)
    return TailorPlan(**data)


def test_truthful_plan_passes(profile):
    assert check_plan(plan(profile), profile) == []


def test_fabricated_skill_is_caught(profile):
    p = plan(profile, skills=[{"label": "Tools", "items": ["Docker", "Kafka"]}])
    assert any("Kafka" in x for x in check_plan(p, profile))


def test_changed_number_is_caught(profile):
    p = plan(profile)
    p.projects[0].bullets[0].text = "Raised write throughput 300% by scaling from 1 to 4 instances."
    assert any("numbers" in x for x in check_plan(p, profile))


def test_added_technology_is_caught(profile):
    p = plan(profile)
    p.projects[0].bullets[0].text = "Raised write throughput 240% with Kafka by scaling from 1 to 4 instances."
    assert any("kafka" in x.lower() for x in check_plan(p, profile))


def test_bullet_from_another_record_is_caught(profile):
    p = plan(profile)
    p.projects[0].bullets[0].source_id = bid(profile, "acme-intern", 1)
    assert any("is not a bullet of chat-system" in x for x in check_plan(p, profile))


def test_unknown_ids_and_tools_are_caught(profile):
    p = plan(profile, awards=[["made-up-award"]])
    p.projects[0].tools = ["Java", "Kubernetes"]
    problems = " ".join(check_plan(p, profile))
    assert "made-up-award" in problems and "Kubernetes" in problems


def test_new_acronym_is_caught(profile):
    p = plan(profile)
    p.projects[0].bullets[0].text = "Raised write throughput 240% under an SLA by scaling from 1 to 4 instances."
    assert any("SLA" in x for x in check_plan(p, profile))


def test_numbers_helper():
    assert numbers("3,000+ brands, 240%, 0.977, 250K calls, GPT-4o, NDCG@10") == {"3000", "240", "0.977", "250k"}


def test_free_text_check(profile):
    assert check_free_text("I built a RAG system over 50,000 papers.", profile) == []
    assert check_free_text("I led 12 engineers using Kafka.", profile)


def test_answer_drafts_may_repeat_approved_presets(profile):
    from jobpipe.pipeline.truth_check import check_free_text
    text = "I can start in January 2027 and graduate in August 2027."
    assert check_free_text(text, profile)  # 2027 is not in profile.yaml...
    assert not check_free_text(text, profile, approved='{"earliest_start": "January 2027", "graduation": "August 2027"}')


def test_multipliers_keep_their_decimals():
    assert numbers("Scaled throughput 3.4x from 1 to 4 servers") == {"3.4x", "1", "4"}
    assert numbers("3.4x") != numbers("4.3x")


def _record(*bullets, tools=("Python", "ChromaDB")):
    from types import SimpleNamespace
    return SimpleNamespace(title="PaperSearch", org="Example University", tools=list(tools),
                           bullets=[SimpleNamespace(text=t) for t in bullets])


PAPERSEARCH = _record("Architected a Retrieval-Augmented Generation (RAG) system over 50,000 arXiv papers.",
                     "Evaluated the system across 100 queries, reaching an NDCG@10 of 0.977.")
LEXICON = frozenset({"rag", "python", "chromadb", "aws"})


def _check(new, source, rec=PAPERSEARCH, lexicon=LEXICON):
    from jobpipe.pipeline.truth_check import check_bullet, record_text
    return check_bullet(new, source, record_text(rec), set(), lexicon)


def test_a_projects_other_bullets_count_for_technologies_and_acronyms():
    # The second bullet may call the project a RAG system: the first bullet says it is one.
    assert _check("Evaluated the RAG system across 100 queries, reaching an NDCG@10 of 0.977",
                  PAPERSEARCH.bullets[1].text) == []


def test_numbers_still_come_only_from_the_source_bullet():
    problems = _check("Evaluated the RAG system over 50,000 papers", PAPERSEARCH.bullets[1].text)
    assert any("numbers ['50000']" in p for p in problems)


def test_technology_from_outside_the_project_is_still_caught():
    problems = _check("Evaluated the RAG system on AWS across 100 queries", PAPERSEARCH.bullets[1].text)
    assert any("aws" in p for p in problems) and any("AWS" in p for p in problems)


def test_an_acronym_must_appear_as_a_whole_word():
    # "storage" holds the letters "rag", which is not the acronym RAG.
    rec = _record("Moved old archives to cold storage.", tools=())
    problems = _check("Moved old archives to cold storage for the RAG system", rec.bullets[0].text, rec, frozenset())
    assert any("RAG" in p for p in problems)
