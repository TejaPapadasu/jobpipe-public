# jobpipe design notes

These notes record how the build differs from `docs/SPEC.md` and why. Everything here was approved by Teja on 2026-10-26, or is a build-time fix in the same spirit.

## LLM: the Enterprise seat, not the API

- **How:** every Claude call is `claude -p` on an Enterprise seat. Locally that's the logged-in CLI; in CI it's `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`. The organization allows this. There is no API fallback.
- **Lockdown:**
  - Flags: `--restricted`, `--tools ""`, `--strict-mcp-config` with no servers, `--no-session-persistence`, `--json-schema`.
  - It runs from an empty temp directory, and `ANTHROPIC_API_KEY` is stripped from its environment.
  - The gateway refuses any session whose init event lists a tool other than StructuredOutput, which `--json-schema` adds.
- **Caching:** prompt caching happens inside the CLI. The per-call cost in the Run Log tab is the CLI's API-equivalent estimate, not a bill.

## Models (approved 2026-10-27)

- **Screen:** Haiku 5.5, low effort. It triages hundreds of jobs per run, and code applies the thresholds.
- **Tailoring and technical answers:** Opus 5.5, high effort. They decide what a recruiter reads, and there are only a few per run.

## Answers: technical questions only (approved 2026-10-27)

- **Kept:** open-ended questions about technical work, such as accomplishments, projects, skills and fit for the role.
- **Dropped in code, before any Claude call:** name, contact and links, visa and sponsorship, dates, location, GPA and scores, referrals, "why us", agreements and demographic questions. These are faster to answer by hand, so no presets are stored.
- **Second filter:** Claude can still return SKIP for a kept question that turns out not to be technical.
- **Checks:** every number and technology must trace to profile.yaml. The model is shown 90% of the character limit. A draft that fails twice becomes NEEDS YOU, and the other drafts are kept.

## Resumes: LaTeX in the reference style, not Typst

- **Style (approved 2026-10-31, a few weeks' trial; template switched 2026-11-22):** every rule is in `docs/RESUME_STYLE.md`. Since 2026-11-22 jobpipe uses Teja's house style (`ReferenceResumeStyle/teja/`: Charter 10.5pt, `\entry`/`\project`/`\skillrow`) instead of Jake's resume template: it is denser, reads better, puts the skills right after Education and shows each project's stack on its heading line. The bullet rules (one line, XYZ, context first, no stray words, truth-checked) carried over; bullets lost their bold, and a page that overflows loses a bullet instead of having its margins tightened.
- **Engine:** tectonic (XeTeX). The reference's two pdfTeX-only lines (`glyphtounicode`, `\pdfgentounicode`) are guarded so they are skipped; XeTeX writes Unicode text anyway, so the PDF stays ATS-readable. The output matches the reference PDF.
- **Bullets (approved 2026-10-31):** one line (at most 105 characters, of about 110 that fit); at most 3 per resume may run two lines (210), for the work that needs context. Base variants mark those under `long`; when tailoring, Opus picks them and code enforces the limits. Opus writes the short versions of long profile bullets once, truth-checked, into `condensed_bullets.yaml`. profile.yaml keeps the full text. No end periods, as in the reference.
- **Base resumes:** four variants (swe, ai-engineer, ml-engineer, robotics), defined in `resume_variants.yaml` by selection and order only, using profile.yaml bullets verbatim. Each is built once per profile version.
- **Tailoring:**
  - Claude returns an ID-referenced plan: record IDs, bullet source IDs plus rephrased text, skill rows and award IDs. Code copies org, title and dates verbatim.
  - `truth_check.py` rejects new numbers, new technologies, new acronyms, unknown IDs and skills not in the profile. A failed plan is retried once with the problems fed back; after that, the base resume is used.
- **One page:** enforced from the real page count. The font and margins never shrink (house style): the lowest-ranked bullet is cut, then cut bullets that fit are put back. (Until 2026-11-22, Jake's layout was tightened first.)
- **Publications:** all of them, always, in profile order; several share one item to save lines. Claude chooses only the achievement and certification lines.
- **Contact details:** phone and location come from profile.yaml and are omitted while they're `TBD`.

## Profile

- **Bullet IDs:** `record-id#hash(text)`, derived in code, so profile.yaml stays unedited.
- **One file (2026-10-31):** the profile lives outside git (`profile.path` in config.yaml); the repo copy and `sync-profile` were removed. CI writes the `PROFILE_YAML` secret to a temporary file and points `JOBPIPE_PROFILE` at it.
- **What Claude sees:** the LLM view drops phone, email and origin.

## Freshness (approved 2026-10-31)

- **Age limits:** a posting older than `filters.max_age_days` (2) is ignored entirely: not screened and not written, not even to Skipped Jobs. The same limit for every company since 2026-12-15 (dream companies had 7 days before).
- **Every source, every path:** one rule (`prefilter.too_old`) runs before anything else, for every source, and it also stops retries of deferred or failed rows once their posting is past the limit.
- **Where dates come from:**
  - Greenhouse `first_published`, Lever `createdAt`, Ashby `publishedAt`, Eightfold `postedTs`, JSearch's posted time;
  - Workday "Posted 3 Days Ago";
  - Simplify `date_posted`;
  - alert emails: the email's date.
- **Missing dates:** when the kept copy of a job has no date, dedupe takes one from another copy. A job with no date at all is kept.
- **Cleanup:** `jobpipe prune-sheet --apply` deletes rows past those limits or no longer open, keeping any row you have worked on. Rows from sources it can't list again (alert emails, JSearch) or that failed to load are judged by the date jobpipe first saw them.

## Resumes: tailoring and base resumes (approved 2026-10-31)

- **Every job:** tailored when the base resume covers less than 75% of the must-haves. `screen.tailor_all: yes` tailors every job that passes the screen; it's on as a trial from 2026-10-31. Each run tailors at most `screen.max_tailor_per_run` (15), highest fit first (see "Every company equal").
- **Base resumes:** once per profile version, Opus tailors each of the 4 variants to its role family (`target` in `resume_variants.yaml`), with the same truth check. The plan is cached in state; the hand-picked selection is the starting point and the fallback. `focus` sets the technologies listed first.

## Full postings only (approved 2026-10-31)

- **Rule:** fit scores, tailored resumes and answer drafts are made only from the posting's full text, never from a title.
- **Reading:** jobs that arrive without their text (Simplify, alert emails, JSearch, career-site lists) get it from their link after the free filters and before any Claude call. `sources/posting.py` tries, in order:
  - Greenhouse, Lever and Ashby APIs;
  - Oracle Cloud's job API;
  - the page's JSON-LD JobPosting;
  - job data embedded by a React page (Apple);
  - the page's own text, when it reads like a posting.
- **Politeness:** every read goes through SafeHttp. A 403, robots.txt or a JavaScript-only page (Meta) makes the posting unreadable; it's never worked around, and LinkedIn is never fetched.
- **Unreadable:** no Claude call. The job gets a base-resume row flagged `no_posting_text`, with no fit score, listed below every scored job; it's retried on later runs, at most every 12 hours, and upgraded once its posting reads. (Until 2026-12-15 only dream companies got this row; other unreadable jobs went to Skipped Jobs with stage `read`.)
- **Visa check:** the free CPT/OPT and citizenship check runs again on the full text.

## Every company equal (approved 2026-12-15)

The dream-company lane was dropped: every company gets the same rules, and jobs are prioritized by fit score. Until then, all 27 companies in config.yaml were dream companies, which were always tailored, faced only the role-type, country and work-authorization filters, had a 7-day age limit and a fit cutoff of 25, ran first with their own caps, and were polled hourly. Now:
- **Filters:** every job faces the same free filters: role type, seniority, country and remote policy, keywords, and the work-authorization and return-to-school dealbreakers. A senior role at a company on the list is skipped like any other.
- **Age:** one limit, `filters.max_age_days` (2).
- **Fit cutoff:** one, `screen.skip_threshold` (40).
- **Unreadable postings:** a base-resume row with no fit score for every company (see "Full postings only"), sorted below every scored job in Apply these first.
- **Caps:** one pair. Each run screens up to `screen.max_screen_per_run` (80) jobs, entry-level and newest first; the rest wait, unwritten, for the next run. After screening, the highest fits are tailored, up to `screen.max_tailor_per_run` (15); the rest get the base resume and a `tailor_deferred` flag, and are tailored on a later run.
- **Screen failures:** the job isn't written, so the next run screens it again.
- **Rows already in All Jobs:** no longer rechecked against newer rules (the dream recheck is gone); untouched rows age out through the daily prune.
- **Schedule:** the hourly dream poll is gone; a full run every 4 hours (6 a day, about the CI minutes of before). Runs are never scheduled closer than `schedule.min_poll_minutes` (60).
- **Alerts (ntfy):** a fit at or above `screen.notify_fit_threshold` (80) is sent at once; other new rows are batched into one message per run; quiet hours hold everything. A source's first run sends one summary push.
- **Sheet:** the `dream` column leaves All Jobs and Skipped Jobs, and `dream_min_fit` leaves Run Log (`google-setup` deletes them once). Apply these first sorts by fit score, highest first, with unscored jobs last.
- **Company list:** stays in config.yaml, without the `dream` field: it says which boards to poll and which companies the alert parsers and the JSearch backstop (`jsearch.company_backstop`) look for.

## State

- **Source of truth:** the Google Sheet records which jobs were seen.
- **Local cache:** a disposable SQLite file, kept between CI runs with `actions/cache`.
- **Durable keys:** adapter health, baselines, JSearch usage and Drive links are mirrored to the hidden `_state` tab.
- **Without Google:** the same tab layout is written as CSV files under `out/sheet/`.

## Google

- **Daily prune (approved 2026-11-23):** `prune.yml` runs `prune-sheet --apply` once a day in CI, before the first full run, so the Sheet holds only fresh, open postings plus the rows you worked on.

- **Tab names (2026-11-22):** Apply these first (named Shortlist until 2026-11-23), All Jobs, Answer Drafts, Skipped Jobs and Run Log (were Top, Jobs, Answers, Skipped and Runs). The first run after the change renames the live Sheet's tabs in place; Google rewrites formulas that pointed at the old names.

- **Scopes:** one OAuth desktop client with `drive.file` (the app sees only the Sheet and folder it creates; the Sheets API accepts this scope) and `gmail.readonly`.
- **Consent screen:** must be set to "In production", or refresh tokens expire after 7 days.
- **Writes:** values are written RAW, so text from postings is never evaluated as a formula. Upserts go by header name and touch only owned columns.
- **Apply these first tab:** a SORT/FILTER formula view from column B, by fit score with unscored jobs last (dream jobs came first until 2026-12-15), without rows marked applied, not interested or rejected. The All Jobs tab itself is never sorted, because runs write to its rows by position.
- **Mark applied from the list (approved 2026-11-23):** a formula's output can't be edited, so column A holds "mark applied" checkboxes, and a small Apps Script bound to the Sheet (`jobpipe/sinks/apply_list.gs`, a simple `onEdit` trigger that can only edit this spreadsheet) ticks the job's `applied` box in All Jobs and clears itself; the list then drops the row. All Jobs stays the one record of each job. You paste the script once; installing it from code would need another Google permission (Apps Script API). Each run sizes the checkbox column to the number of jobs.
- **Applied checkbox (2026-11-01):** an `applied` column of checkboxes right after the title. Ticking it freezes the row like status Applied: never reprocessed or overwritten, hidden from Top, kept by `prune-sheet`. `google-setup` adds it to an existing Sheet and moves it into place.

## Career sites

- **Microsoft (Eightfold PCSX):** checked 2026-10-26. robots.txt allows `/api/pcsx`, and the Terms of Use ban scraping only of Microsoft's AI services. Netflix runs the same site type. The adapter is built and live-tested but stays off until it is turned on in config.
- **Fetch pattern:** search pages are fetched on each poll; a job's details only once it is new and has passed the free filters.
- **robots.txt:** parsed per RFC 9309 (the longest match wins). Python's `urllib.robotparser` gets `Disallow: /` followed by `Allow: /careers` wrong.

## Work authorization and timeline

- **Work authorization (every job since 2026-12-15):** jobs the candidate can't hold are skipped, because a tailored resume for them is wasted. The `dealbreakers` in config.yaml choose which rules apply. Some postings carry an "ITAR requirements" block naming U.S. citizens, green-card holders, refugees and asylees (every SpaceX posting does).
  - **Free check:** `prefilter` reads the posting's text: the ITAR block, "U.S. Person required", US citizens only, a required clearance (line by line: a "Preferred" heading, "beneficial, but not necessary" or a pay differential for holders doesn't count), and no CPT/OPT.
  - **Screen:** the screen's own flags skip a job too, but only flags that state the job's rule ("US citizenship required", "ITAR", "no CPT/OPT"), never remarks about the candidate ("candidate is F-1").
- **No sponsorship:** a posting is skipped only when it explicitly rules out CPT/OPT or F-1 students ("not eligible for CPT/OPT", "no OPT") or requires US citizenship. "No visa sponsorship" alone is not a skip, because a student can still work on CPT/OPT; it becomes a `visa:no_sponsorship` flag. The screen follows the same rule.
- **Timeline:** the screen flags timing against `timeline` in config (earliest internship and full-time starts, graduation dates). An internship whose posting requires returning to school afterwards is skipped when it starts at or after `timeline.fulltime_graduation`, or names no term.
- **Candidate context:** `candidate.work_authorization`, when set, is given to the screen so it can flag conflicts.
