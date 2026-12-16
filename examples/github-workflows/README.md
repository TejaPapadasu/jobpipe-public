# Example GitHub Actions workflows

GitHub runs workflows only from `.github/workflows/`, so these never run here. To schedule jobpipe, copy them into `.github/workflows/` of your own **private** repo: in a public repo, Actions logs are public, and a run's log shows the jobs it found.

- `full-run.yml`: `jobpipe run` every 4 hours (keep its cron lines in sync with `schedule.full_run_cron`; a test checks it).
- `prune.yml`: `jobpipe prune-sheet --apply` once a day.
- `_run.yml`: the shared job both call. It installs the Claude Code CLI and tectonic, and writes `profile.yaml` from the `PROFILE_YAML` secret.

Schedules run only while the repo variable `JOBPIPE_SCHEDULE` is `on`. Secrets are listed in the main README (step 5).
