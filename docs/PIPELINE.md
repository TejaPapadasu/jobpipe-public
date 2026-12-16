# jobpipe pipeline

The living map of the whole system: every source, stage, sink and safety checkpoint, plus whether it's built and live.

**Last updated:** 2026-12-16 (public copy: personal data removed, workflows moved to `examples/github-workflows/`). Statuses describe the author's private deployment: all phases (1–8) are built and tested; live there: GitHub Actions, screening, tailoring, answer drafting, real ATS boards, the Google Sheet, Drive and Gmail alerts. JSearch and ntfy need credentials.

> **Keep this file current.** A change that adds, removes, renames or rewires a source, stage, sink, checkpoint, workflow, data store or CLI command updates this file in the same commit, and so does any change to a component's status. Update the diagram, the component table, the "Last updated" line and the change log. `tests/test_pipeline_doc.py` fails if a module is missing from the table. The rule lives in `CLAUDE.md`.

## Diagram

```mermaid
flowchart TD
  classDef built fill:#dcfce7,stroke:#16a34a,color:#052e16
  classDef setup fill:#fef9c3,stroke:#ca8a04,color:#422006
  classDef off fill:#f1f5f9,stroke:#94a3b8,color:#334155
  classDef you fill:#fde68a,stroke:#d97706,color:#451a03

  subgraph TRIGGERS["Triggers"]
    CLI["jobpipe CLI<br/>run, backfill, check-config<br/>screen-one, tailor-one, answers-one, build-base<br/>detect-ats, google-auth, google-setup, notify-test<br/>prune-sheet, rebuild-resumes, reset-source"]
    GHA["GitHub Actions, in a private copy<br/>examples/github-workflows<br/>full run every 4 hours<br/>Sheet prune daily<br/>schedules only while JOBPIPE_SCHEDULE is on<br/>one shared lock, state cache"]
  end

  subgraph INPUTS["Inputs, read-only"]
    CONFIG["config.yaml + role_taxonomy.yaml<br/>+ resume_variants.yaml"]
    SECRETS[".env locally, Actions secrets in CI"]
    PROFILE["profile.yaml<br/>outside git<br/>CI: PROFILE_YAML secret"]
  end

  subgraph CORE["Core"]
    CFG["config.py<br/>strict 1/0/yes/no, unknown keys rejected"]
    ORCH["pipeline/run.py orchestrator<br/>every company equal, entry-level first<br/>highest fits tailored first, caps<br/>one failure never stops the run"]
    PIDX["profile_index.py<br/>bullet IDs from text hashes, skill atoms<br/>LLM view without phone, email, origin"]
    STATE[("state.py: SQLite cache<br/>durable keys mirrored to _state tab")]
  end

  subgraph GUARDS["Checkpoints, every call goes through one"]
    SAFE["net/safe_http.py<br/>no LinkedIn, no apply endpoints, POST allowlist<br/>RFC 9309 robots.txt, per-host delay, backoff"]
    GATEWAY["llm/gateway.py + claude_code.py<br/>tool-less claude -p on the Enterprise seat<br/>schema-checked JSON, retry with feedback"]
    TRUTH["pipeline/truth_check.py<br/>numbers, tech, acronyms, IDs, skills<br/>must trace to profile.yaml"]
  end

  subgraph SOURCES["Sources · base.py interface · registry.py"]
    ATS["Greenhouse, Lever, Ashby<br/>13 company boards, live"]
    WORKDAY["Workday career sites<br/>NVIDIA ready: US listing newest first<br/>off after a 429, retry gently"]
    CUSTOM["Eightfold career sites<br/>Microsoft API checked, off until enabled"]
    SIMPLIFY["Simplify lists<br/>Summer 2027 internships + new grad<br/>free GitHub JSON, daily"]
    JSEARCH["JSearch<br/>rotating queries, cache, monthly budget"]
    GMAIL["Gmail alerts, live<br/>LinkedIn + company parsers"]
    FIXTURE["Fixture source<br/>dry runs and tests"]
  end

  NORM["Normalize + dedupe + seen-check<br/>stable job_id, ATS copy wins<br/>too old, any source: ignored (2 days)"]
  PRE["Role match + prefilter<br/>taxonomy + other-discipline guard<br/>seniority, location, visa dealbreaker regex<br/>work authorization (ITAR, citizens only, clearance)<br/>internships needing a return to school<br/>same rules for every company"]
  SKIPPED[("Skipped Jobs tab<br/>prefilter + screen skips")]
  HYDRATE["Read the full posting · sources/posting.py<br/>board APIs, Oracle API, JSON-LD, page text<br/>only after the free filters; LinkedIn never fetched"]
  SCREEN["Claude screen · Haiku 5.5<br/>fit + flags + timing, code decides<br/>fit under 40: skipped, any company"]
  CONDENSE["Short bullets · Opus 5.5<br/>one-line versions, truth-checked<br/>cached in condensed_bullets.yaml"]
  BASE["Base resume · Opus 5.5<br/>4 variants, each tailored to its role family<br/>once per profile version<br/>your city on every resume"]
  TAILOR["Tailor · Opus 5.5<br/>ID-referenced plan, code assembles<br/>house style, tectonic, one page"]
  ANSWERS["Technical question drafts · Opus 5.5<br/>name, visa, dates, EEOC dropped in code<br/>no fact beyond profile.yaml"]
  REVIEW["Review pass<br/>rows set to Reviewing get drafts"]
  DRIVE[("Google Drive<br/>private PDFs, monthly folders")]
  SHEET[("Google Sheet<br/>Apply these first (mark applied), All Jobs,<br/>Answer Drafts, Skipped Jobs, Run Log, _state<br/>CSV fallback in out/sheet")]
  NTFY["ntfy push<br/>fit 80+ at once, baseline summary<br/>others batched, quiet hours"]
  YOU(["You review and apply yourself<br/>the system never submits"])

  subgraph FOUNDATION["Foundation"]
    REPO["Repo + docs<br/>CLAUDE.md, docs/SPEC, DESIGN, PIPELINE, README"]
    TESTS["Tests: about 180 pytest cases<br/>network guard, recorded fixtures, no live calls"]
  end

  CLI --> ORCH
  GHA --> ORCH
  CONFIG --> CFG
  SECRETS --> CFG
  CFG --> ORCH
  PROFILE --> PIDX
  STATE <--> ORCH
  ORCH --> SOURCES
  SAFE -.-> SOURCES
  SOURCES -->|Job| NORM
  NORM -->|Job| PRE
  PRE -->|filtered out| SKIPPED
  PRE -->|Job| HYDRATE
  HYDRATE -->|full text| SCREEN
  HYDRATE -->|unreadable: no fit score| BASE
  SCREEN -->|skip| SKIPPED
  SCREEN -->|base| BASE
  SCREEN -->|tailor| TAILOR
  SCREEN -->|fit ok| ANSWERS
  TAILOR -.->|truth_check fails twice| BASE
  TRUTH -.-> TAILOR
  TRUTH -.-> CONDENSE
  CONDENSE -.-> BASE
  CONDENSE -.-> TAILOR
  TRUTH -.-> ANSWERS
  GATEWAY -.-> SCREEN
  GATEWAY -.-> TAILOR
  GATEWAY -.-> ANSWERS
  PIDX -.-> GATEWAY
  BASE -->|PDF| DRIVE
  TAILOR -->|PDF| DRIVE
  DRIVE -->|link| SHEET
  ANSWERS -->|Question, Answer| SHEET
  SHEET --> REVIEW
  REVIEW --> ANSWERS
  SHEET --> NTFY
  SHEET --> YOU
  NTFY --> YOU
  YOU ~~~ FOUNDATION

  class CLI,GHA,SECRETS,CONFIG,CFG,ORCH,PIDX,STATE,SAFE,GATEWAY,TRUTH,ATS,SIMPLIFY,FIXTURE,NORM,PRE,SKIPPED,HYDRATE,SCREEN,CONDENSE,BASE,TAILOR,ANSWERS,REVIEW,REPO,TESTS,GMAIL,DRIVE,SHEET built
  class JSEARCH,NTFY setup
  class WORKDAY,CUSTOM off
  class PROFILE,YOU you
```

**Colours:**
- **Green:** built, tested, and verified live where possible.
- **Yellow:** built and tested with recorded fixtures; needs credentials or setup to go live.
- **Grey:** built and tested, but switched off until enabled in config.
- **Amber:** the candidate, and the candidate's own files.

**Arrows:** solid arrows are the path a job takes; dashed arrows are support and safety wiring. Arrow labels name the `models.py` type that travels on them.

## Components

Every module under `jobpipe/` appears here by path; `tests/test_pipeline_doc.py` enforces it.

| Component | Module or file | Status | Notes |
|---|---|---|---|
| CLI | `jobpipe/cli.py` | built | **Commands:** `run`, `backfill`, `check-config`, `screen-one`, `tailor-one`, `answers-one`, `build-base`, `detect-ats`, `google-auth`, `google-setup`, `notify-test`, `prune-sheet`, `rebuild-resumes`, `reset-source`. `screen-one`, `tailor-one` and `answers-one` take a job URL, or a pasted posting with `--text FILE --title ...` |
| Config | `jobpipe/config.py`, `config.yaml`, `role_taxonomy.yaml`, `resume_variants.yaml` | built | Only `1/0/yes/no`; unknown keys rejected. `candidate.work_authorization` for the screen. `screen.skip_threshold` (40) and caps `max_screen_per_run` (80) / `max_tailor_per_run` (15) for every company; `schedule.min_poll_minutes` (60). `screen.tailor_all` (on, trial). No dream companies since 2026-12-15. Each resume variant has a role-family `target` and `focus` |
| Models | `jobpipe/models.py` | built | Job, ScreenResult, Decision, TailorPlan, Question, Answer, RunStats |
| Logging | `jobpipe/log.py` | built | Run ID on every line; secrets, emails and phone numbers redacted |
| Profile index | `jobpipe/profile_index.py` | built | **Reads:** the one profile, `profile.path`, kept out of git (in CI, a copy from the `PROFILE_YAML` secret via `JOBPIPE_PROFILE`). **Builds:** bullet IDs from text hashes and skill atoms. **Privacy:** the LLM view has no phone, email or origin |
| Local state | `jobpipe/state.py` | built | Thread-safe SQLite cache, kept between CI runs with actions/cache. Health, baselines, JSearch usage and Drive links are mirrored to `_state` |
| SafeHttp | `jobpipe/net/safe_http.py` | built | **Blocks:** LinkedIn hosts and redirects, apply-like URLs, ATS API writes. **Writes:** non-GET only by allow rule. **robots.txt:** RFC 9309 longest match. **Politeness:** per-host delay, Retry-After |
| LLM gateway | `jobpipe/llm/gateway.py` | built | Schema-checked output; retries once with the problems fed back |
| Seat backend | `jobpipe/llm/claude_code.py` | built, live | `claude -p --restricted --tools "" --strict-mcp-config --no-session-persistence --json-schema`, run in an empty temp dir. The init event must list only StructuredOutput. API keys and pipeline secrets are stripped from its environment. An expired login stops the run cleanly |
| Mock backend | `jobpipe/llm/mock.py` | built | Dry runs and tests |
| Source interface | `jobpipe/sources/base.py`, `jobpipe/sources/registry.py` | built | Builds sources from config: company boards first, then Simplify, Gmail and JSearch; `--source` |
| Fixture source | `jobpipe/sources/fixture.py`, `jobpipe/data/sample_jobs.yaml` | built | Fictional jobs |
| ATS sources | `jobpipe/sources/greenhouse.py`, `jobpipe/sources/lever.py`, `jobpipe/sources/ashby.py` | built, live | 13 company boards (Databricks, Palantir, Snowflake and Optiver added 2026-11-05; xAI removed 2026-12-15 after its board started returning 404). Greenhouse questions via `?questions=true` |
| ATS detection | `jobpipe/sources/detect.py` | built | `detect-ats` handles URL patterns and page markers. Also fetches one job by URL |
| Posting reader | `jobpipe/sources/posting.py` | built, live | Before any Claude call, every job without its full text gets it from its link: Greenhouse/Lever/Ashby and Oracle Cloud APIs, else the page's JSON-LD JobPosting (Workday, Eightfold, Microsoft, Stripe...), the job data a React page embeds (Apple), or the page text (Amazon, SmartRecruiters, TikTok...). Through SafeHttp: robots.txt, delays, no LinkedIn. **Unreadable** (403, robots.txt, JavaScript-only pages such as Meta, LinkedIn alerts): no fit score, tailoring or answers; the job gets a base-resume row flagged `no_posting_text`, listed after every scored job (any company, since 2026-12-15; before, only dream jobs did and others went to Skipped Jobs). It is retried later, at most every 12 h; until then the row is left alone (no fetch, no rewrite) |
| Sheet pruning | `jobpipe/pipeline/prune.py` | built, live | Runs daily in CI (`prune.yml`, since 2026-11-23). `jobpipe prune-sheet` (dry run; `--apply` deletes): removes Jobs, Answers and Skipped rows for postings past the age limits or no longer open. Rows you changed (status, notes) are kept. Rows from alert emails, JSearch (never called here) or a board that failed to load are judged by the date they were found |
| Resume rebuild | `jobpipe/pipeline/rebuild.py` | built, live | `jobpipe rebuild-resumes` (lists; `--apply` rebuilds; `--job-id` picks rows), for after a profile or layout change. Open rows only: a row Teja applied to or marked Applied / Not interested keeps the resume that was sent. Tailored rows: posting read again, screened and tailored as in a run, new link and matched/missing written (fit and decision kept). Base rows: relinked to the current base PDF of their variant. Each row is found by job_id just before its write |
| Simplify lists | `jobpipe/sources/simplify.py` | built | Reads `listings.json` from SimplifyJobs' internship repo (terms set in `simplify.terms`) and new-grad repo (free, no key, cached 3 h). Open, recent postings only. Board links get the board's job ID, so they merge with direct polling. Postings are read by the posting reader after the free filters. Covers most of the alert-only companies in config.yaml, and NVIDIA (about 70 open listings, 2026-11-24) |
| JSearch | `jobpipe/sources/jsearch.py` | built, needs key | Queries rotate, responses are cached 12 h, and a monthly budget is enforced. Truncated results are upgraded to the ATS copy. LinkedIn links are stored, never fetched |
| Gmail alerts | `jobpipe/sources/gmail_alerts.py` | built, live | Pluggable parsers (LinkedIn, generic). The LinkedIn parser is tuned on real alerts (two card layouts; badges such as "Actively recruiting" stripped) |
| Eightfold adapter | `jobpipe/sources/eightfold.py` | built, live-tested, off | **Microsoft:** PCSX API; robots.txt allows `/api/pcsx`; the terms ban only AI-service scraping. **Details:** fetched lazily |
| Workday adapter | `jobpipe/sources/workday.py` | built, live-tested, off | **NVIDIA** is set up but off: a test burst of ~30 searches drew 429s from NVIDIA's Cloudflare, which kept refusing jobpipe for over 20 minutes; retry later, gently (config.yaml has the line). The one allowlisted POST (job search). Without search terms it reads the listing newest first (Workday sorts keyword searches by relevance, which buries new postings) and stops at the age limit, at most 200 a poll. `facets` applies the site's own filters by name (NVIDIA: United States). At least 4 s between requests: NVIDIA answered 429 to a quick burst. Posting dates from "Posted 3 Days Ago". Details fetched lazily |
| Orchestrator | `jobpipe/pipeline/run.py` | built, live | **Full postings only:** a job's posting is read before the screen; the visa check reruns on the full text. **Every company equal** (since 2026-12-15). **Age:** postings older than 2 days are ignored entirely, from every source; deferred or failed rows aren't retried past the limit. **Order:** entry-level first, clear role matches, newest first. **Limits:** up to `max_screen_per_run` screened, the rest wait unwritten for the next run; after screening, the highest fits are tailored, up to `max_tailor_per_run`, and the rest get a base resume flagged `tailor_deferred` and are tailored later. **Screen failures:** not written, so the next run tries again. **Filter skips:** rechecked every run for free, so a rule fix reaches them. **Skipped later:** a row that was waiting (say, on the tailor cap) and is skipped on its retry moves to Skipped Jobs: its All Jobs row and answers are deleted, unless Teja worked on it (status, notes, applied), in which case it stays and shows the skip. **Other:** review pass; dry runs write nothing |
| Normalize | `jobpipe/pipeline/normalize.py` | built | HTML to text, country and remote parsing, canonical URLs, stable IDs |
| Dedupe | `jobpipe/pipeline/dedupe.py` | built | Matches by ID, then company + title (+ city); the ATS copy wins, taking a posting date from another copy if it has none |
| Role match | `jobpipe/pipeline/roles.py` | built | Taxonomy synonyms plus an other-discipline guard (mechanical, hardware, designer, analyst...). An engineering title whose specialty names a software role ("Network Engineer - ML Infrastructure") is kept. Chip-design titles (verification, DFT, SoC, signal integrity) drop for free, so NVIDIA's don't use up screens. Ambiguous titles go to the screen |
| Prefilter | `jobpipe/pipeline/prefilter.py` | built | **Age:** `too_old`, the one age rule shared by the run, Simplify and `prune-sheet`. **Work-authorization rule:** skip only an explicit "no CPT/OPT / no F-1", citizens-only, ITAR / US persons only, or a clearance the role requires (line by line, so "preferred" or "beneficial" doesn't count); "no sponsorship" or "we may apply for an export license" is not a skip. **Return to school** (`dealbreakers.return_to_school`, since 2026-12-15): an internship or co-op whose posting requires returning to school afterwards ("returning to school", "at least one semester remaining") is skipped when its title (else posting) names no term before `timeline.fulltime_graduation`, or no term at all: the candidate can take it but will have graduated. One that starts before graduation is kept, since the candidate returns to school after it. Every company faces the same rules (every SpaceX posting has the ITAR block) |
| Claude screen | `jobpipe/pipeline/screen.py`, `jobpipe/prompts/screen.md` | built, live | Haiku 5.5, about 9 s and about 11k input tokens per job. Code applies the thresholds, the same for every company: a fit under `skip_threshold` (40), an unselected seniority, or a screen flag stating a work-authorization rule ("US citizenship required", "ITAR"; remarks about Teja such as "candidate is F-1" don't count) is a skip. A title the free filter couldn't place is skipped when the screen says it isn't one of your role types (Fire Protection Engineer, CAD Engineer). Other jobs want tailoring when the base resume falls short, or always while `tailor_all` is on; the orchestrator hands out the tailoring slots by fit. Only ever sees a full posting |
| Short bullets | `jobpipe/pipeline/condense.py`, `jobpipe/prompts/condense.md`, `condensed_bullets.yaml` | built, live | Bullets are one line (105 characters); at most 3 per resume may run two (210). Opus writes one-line and two-line versions of long profile bullets once per bullet text, truth-checked like tailored bullets, and saves them in a reviewable file. Hand edits are re-checked on load |
| Tailor | `jobpipe/pipeline/tailor.py`, `jobpipe/prompts/tailor.md` | built, live | Opus 5.5 (high effort) returns an ID-referenced plan, plus a ranked `extra` list of unused bullets to fill leftover space. Bullets in XYZ form, each entry's first bullet giving context. Code enforces the line limits. Also builds the base resumes: each variant tailored to its role family once per profile version (plan cached in state; the hand-picked variant is the fallback) |
| Truth check | `jobpipe/pipeline/truth_check.py`, `jobpipe/data/tech_lexicon.txt` | built | Catches fabricated skills, changed numbers, added tech, new acronyms and wrong IDs. **Numbers** must be in the bullet's own source. **Technologies and acronyms** may come from anywhere in the same record (its title, tools or other bullets): "Evaluated the RAG system" passes when another bullet of that project says RAG, but a tool from another project is still caught. Acronyms match whole words only. The same check covers short bullets. Also checks answer drafts |
| Render | `jobpipe/pipeline/render.py`, `jobpipe/templates/preamble.tex`, `ReferenceResumeStyle/teja/`, `docs/RESUME_STYLE.md` | built, live | Follows `docs/RESUME_STYLE.md`: the house style (since 2026-11-22), its preamble verbatim (drift test): Charter 10.5pt, `\entry`, `\project` (name and stack on one line, the job's technologies first), `\skillrow`. Skills right after Education; no bold in bullets; GPA when strong. **Project links** (since 2026-12-16): a project with a GitHub repo in profile.yaml shows a "GitHub" link at the right of its heading, and its stack shortens to keep the line. Every publication is listed (several share one item). One page by real page count without shrinking the font or margins: the lowest-ranked bullet is cut, then cut bullets that fit are put back; a page with room left is filled with more bullets from the shown entries (the plan's ranked `extra` first, at most 5 bullets per entry), so the bottom isn't left empty. Each bullet is a measuring `\jpitem`; one that spills a stray word or two onto another line gets its checked one-line version. **City on every resume** (since 2026-11-25): the candidate's city (`identity.location`) on the contact line and entry locations (an entry's `city` from profile.yaml in place of its location), whatever the job's location; a profile without a city makes no resume. One version of each base resume, `Jane_Doe_Resume_SWE.pdf`; LaTeX escaper |
| Answers | `jobpipe/pipeline/answers.py`, `jobpipe/prompts/answers.md` | built, live | Technical questions only (accomplishments, projects, fit). Common, demographic and agreement questions are dropped in code before any call. Opus 5.5 (high effort), about 45 s per job; a failing draft becomes NEEDS YOU without losing the others |
| Sheet layout | `jobpipe/sinks/table.py` | built | **Writes:** by header name, owned columns only; deletes rows only for jobs a later run skipped, never rows Teja worked on; `status`/`notes`/`applied` never written; a ticked `applied` box or status Applied / Not interested freezes the row; formula-safe cells. Run Log rows record the cutoff in use (`skip_threshold`). **Fallback:** CSV in `out/sheet` |
| Google Sheet | `jobpipe/sinks/sheets.py`, `jobpipe/sinks/apply_list.gs` | built, live | **Tabs:** Apply these first, All Jobs, Answer Drafts, Skipped Jobs, Run Log, and a hidden `_state`; a Sheet made before these names has its tabs renamed in place on the next run. RAW writes. `google-setup` makes the tabs, status dropdown, `applied` checkboxes (next to the title) and the Apply these first view (SORT/FILTER from column B: highest fit first, jobs without a fit score last; hides applied rows). It also deletes the retired `dream` columns (All Jobs, Skipped Jobs) and `dream_min_fit` (Run Log) once. **Mark applied:** column A of the list has checkboxes, sized each run to the number of jobs; `apply_list.gs`, an Apps Script Teja pastes into the Sheet once, copies a tick to the job's `applied` box in All Jobs and clears it, so each job stays one record |
| Google auth | `jobpipe/sinks/google_auth.py` | built, live | Desktop client, loopback + PKCE, `drive.file` + `gmail.readonly`. The consent screen is in production (unverified, one user), so the token no longer expires after 7 days. Google's required homepage and privacy policy can be a small GitHub Pages site |
| Google Drive | `jobpipe/sinks/drive.py` | built, live | Private folder created by the app, monthly subfolders. Base PDFs built before Drive was on get uploaded |
| Notifications | `jobpipe/sinks/notify.py` | built, needs topic | ntfy. Once per job (on insert); a fit of `notify_fit_threshold` (80) or more at once, other new rows batched; a source's first run sends one summary; health alerts; quiet hours hold everything |
| Workflows | `examples/github-workflows/full-run.yml`, `prune.yml`, `_run.yml` | built, live (private copy) | Examples only in this copy: GitHub runs workflows only from `.github/workflows/`, so copy them there in a private repo (Actions logs in a public repo are public). A full run every 4 hours (the hourly dream poll was dropped 2026-12-15; runs are never scheduled closer than 60 minutes) and a daily Sheet prune (12:47 UTC), with a shared concurrency lock. Schedules run only while the repo variable `JOBPIPE_SCHEDULE` is `on`; the Run workflow button always works and takes test arguments (passed through an env var). The profile comes from the `PROFILE_YAML` secret. Claude CLI (2.1.316) and tectonic installed, tectonic packages cached. About 1 minute of setup per run |
| Tests | `tests/` | built | About 180 cases. No live network; recorded Greenhouse/Lever/Ashby fixtures |

## Change log

This public copy starts with a fresh history; the change log lives in the author's private repo.
