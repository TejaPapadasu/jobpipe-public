from datetime import datetime, timedelta, timezone

from jobpipe.models import Job
from jobpipe.pipeline.roles import other_discipline
from jobpipe.pipeline.prefilter import prefilter, too_old
from jobpipe.pipeline.normalize import finalize


def job(title, desc="Python services.", location="Seattle, WA", company="Acme", **kw):
    return finalize(Job(source="fixture", company=company, title=title, location=location, url=f"https://x.example/{title}",
                        description=desc, **kw))


def kept_titles(out):
    return [j.title for j in out.kept]


def test_role_and_seniority_filters(cfg):
    out = prefilter([job("Software Engineer, New Grad"), job("Senior Software Engineer"), job("Marketing Manager"),
                     job("Mechanical Engineer")], cfg)
    assert kept_titles(out) == ["Software Engineer, New Grad"]
    reasons = dict((j.title, r) for j, r in out.filtered)
    assert reasons["Senior Software Engineer"].startswith("seniority")


def test_dealbreakers_skip(cfg):
    out = prefilter([job("Software Engineer", "We are unable to sponsor visas."),
                     job("Backend Engineer", "Must be a U.S. citizen."),
                     job("Software Engineer II", "We sponsor H-1B visas.")], cfg)
    assert kept_titles(out) == ["Software Engineer", "Software Engineer II"]  # "no sponsorship" alone is kept


def test_every_company_faces_the_same_filters(cfg):
    # Since 2026-12-15 no company is special: Anthropic (in config.yaml) is filtered like any other company.
    out = prefilter([job("Senior Staff Software Engineer", company="Anthropic"), job("Accountant", company="Anthropic"),
                     job("Software Engineer", company="Anthropic", location="London, UK"),
                     job("Software Engineer, New Grad", company="Anthropic")], cfg)
    assert kept_titles(out) == ["Software Engineer, New Grad"]
    assert not any(r.startswith("dream") for _, r in out.filtered)


def test_one_age_limit_of_two_days(cfg):
    now = datetime.now(timezone.utc)
    assert not too_old(job("Software Engineer", posted_at=now - timedelta(days=1)), cfg)
    assert too_old(job("Software Engineer", posted_at=now - timedelta(days=3)), cfg)
    assert too_old(job("Software Engineer", company="Anthropic", posted_at=now - timedelta(days=3)), cfg)
    assert not too_old(job("Software Engineer"), cfg)  # no date: kept


def test_ambiguous_titles_go_to_screen(cfg):
    out = prefilter([job("Algo Developer")], cfg)
    assert out.kept and "role_type:ambiguous" in out.kept[0].flags


def test_engineering_head_with_software_specialty_is_kept(cfg):
    from jobpipe.pipeline.roles import match_roles
    assert "ml_infrastructure_mlops" in match_roles("Network Engineer - ML Infrastructure (High-Speed Interconnects)", cfg.taxonomy)
    for title in ("Recruiter, Applied AI", "Mechanical Engineer, AI Satellites (Starmind)", "Product Designer, Claude Developer Platform"):
        assert match_roles(title, cfg.taxonomy) == [], title



def test_chip_design_titles_drop_for_free(cfg):
    """NVIDIA posts many chip roles; they shouldn't use up screens."""
    from jobpipe.pipeline.roles import looks_technical, match_roles
    for title in ("Formal Verification Engineer - New College Grad 2026", "DFT Engineer - New College Grad",
                  "SoC Design Verification Engineer Intern", "Signal Integrity Engineer", "Power Architect - New College Grad 2027"):
        assert match_roles(title, cfg.taxonomy) == [] and other_discipline(title), title
    assert match_roles("AI Verification Engineer - LLM Evaluation", cfg.taxonomy)
    assert match_roles("CUDA Software Engineer", cfg.taxonomy)
    assert not other_discipline("Software Verification Engineer") and looks_technical("Software Verification Engineer")


SKIP_PHRASES = ["We are not able to accept candidates on CPT or OPT.", "This role is not eligible for CPT/OPT.",
                "CPT/OPT students are not eligible for this position.", "No OPT or CPT.", "We do not support F-1 students.",
                "OPT candidates will not be considered", "STEM OPT is not accepted for this role."]
KEEP_PHRASES = ["We are unable to sponsor visas.", "No visa sponsorship is available.", "Candidates on OPT are welcome.",
                "Users can opt in to alerts.", "Unable to opt out of the program.", "We optimize models.",
                "We accept candidates on CPT/OPT; no H-1B sponsorship."]


# Wording from the live boards (2026-11-05).
SPACEX_ITAR = ("ITAR REQUIREMENTS:\n- To conform to U.S. Government export regulations, applicant must be a (i) U.S. citizen or "
               "national, (ii) U.S. lawful, permanent resident (aka green card holder), (iii) Refugee under 8 U.S.C. § 1157, or "
               "(iv) Asylee under 8 U.S.C. § 1158, or be eligible to obtain the required authorizations from the U.S. Department of State.")
WORK_AUTH_SKIP = {
    "itar": SPACEX_ITAR,
    "us person": "Core Requirements\n- U.S. Person required",
    "clearance": "Requirements\n- This position requires successfully obtaining and maintaining a Top Secret security clearance "
                 "as a condition of employment",
    "citizens": "U.S. citizenship is required to access classified information.",
}
WORK_AUTH_KEEP = {
    "license": "If access to export-controlled technology or source code is required for performance of job duties, it is within "
               "Employer's discretion whether to apply for a U.S. government license for such positions.",
    "legal status": "To comply with U.S. export control laws and regulations, candidates for this role may need to meet certain "
                    "legal status requirements as provided in those laws and regulations.",
    "preferred heading": "Preferred Requirements\n- Active US security clearance or eligibility and willingness to obtain a US "
                         "security clearance",
    "beneficial": "- Active US security clearance, or eligibility and willingness to obtain a US security clearance is beneficial, "
                  "but not necessary",
    "differential": "Those with an active clearance will receive a 10% differential, up to an additional $10,000 annually.",
}


def test_jobs_f1_cant_hold_are_skipped(cfg):
    jobs = [job(f"Software Engineer ({k})", f"Build Python services.\n{t}") for k, t in {**WORK_AUTH_SKIP, **WORK_AUTH_KEEP}.items()]
    out = prefilter(jobs, cfg)
    assert kept_titles(out) == [f"Software Engineer ({k})" for k in WORK_AUTH_KEEP]
    reasons = {j.title: r for j, r in out.filtered}
    assert reasons["Software Engineer (itar)"] == "dealbreaker: us_person"
    assert reasons["Software Engineer (clearance)"] == "dealbreaker: clearance"


def test_clearance_skips_only_when_required(cfg):
    out = prefilter([job("Software Engineer, Required", WORK_AUTH_SKIP["clearance"]),
                     job("Software Engineer, Preferred", WORK_AUTH_KEEP["preferred heading"])], cfg)
    assert kept_titles(out) == ["Software Engineer, Preferred"]


def test_only_explicit_cpt_opt_exclusions_skip(cfg):
    from jobpipe.pipeline.prefilter import NO_CPT_OPT
    assert all(NO_CPT_OPT.search(t) for t in SKIP_PHRASES)
    assert not any(NO_CPT_OPT.search(t) for t in KEEP_PHRASES)
    out = prefilter([job("Software Engineer", "We are unable to sponsor visas."),
                     job("Backend Engineer", "This role is not eligible for CPT/OPT.")], cfg)
    assert kept_titles(out) == ["Software Engineer"]
    assert "visa:no_sponsorship" in out.kept[0].flags  # kept, but you can see it



RETURN = "Python services. You must be returning to school after the internship."


def test_internships_needing_a_return_after_graduation_are_skipped(cfg):
    # A candidate who graduates in May 2027 (timeline.fulltime_graduation): a summer intern can't go back to school
    # afterwards, but a spring intern returns to finish.
    cfg = cfg.model_copy(update={"timeline": cfg.timeline.model_copy(update={"fulltime_graduation": "2027-05"})})
    skip = [job("Software Engineer Intern, Summer 2027", RETURN),
            job("Software Engineer Intern", "Python. You need at least one semester remaining after the internship."),
            job("Software Engineering Intern", "Python, Summer 2027. Must be continuing in the same course of study "
                "following the completion of the internship.")]
    keep = [job("Software Engineer Intern, Summer 2027"),
            job("Machine Learning Intern (Fall 2027)", "Python services."),
            job("Software Engineer Co-op, Spring 2027", RETURN),
            job("Software Engineer Intern", "Python, Spring or Summer 2027. You must be returning to school after it."),
            job("Software Engineer, New Grad", RETURN)]
    out = prefilter(skip + keep, cfg)
    assert kept_titles(out) == [j.title for j in keep]
    assert all(r == "dealbreaker: return_to_school" for _, r in out.filtered)

