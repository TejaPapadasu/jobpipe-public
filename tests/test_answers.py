from jobpipe.llm.gateway import LLMGateway
from jobpipe.llm.mock import MockBackend
from jobpipe.models import Job, Question
from jobpipe.pipeline.answers import NOT_TECHNICAL, draft_answers, greenhouse_questions, technical_questions
from tests.conftest import load_json


def job(**kw):
    return Job(source="greenhouse", company="Anthropic", title="Data Engineer", url="https://x.example/1", **kw)


def q(i, label, field_type="textarea", **kw):
    return Question(q_index=i, label=label, field_type=field_type, **kw)


def test_greenhouse_questions_parse_recorded_job():
    qs = greenhouse_questions(load_json("greenhouse_job_questions.json"))
    assert len(qs) > 20
    assert any(x.category == "demographic" for x in qs)
    qs = greenhouse_questions({"questions": [{"label": "Latitude", "fields": [{"name": "lat", "type": "input_hidden"}]}]})
    assert qs == []


def test_only_technical_questions_are_kept():
    # The recorded Anthropic form has only common questions plus "Why Anthropic?": nothing technical.
    assert technical_questions(greenhouse_questions(load_json("greenhouse_job_questions.json"))) == []
    kept = technical_questions([
        q(0, "Please provide a summary highlighting your top two exceptional academic and/or professional accomplishments. "
             "Ideally, the examples you share will be a reflection of your most highly technical accomplishments."),
        q(1, "What exceptional work have you done?"),
        q(2, "What makes you the ideal candidate for this position?"),
        q(3, "Describe a major technical challenge you solved", field_type="input_text"),
        q(4, "Why xAI?"), q(5, "Your Location", field_type="input_text"), q(6, "Google Scholar", field_type="input_text"),
        q(7, "Additional information (optional)"), q(8, "Cover Letter", field_type="input_file"),
        q(9, "Have you worked with us before?", field_type="multi_value_single_select", options=["Yes", "No"]),
        q(10, "Full Legal Name in Native Language (e.g. Chinese Characters, Cyrillic, Farsi etc)", field_type="input_text"),
        q(11, "GPA (Undergraduate)", field_type="input_text"), q(12, "Race", category="demographic"),
    ])
    assert [x.q_index for x in kept] == [0, 1, 2, 3]


def test_technical_wording_is_not_mistaken_for_form_fields():
    for label in ("Describe a system you built for high availability", "Tell us about your graduate research",
                  "How did you address a hard production bug?", "Describe a major challenge on a team project"):
        assert not NOT_TECHNICAL.search(label), label


def test_drafts_are_checked_and_skips_dropped(cfg, profile):
    qs = [q(0, "What exceptional work have you done?"), q(1, "Describe a hard problem you solved")]
    bad = {"answers": [{"q_index": 0, "answer": "I led 40 engineers building Kafka pipelines.", "status": "DRAFTED"},
                       {"q_index": 1, "answer": "", "status": "SKIP"}]}
    out = draft_answers(job(), cfg, profile, LLMGateway(MockBackend({"answers": lambda p, s: bad})), qs)
    assert {a.status for a in out} == {"NEEDS YOU"}  # the batch failed the fabrication check twice
    good = {"answers": [{"q_index": 0, "answer": "I built a RAG system over 50,000 papers.", "status": "DRAFTED"},
                        {"q_index": 1, "answer": "", "status": "SKIP"}]}
    out = draft_answers(job(), cfg, profile, LLMGateway(MockBackend({"answers": lambda p, s: good})), qs)
    assert [(a.q_index, a.status) for a in out] == [(0, "DRAFTED")]
    assert draft_answers(job(), cfg, profile, LLMGateway(MockBackend({})), []) == []  # no call without questions


def test_one_failing_draft_keeps_the_others(cfg, profile):
    qs = [q(0, "What exceptional work have you done?"), q(1, "Describe a hard problem you solved", char_limit=40)]
    mixed = {"answers": [{"q_index": 0, "answer": "I built a RAG system over 50,000 papers.", "status": "DRAFTED"},
                         {"q_index": 1, "answer": "I built a RAG system over 50,000 papers, and more.", "status": "DRAFTED"}]}
    out = draft_answers(job(), cfg, profile, LLMGateway(MockBackend({"answers": lambda p, s: mixed})), qs)
    assert [(a.q_index, a.status) for a in out] == [(0, "DRAFTED"), (1, "NEEDS YOU")]
    assert "limit 40" in out[1].note
