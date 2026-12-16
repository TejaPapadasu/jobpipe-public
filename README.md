# jobpipe

A personal, read-only job-search pipeline, built with Claude Code:
- It pulls postings from the job boards of the companies in config.yaml, Simplify's lists, JSearch and job-alert emails. Every company is treated the same, and jobs are ranked by fit score.
- It filters them for free, screens them with Claude on your Enterprise seat, and tailors one-page LaTeX resumes only when it helps.
- It drafts application answers, then fills a Google Sheet and pings your phone.

**You review everything and apply yourself; it never submits anything.**

The pipeline map is in [docs/PIPELINE.md](docs/PIPELINE.md), the design notes are in [docs/DESIGN.md](docs/DESIGN.md), and the original build prompt is [docs/SPEC.md](docs/SPEC.md).

**This is a public copy for reading.** It holds no personal data: the profile, Sheet and Drive IDs and secrets live outside git, the example files (`condensed_bullets.yaml`, `resume_variants.yaml`, the resume in `ReferenceResumeStyle/`) use a made-up person, and the GitHub Actions workflows sit in `examples/github-workflows/`, where GitHub never runs them.

**Your profile:** `profile.yaml` holds your experience, projects, skills and education, and is the only source of facts for resumes and answers. Keep it out of git (`/profile.yaml` is gitignored) and point `profile.path` in `config.yaml` at it. `tests/fixtures/profile.yaml` shows the format.

## Quick start (local)

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/jobpipe check-config
```

```bash
JOBPIPE_PROFILE=tests/fixtures/profile.yaml .venv/bin/jobpipe run --dry-run --source fixture --show-filtered
```

```bash
.venv/bin/jobpipe run --source anthropic --limit 5
```

- **First run:** if Google isn't set up yet, rows go to `out/sheet/*.csv` and PDFs to `out/`.
- **Needs:** tectonic (resumes) and the Claude Code CLI, logged in with your Enterprise seat.

## One-time setup

### 1. Google Sheet, Drive and Gmail (about 15 minutes)

1. **Create a project** at <https://console.cloud.google.com>, for example "jobpipe".
2. **Enable three APIs** under APIs & Services → Library: Google Sheets API, Google Drive API and Gmail API.
3. **Configure the OAuth consent screen:**
   - User type: External. App name: jobpipe. Add your Gmail as a test user.
   - Scopes: `.../auth/drive.file` and `.../auth/gmail.readonly`.
   - **Click "Publish app"** so the status is *In production*. Otherwise the refresh token expires every 7 days.
   - Publishing needs a homepage and a privacy policy URL on the Branding page, with their domain under Authorized domains; a small GitHub Pages site works. Leave the logo empty: a logo makes Google require verification.
   - Google will say the app is unverified. That's fine for a personal app.
4. **Create a client:** Credentials → Create credentials → OAuth client ID → **Desktop app**. Put the ID and secret into `.env`:
   ```
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   ```
5. **Grant access:**
   ```bash
   .venv/bin/jobpipe google-auth
   ```
   - **What happens:** this opens Google's consent page in your browser, then saves `GOOGLE_REFRESH_TOKEN` to `.env`.
   - **On the "unverified app" page:** choose Advanced → Go to jobpipe.
6. **Create the Sheet and folder:**
   ```bash
   .venv/bin/jobpipe google-setup
   ```
   This creates the Sheet with its tabs, the status dropdown and the Apply these first view, plus the private Drive folder. It prints both IDs.
7. **Turn it on in `config.yaml`:**
   - Under `google:`, set `enabled: yes` and add `sheet_id` and `drive_folder_id`.
   - Under `gmail:`, set `enabled: yes`.

### 2. Job alerts

- **LinkedIn:** in LinkedIn, create job alerts that are emailed to your Gmail.
- **Official company alerts:** subscribe on the careers sites of the companies with `ats: alerts_only` in `config.yaml`: Microsoft, Google, Apple, Amazon, Meta, Netflix, Tesla, Oracle, X, The Boring Company, Citadel, Citadel Securities and NVIDIA.
- **Parser tuning:** export 2 or 3 alert emails as `.eml` files into `tests/fixtures/` so the parsers can be tuned to the real formats.

### 3. Simplify lists (on by default, no setup)

Simplify's curated Summer 2027 internship and new-grad lists on GitHub are read for free (no key). They cover most big-company internships, including most of the companies in config.yaml that otherwise come only from alert emails. Turn them off with `simplify.enabled: no`.

### 3b. JSearch (optional, broad discovery)

1. Subscribe to JSearch on RapidAPI (free tier) and put the key in `.env` as `JSEARCH_API_KEY=...`.
2. Calls are capped by `jsearch.max_calls_per_run` and `jsearch.monthly_call_budget`.

### 4. Phone notifications (ntfy)

1. Install the ntfy app and subscribe to a long, random topic name. Treat it as a secret.
2. Set `NTFY_TOPIC=...` in `.env` and `notify.enabled: yes` in `config.yaml`.
3. Send a test:
   ```bash
   .venv/bin/jobpipe notify-test
   ```

### 5. GitHub Actions (runs on a schedule)

The workflows are in `examples/github-workflows/`. To use them, copy them into `.github/workflows/` of your own **private** copy: in a public repo, Actions logs are public.

1. **Create the repo:** on github.com, create an empty **private** repo named `jobpipe`.
2. **Make a seat token:**
   ```bash
   claude setup-token
   ```
   The token uses your Enterprise seat, never an API key.
3. **Add Actions secrets** (Settings → Secrets and variables → Actions):

   | Secret | Where it comes from |
   |---|---|
   | `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token` |
   | `PROFILE_YAML` | your `profile.yaml` (see step 5) |
   | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` | your `.env` |
   | `JSEARCH_API_KEY` | RapidAPI (optional) |
   | `NTFY_TOPIC` | your topic name |

4. **Workflows:**
   - `full-run.yml` runs `jobpipe run` every 4 hours, at 17 minutes past 02, 06, 10, 14, 18 and 22 UTC (GitHub may start a scheduled run late). Runs are never scheduled closer than 60 minutes apart (`schedule.min_poll_minutes`).
   - `prune.yml` runs `jobpipe prune-sheet --apply` once a day at 12:47 UTC, before the first full run.
   - They share a lock, so runs never overlap.
   - **Schedule switch:** the schedules run only while the repo variable `JOBPIPE_SCHEDULE` is `on`:
     ```bash
     gh variable set JOBPIPE_SCHEDULE --body on    # off: --body off
     ```
   - **Test runs:** Actions → a workflow → Run workflow, with arguments such as `run --dry-run` or `run --limit 2`. Or:
     ```bash
     gh workflow run full-run.yml -f args="run --dry-run"
     ```
   - Avoid local `jobpipe run` while a CI run is going; both write the same Sheet.
5. **Keep the CI profile current:** the repo holds no copy of your profile, so CI reads it from the `PROFILE_YAML` secret. After editing your `profile.yaml`, update the secret:
   ```bash
   gh secret set PROFILE_YAML < profile.yaml
   ```

## Day to day

- **Where to look:** open the Sheet's **Apply these first** tab, which lists jobs by fit score, highest first; jobs without a fit score (unreadable postings) come last.
- **Applied:** tick **mark applied** (column A) on the Apply these first tab, or the `applied` checkbox next to the title in All Jobs; both mark the same job. That row is never reprocessed or overwritten, drops out of the list and survives `prune-sheet`. To undo, untick it in All Jobs.
  - **One-time setup for the list's checkbox:** in the Sheet, open Extensions → Apps Script, replace the code with the contents of `jobpipe/sinks/apply_list.gs`, and click Save. It needs no permissions; it can only edit this Sheet. Don't type anything else into the list tab: it's a formula, and an edit inside it blanks the whole list.
- **Statuses:** set `status` to Reviewing, Applied and so on. Your `status`, `notes` and `applied` are never overwritten, and Applied or Not interested rows are never reprocessed.
- **Answers:** only technical questions are drafted, such as "your top two accomplishments" or "what exceptional work have you done?". Name, links, visa, dates, location, "why us" and demographic questions are left to you.
  - They appear in the Answer Drafts tab, one per cell. A row set to **Reviewing** gets drafts on the next run if it has none.
  - `NEEDS YOU` means your profile lacks the facts, or the draft failed the truth check.
- **Your city:** every resume shows your city (`identity.location` in profile.yaml) on the contact line, and an entry's `city` from profile.yaml in place of its location, whatever the job's location. Without `identity.location`, no resume is made.
- **Short bullets:** resume bullets are one line, except up to 3 that may run two. Their short versions live in `condensed_bullets.yaml`; you can edit any of them (edits are truth-checked again), and an edited profile bullet gets a new short version on the next run.
- **Full postings only:** fit scores, resumes and answers come from each posting's full text, read from its page. If a page can't be read (Meta, Tesla, LinkedIn-only alerts), there's no fit score: the job gets the base resume and a `no_posting_text` flag, and jobpipe tries again later.
- **Fresh jobs only:** postings older than 2 days are ignored, whatever the company or source. Rows already in the Sheet for postings past that limit, or no longer open, are deleted once a day by the `prune.yml` workflow (`jobpipe prune-sheet --apply`; without `--apply` it only reports). Rows you've worked on are kept.
- **One-off commands:**
  - `jobpipe screen-one <url>` screens one job.
  - `jobpipe tailor-one <url>` builds one tailored resume.
  - For a posting you copied instead, save it to a file: `jobpipe tailor-one --text posting.txt --title "Software Engineer" --company "Example Co"`. The PDF lands in `out/manual/`.
  - `jobpipe answers-one <url>` drafts one job's technical answers.
  - `jobpipe detect-ats <careers url>` helps add a company.
  - `jobpipe rebuild-resumes` lists the open rows (not applied, not Not interested) whose resumes would be redone after a profile or layout change; `--apply` rebuilds them and updates their links. Resumes you've applied with are never touched.

## Cost

- **Claude:** every call runs on your Enterprise seat, so there are no per-token charges. The Run Log tab shows an API-equivalent estimate so you can see usage.
  - A screen takes about 11k input tokens (Haiku).
  - A tailored resume takes about 30k tokens (Opus 5.5, high effort).
  - Technical answers take about 20k tokens and 45 s per job (Opus 5.5, high effort).
- **Caps per run:** up to 80 jobs are screened (`screen.max_screen_per_run`); the rest wait, unwritten, for the next run. Up to 15 are tailored (`screen.max_tailor_per_run`), highest fit first; the rest get the base resume now and a tailored one on a later run.
- **Tailoring:** a job scored under 40 (`screen.skip_threshold`) goes to Skipped Jobs, whatever the company. With `screen.tailor_all: yes` (a trial since 2026-10-31) every job that passes the screen is tailored; at today's volume that's about 13 Opus calls a day. Set it to `no` to tailor only when the base resume falls short.
- **Base resumes:** Opus tailors each of the 4 base resumes to its role family once per profile version (4 calls).
- **JSearch:** free tier, with the monthly budget set in config.
- **Google, ntfy and GitHub Actions:** free at this volume.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `invalid_grant` from Google | The consent screen is still in Testing, or access was revoked. Publish the app, then run `jobpipe google-auth` again and update the secret |
| "Run stopped: the Claude CLI login expired" | Locally: run `claude auth login`. In CI: run `claude setup-token` again and update `CLAUDE_CODE_OAUTH_TOKEN`. The run writes nothing half-done, so the next run picks everything up |
| `invalid_grant` after about a week | The consent screen is still in Testing, so the refresh token expired. Run `jobpipe google-auth` again, or publish the app |
| A source shows "disabled" in Runs | The site blocked jobpipe or robots.txt changed. Check the reason in the Run Log tab. To retry, run `jobpipe reset-source <name>` and delete its `disabled:` row in `_state` |
| No PDFs | Check that `tectonic --version` works. The first compile downloads its packages |
| Config error | `jobpipe check-config` names the exact key. Switches take only 1, 0, yes or no |
