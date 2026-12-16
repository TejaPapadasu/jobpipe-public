import re
from pathlib import Path

from jobpipe.config import load_config

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / "examples" / "github-workflows"  # examples only: GitHub never runs them from here


def crons(name):
    return re.findall(r'cron:\s*"([^"]+)"', (WORKFLOWS / name).read_text())


def test_full_run_cron_matches_config():
    assert crons("full-run.yml") == load_config(ROOT / "config.yaml").schedule.full_run_cron


def test_runs_are_never_closer_than_an_hour():
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.schedule.min_poll_minutes >= 60
    times = sorted(int(h) * 60 + int(m) for c in crons("full-run.yml") for m, h in [c.split()[:2]])
    assert all(m.isdigit() for c in crons("full-run.yml") for m in [c.split()[0]])  # a fixed minute: never "every minute"
    gaps = [b - a for a, b in zip(times, times[1:])] + [times[0] + 24 * 60 - times[-1]]
    assert min(gaps) >= cfg.schedule.min_poll_minutes


def test_workflows_never_print_secrets_and_share_a_lock():
    for name in ("full-run.yml", "prune.yml"):
        assert "group: jobpipe" in (WORKFLOWS / name).read_text()
    shared = (WORKFLOWS / "_run.yml").read_text()
    assert "echo $" not in shared and "set -x" not in shared


def test_ci_reads_the_profile_from_a_secret_not_the_repo():
    shared = (WORKFLOWS / "_run.yml").read_text()
    assert "secrets.PROFILE_YAML" in shared and "JOBPIPE_PROFILE" in shared
    assert not (ROOT / "profile.yaml").exists() or "profile.yaml" in (ROOT / ".gitignore").read_text()


def test_schedules_wait_for_the_switch_and_args_go_through_env():
    for name in ("full-run.yml", "prune.yml"):
        text = (WORKFLOWS / name).read_text()
        assert "vars.JOBPIPE_SCHEDULE == 'on'" in text and "workflow_dispatch" in text
    shared = (WORKFLOWS / "_run.yml").read_text()
    assert "run: jobpipe ${{" not in shared and "jobpipe $ARGS" in shared


def test_the_sheet_is_pruned_once_a_day():
    (cron,) = crons("prune.yml")
    minute, hour, *rest = cron.split()
    assert minute.isdigit() and hour.isdigit() and rest == ["*", "*", "*"]  # once a day
    assert "'prune-sheet --apply'" in (WORKFLOWS / "prune.yml").read_text()


def test_token_shape_never_reveals_the_token():
    from jobpipe.cli import token_shape

    good = "sk-ant-oat01-" + "a" * 90
    assert token_shape(good).startswith("format ok") and "aaaa" not in token_shape(good)
    assert "line breaks" in token_shape(good[:50] + "\n" + good[50:])
    assert "cut short" in token_shape(good[:60])


def test_this_public_copy_runs_no_workflows():
    # Actions logs in a public repo are public: the workflows ship as examples only.
    assert not (ROOT / ".github" / "workflows").exists()
