# Resume style rules

Teja's rules for every resume jobpipe builds, base or tailored. They were approved on 2026-10-31 for a trial of a few weeks; on 2026-11-22 Teja switched the template from Jake's resume to Teja's own house style. `jobpipe/pipeline/render.py` and the tailor prompt enforce them, and `tests/test_render.py` checks them. Only Teja changes these rules; when they change, update this file, the code and the tests together.

## Template

- **Base:** Teja's house style, `ReferenceResumeStyle/teja/TejaResume.tex`. Its preamble is copied verbatim into `jobpipe/templates/preamble.tex`, and a test catches drift: Charter at 10.5pt on 13pt leading, letter paper, 0.5in side margins, small-caps section headings with a rule under them.
- **Commands:** `\entry{bold-left}{top-right}{italic-left}{bottom-right}` for education and experience, `\project{name}{tech stack}{date/link}`, `\skillrow{label}{items}`. `render.py` adds one command after the preamble, `\jpitem`: a plain `\item` that logs the bullet's width for the stray-word check.
- **Engine:** tectonic (XeTeX).
- **Jake's template** ([Jake Gutierrez's resume](https://github.com/jakegut/resume), MIT) was jobpipe's style until 2026-11-22.

## Layout

- **Header:** name in large small caps; one contact line of email, phone, city, LinkedIn and GitHub (the links read "LinkedIn" and "GitHub"). Items that are TBD in profile.yaml are left out, except the city.
- **City on every resume** (Teja, 2026-11-25): every resume, base or tailored and wherever the job is, shows the candidate's city (`identity.location`) after the phone. A profile without `identity.location` makes no resume. Entries show their location too: top-right for Education, bottom-right for Experience. An entry's `city` from profile.yaml ("Boston, MA") is shown in place of its `location` ("USA"); an entry without a `city` keeps its location ("Remote"). There is one version of each resume, and filenames don't name the city. (From 2026-11-06, only jobs near the candidate's city got it, and base resumes came in two versions.)
- **Section order:** Education, Technical Skills, Experience, Projects, Awards & Publications.
- **Education:** the school in bold, the degree in italics, the dates bottom-right, with a little space between schools. No GPA for now (Teja, 2026-10-31); `resume.show_gpa: yes` in config.yaml adds a strong GPA (at least 85% of the scale) after the degree.
- **Experience:** the employer in bold with the dates top-right; the title in italics below.
- **Projects:** the name in bold, then the stack in italics on the same line: the plan's 3-5 tools, the job's technologies first, as many as fit on one line.
- **Project links** (Teja, 2026-12-16): a project whose `links.github` in profile.yaml is set shows a "GitHub" link at the right of its heading line (the house style's third `\project` argument); the stack gives up room for it, so the heading stays on one line. A project with `github: TBD` shows none.
- **Technical Skills:** right after Education; at most 3 rows, with no "Concepts" row.
  - **Languages:** always listed in full, because it's the quick check recruiters filter on.
  - **Other rows** (Frameworks & Cloud, ML / AI): technologies from profile.yaml, most relevant first, no repeats. They may include technologies no shown project uses, such as AWS or SQL/NoSQL databases (Teja, 2026-10-31). Each row stays on one line; a row left empty is dropped.
- **Awards & Publications:** a bulleted list with bold labels. Every publication is always listed, sharing one item.

## Bullets

- **Length:** one line, at most 105 characters (a line holds about 113). At most 3 bullets per resume may run two lines (150 to 210 characters), for the work that needs context.
- **No stray words** (Teja, 2026-11-01): a bullet never spills a word or two onto another line. Opus must keep a bullet to one line unless it fills most of the second, and after compiling, code measures every bullet's rendered width and swaps any that still spills for its checked one-line version.
- **No split words:** hyphenation is off, so no word breaks across lines.
- **No bold** (Teja, 2026-11-22): bullets carry no bold technology; each project's heading line shows its stack. (Jake's style bolded one technology per bullet.)
- **XYZ form** (Teja, 2026-10-31): a bullet whose source has a result says what was accomplished, the number that proves it, and how it was done, with the key technology. Example: "Raised message write throughput 3.4x by scaling the chat service from 1 to 4 server instances". When the source has no number: what was built, with what, and why. A number is never invented or borrowed to complete the form.
- **Context first** (Teja, 2026-10-31): each entry's first bullet says what was built (or what the role did) and with which technology. Result bullets follow, and each names what it measured: never "Measured 96.7% accuracy" on its own.
- **Wording:** start with a strong past-tense verb; no end periods.
- **Source:** facts come only from profile.yaml. Short versions are kept in `condensed_bullets.yaml` and truth-checked.
- **Base resumes:** each of the 4 is tailored by Opus to its role family (`target` in `resume_variants.yaml`) under these same rules. Jobs that pass the screen get their own tailored resume while `screen.tailor_all` is on, highest fit first within each run's cap.

## Fitting one page

1. **Never shrink:** the font and the margins stay as the house style sets them (Teja, 2026-11-22; Jake's style tightened the layout first).
2. **Cut:** while the page overflows, cut the lowest-ranked bullet, one at a time.
3. **Put back:** then try putting back cut bullets that fit after all.
4. **Fill** (Teja, 2026-11-22): a page with room left is never left with an empty bottom. More bullets from the entries already shown are added, one at a time, while the page still fits: first the ones the plan ranked as `extra`, then the rest in page order. They are profile bullets in their one-line versions, so no new facts appear and none repeats. Filling never takes an entry past 5 bullets (Teja, 2026-11-22), so one project can't take over; a little space may be left when every shown entry has reached 5 or run out.
