from jobpipe.profile_index import bullet_id, build_index, load_profile, skill_item_ok, split_atoms
from tests.conftest import FIXTURES


def test_bullet_ids_are_stable_and_change_with_text():
    a = bullet_id("rec", "Built a thing.")
    assert a == bullet_id("rec", "Built a thing.") == bullet_id("rec", "  Built a thing.  ")
    assert a != bullet_id("rec", "Built a different thing.")
    assert a.startswith("rec#")


def test_index_has_records_bullets_and_atoms(profile):
    assert profile.records["acme-intern"].dates == "Jan 2026 -- Apr 2026"
    assert len(profile.bullets) == 6
    assert {"ec2", "s3", "aws", "linux/unix", "rag", "embeddings", "chromadb"} <= profile.atoms


def test_llm_view_hides_contact_details_and_origin(profile):
    view = profile.llm_view()
    assert "test.person@example.com" not in view
    assert "555" not in view
    assert "Testland" not in view
    assert "acme-intern#" in view  # bullet IDs are included


def test_split_atoms():
    assert split_atoms("AWS (EC2, ALB)") == ["AWS (EC2, ALB)", "EC2", "ALB", "AWS"]
    assert "RBAC" in split_atoms("Role-Based Access Control (RBAC) / authentication")


def test_skill_items(profile):
    assert skill_item_ok("AWS (EC2, S3)", profile.atoms)
    assert skill_item_ok("LLMs & RAG", profile.atoms)
    assert not skill_item_ok("Kafka", profile.atoms)
    assert not skill_item_ok("AWS (EC2, Lambda)", profile.atoms)


def test_profile_hash_changes_with_content(tmp_path):
    p = tmp_path / "p.yaml"
    p.write_text((FIXTURES / "profile.yaml").read_text())
    v1 = load_profile(path=p).version
    p.write_text(p.read_text().replace("3,000+", "3,001+"))
    assert load_profile(path=p).version != v1


def test_one_profile_file_with_a_ci_override(cfg, monkeypatch, tmp_path):
    from jobpipe.profile_index import resolve_profile_path
    monkeypatch.delenv("JOBPIPE_PROFILE", raising=False)
    assert resolve_profile_path(cfg) == FIXTURES / "profile.yaml"
    ci_copy = tmp_path / "from-secret.yaml"
    ci_copy.write_text((FIXTURES / "profile.yaml").read_text())
    monkeypatch.setenv("JOBPIPE_PROFILE", str(ci_copy))
    assert resolve_profile_path(cfg) == ci_copy
