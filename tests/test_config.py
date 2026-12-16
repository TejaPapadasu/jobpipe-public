import pytest

from jobpipe.config import ConfigError, load_config
from tests.conftest import ROOT


def write(tmp_path, text, taxonomy=None):
    (tmp_path / "config.yaml").write_text(text)
    (tmp_path / "role_taxonomy.yaml").write_text(taxonomy or (ROOT / "role_taxonomy.yaml").read_text())
    return tmp_path / "config.yaml"


BASE = """
role_types: {general_swe: %s, backend: 0}
seniority_levels: {internship: yes, senior: no}
timeline: {internship_earliest_start: "2027-01", internship_graduation: "2027-08", fulltime_earliest_start: 2027-05-03, fulltime_graduation: "2027-05"}
"""


@pytest.mark.parametrize("value,expected", [("1", True), ("0", False), ("yes", True), ("no", False), ("Yes", True)])
def test_flags_accept_1_0_yes_no(tmp_path, value, expected):
    cfg = load_config(write(tmp_path, BASE % value))
    assert cfg.role_types["general_swe"] is expected


@pytest.mark.parametrize("value", ["true", "false", "2", "maybe", "on"])
def test_flags_reject_anything_else(tmp_path, value):
    with pytest.raises(ConfigError) as e:
        load_config(write(tmp_path, BASE % value))
    assert "role_types.general_swe" in str(e.value) and "1, 0, yes or no" in str(e.value)


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(write(tmp_path, BASE % "1" + "\nscreen: {skip_treshold: 40}\n"))


def test_role_not_in_taxonomy(tmp_path):
    with pytest.raises(ConfigError, match="not in role_taxonomy.yaml"):
        load_config(write(tmp_path, BASE.replace("backend: 0", "made_up_role: 1") % "1"))


def test_threshold_range(tmp_path):
    with pytest.raises(ConfigError, match="screen.skip_threshold"):
        load_config(write(tmp_path, BASE % "1" + "\nscreen: {skip_threshold: 140}\n"))


def test_runs_never_closer_than_60_minutes(tmp_path):
    with pytest.raises(ConfigError, match="min_poll_minutes"):
        load_config(write(tmp_path, BASE % "1" + "\nschedule: {min_poll_minutes: 30}\n"))


def test_company_needs_locator(tmp_path):
    with pytest.raises(ConfigError, match="needs board_token"):
        load_config(write(tmp_path, BASE % "1" + "\ncompanies: [{name: Acme, ats: greenhouse}]\n"))


def test_repo_config_is_valid():
    cfg = load_config(ROOT / "config.yaml")
    assert len(cfg.companies) == 26 and cfg.company("xAI") is None  # xAI's board was removed 2026-12-15
    assert cfg.company("NVIDIA").ats == "alerts_only"
    assert cfg.company("Meta") is not None
    assert cfg.selected_seniority == {"internship", "co_op", "new_grad_entry", "residency_fellowship"}
