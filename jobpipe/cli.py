"""jobpipe command line. Run `jobpipe --help`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jobpipe.config import ConfigError, env, load_config, load_dotenv
from jobpipe.log import get_logger, setup_logging

log = get_logger("jobpipe")


def _cfg(args):
    return load_config(args.config) if args.config else load_config()


def _print_table(rows: list[list[str]], headers: list[str]) -> None:
    caps = [22, 46, 22, 8, 4, 12, 40]  # company, title, location, decision, fit, resume, flags / reason
    widths = [min(max(len(str(r[i])) for r in rows + [headers]), w) for i, w in enumerate(caps[: len(headers)])]
    def fmt(r):
        return "  ".join(str(c)[:w].ljust(w) for c, w in zip(r, widths))
    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


def token_shape(token: str) -> str:
    """Describe a setup-token's shape without revealing it: a wrapped copy often loses its second half."""
    if any(c.isspace() for c in token):
        return f"has spaces or line breaks ({len(token)} characters): copy it again as one piece"
    if not token.startswith("sk-ant-") or len(token) < 80:
        return f"looks cut short or wrong ({len(token)} characters): copy the whole token again"
    return f"format ok ({len(token)} characters)"


def cmd_check_config(args) -> int:
    cfg = _cfg(args)
    from jobpipe.profile_index import load_profile

    profile = load_profile(cfg)
    polled = [c for c in cfg.companies if c.ats != "alerts_only" and c.enabled]
    print("config.yaml and role_taxonomy.yaml are valid.")
    print(f"  role types on: {len(cfg.selected_roles)}  seniority: {', '.join(sorted(cfg.selected_seniority))}")
    print(f"  companies: {len(cfg.companies)} ({len(polled)} polled directly)")
    print(f"  profile: {profile.path} (version {profile.version}, {len(profile.bullets)} bullets, {len(profile.atoms)} skills)")
    print(f"  LLM backend: {cfg.llm.backend}  screen={cfg.llm.screen_model} tailor={cfg.llm.tailor_model}")
    secrets = {n: bool(env(n)) for n in ("CLAUDE_CODE_OAUTH_TOKEN", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN", "JSEARCH_API_KEY", "NTFY_TOPIC")}
    print("  secrets present: " + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in secrets.items()))
    if secrets["CLAUDE_CODE_OAUTH_TOKEN"]:
        print(f"  Claude token: {token_shape(env('CLAUDE_CODE_OAUTH_TOKEN'))}")
    print(f"  google: {'on' if cfg.google.enabled else 'off'}  gmail: {'on' if cfg.gmail.enabled else 'off'}  "
          f"jsearch: {'on' if cfg.jsearch.enabled else 'off'}  simplify: {'on' if cfg.simplify.enabled else 'off'}  "
          f"notify: {'on' if cfg.notify.enabled else 'off'}")
    return 0


def cmd_run(args) -> int:
    from jobpipe.pipeline.run import RunOptions, make_pipeline

    cfg = _cfg(args)
    opts = RunOptions(dry_run=args.dry_run, limit=args.limit, sources=args.source or None,
                      notify=not args.no_notify, max_age_days=getattr(args, "max_age_days", None),
                      mode="backfill" if args.command == "backfill" else "full")
    stats, outcomes, filtered = make_pipeline(cfg, opts).run()
    rows = []
    for o in outcomes:
        d = o.decision
        rows.append([o.job.company, o.job.title, o.job.location,
                     d.decision if d else "error", o.screen.fit_score if o.screen else "", o.resume_type,
                     ", ".join(o.job.flags)[:60] or (o.error or (d.reason if d else ""))[:60]])
    if args.dry_run and filtered and args.show_filtered:
        for job, reason in filtered[:60]:
            rows.append([job.company, job.title, job.location, "filtered", "", "", reason])
    if rows:
        _print_table(rows, ["company", "title", "location", "decision", "fit", "resume", "flags / reason"])
    c = stats.counts
    print(f"\n{'DRY RUN (nothing written). ' if args.dry_run else ''}fetched {c.get('fetched', 0)}, new {c.get('new', 0)}, "
          f"filtered {c.get('filtered', 0)}, screened {c.get('screened', 0)}, skipped {c.get('skipped', 0)}, "
          f"base {c.get('base', 0)}, tailored {c.get('tailored', 0)}; LLM calls {stats.llm_calls}")
    for e in stats.errors[:10]:
        print(f"  error: {e}")
    for n in stats.notes[:10]:
        print(f"  note: {n}")
    return 1 if any(e.startswith("run:") for e in stats.errors) else 0


def _one_job(args, cfg):
    from jobpipe.net.safe_http import SafeHttp
    from jobpipe.pipeline.prefilter import classify, dealbreaker_flags
    from jobpipe.sources.detect import fetch_job_by_url, job_from_text

    company = cfg.company(args.company) if args.company else None
    name = company.name if company else args.company
    if args.text:
        if not args.title:
            raise SystemExit("--text needs --title")
        job = job_from_text(Path(args.text).read_text(encoding="utf-8"), args.title, name, args.location or "",
                            args.url)
    elif args.url:
        job = fetch_job_by_url(args.url, SafeHttp(cfg.http, "one-job"), name)
    else:
        raise SystemExit("give a job URL, or a pasted posting with --text FILE --title TITLE")
    classify(job, cfg)
    for f in dealbreaker_flags(job, cfg):
        job.add_flag(f)
    return job


def _gateway(cfg):
    from jobpipe.llm.gateway import LLMGateway, make_backend

    return LLMGateway(make_backend(cfg))


def cmd_screen_one(args) -> int:
    from jobpipe.pipeline.screen import decide, screen_job
    from jobpipe.profile_index import load_profile

    cfg = _cfg(args)
    job = _one_job(args, cfg)
    gw = _gateway(cfg)
    result = screen_job(job, cfg, load_profile(cfg), gw)
    decision = decide(job, result, cfg)
    print(json.dumps({"job": f"{job.company}: {job.title} ({job.location})", "screen": result.model_dump(),
                      "final_decision": decision.model_dump()}, indent=2))
    print(f"LLM calls {gw.usage.calls}, tokens in/out {gw.usage.input_tokens}/{gw.usage.output_tokens}")
    return 0


def cmd_tailor_one(args) -> int:
    from jobpipe.pipeline import condense
    from jobpipe.pipeline.render import fit_and_compile, tailored_filename
    from jobpipe.pipeline.screen import pick_variant, screen_job
    from jobpipe.pipeline.tailor import tailor
    from jobpipe.profile_index import load_profile

    cfg = _cfg(args)
    profile = load_profile(cfg)
    job = _one_job(args, cfg)
    gw = _gateway(cfg)
    store = condense.load(cfg, profile)  # the checked short bullets, as runs use them: starting plan, spills, filling
    if condense.missing(profile, store):
        store = condense.condense(cfg, profile, gw, store)
        condense.save(cfg, store)
    screen = screen_job(job, cfg, profile, gw)
    variant = args.variant or pick_variant(job, cfg, screen)
    content, plan = tailor(job, cfg, profile, gw, screen, variant, store)
    out = Path(args.out or cfg.path(cfg.resume.out_dir) / "manual") / tailored_filename(cfg, profile, job.company, job.title)
    tex, pages = fit_and_compile(content, profile, cfg, out)
    out.with_suffix(".tex").write_text(tex, encoding="utf-8")
    print(f"{out} ({pages} page, from variant {variant})\nrationale: {plan.rationale}")
    return 0


def cmd_answers_one(args) -> int:
    from jobpipe.net.safe_http import SafeHttp
    from jobpipe.pipeline.answers import draft_answers, greenhouse_questions, technical_questions
    from jobpipe.profile_index import load_profile
    from jobpipe.sources.detect import parse_ats_url
    from jobpipe.sources.greenhouse import fetch_job_with_questions

    cfg = _cfg(args)
    job = _one_job(args, cfg)
    ref = parse_ats_url(args.url) if args.url else None
    qs = []
    if ref and ref.ats == "greenhouse":
        qs = greenhouse_questions(fetch_job_with_questions(SafeHttp(cfg.http, "one-job"), ref.token, ref.job_id))
    qs = technical_questions(qs)
    if not qs:
        print("No technical questions found (only Greenhouse forms are read in advance).")
        return 0
    labels = {q.q_index: q.label for q in qs}
    for a in draft_answers(job, cfg, load_profile(cfg), _gateway(cfg), qs):
        print(f"[{a.status}] {labels[a.q_index]}\n    {a.answer or '(' + a.note + ')'}\n")
    return 0


def cmd_build_base(args) -> int:
    from jobpipe.pipeline import condense
    from jobpipe.pipeline.render import base_filename, fit_and_compile, load_variants, render_body
    from jobpipe.pipeline.tailor import base_content
    from jobpipe.profile_index import load_profile
    from jobpipe.state import State

    cfg = _cfg(args)
    profile = load_profile(cfg)
    store = condense.load(cfg, profile)
    gateway, state = _gateway(cfg), State(cfg.path("state/jobpipe.sqlite"))
    if condense.missing(profile, store):
        store = condense.condense(cfg, profile, gateway, store)
        condense.save(cfg, store)
        print(f"condensed bullets saved to {condense.store_path(cfg).name}; {len(condense.missing(profile, store))} still full length")
    out_dir = Path(args.out or cfg.path(cfg.resume.out_dir) / "base")
    for name in (args.variant or list(load_variants(cfg))):
        content, tag = base_content(name, cfg, profile, gateway, state, store)
        before = content.bullet_count()
        path = out_dir / base_filename(profile, name)
        tex, pages = fit_and_compile(content, profile, cfg, path)
        path.with_suffix(".tex").write_text(tex, encoding="utf-8")
        how = "tailored to its role family" if tag != "hand" else "hand-picked"
        print(f"{name} ({how}): {path} ({pages} page, {content.bullet_count()}/{before} bullets, "
              f"{len(render_body(content, profile))} chars)")
    return 0


def cmd_detect_ats(args) -> int:
    from jobpipe.net.safe_http import SafeHttp
    from jobpipe.sources.detect import detect

    cfg = _cfg(args)
    ref = detect(args.url, SafeHttp(cfg.http, "detect-ats") if not args.offline else None)
    entry = {"name": args.name or (ref.token or "COMPANY"), "ats": ref.ats}
    if ref.token:
        entry["board_token"] = ref.token
    if ref.site:
        entry["site"] = ref.site
    if ref.domain:
        entry["domain"] = ref.domain
    print("Add to config.yaml companies:\n  - " + json.dumps(entry).replace('"', ""))
    if ref.note:
        print("note: " + ref.note)
    return 0


def cmd_google_auth(args) -> int:
    from jobpipe.config import ROOT
    from jobpipe.sinks.google_auth import google_http, run_consent_flow

    cfg = _cfg(args)
    cid, secret = env("GOOGLE_CLIENT_ID"), env("GOOGLE_CLIENT_SECRET")
    if not cid or not secret:
        print("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env first (see README: Google setup).")
        return 2
    token = run_consent_flow(cid, secret, google_http(cfg), open_browser=not args.no_browser)
    env_path = ROOT / ".env"
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    lines = [l for l in lines if not l.startswith("GOOGLE_REFRESH_TOKEN=")] + [f"GOOGLE_REFRESH_TOKEN={token}"]
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    env_path.chmod(0o600)
    print("Saved GOOGLE_REFRESH_TOKEN to .env (gitignored). For CI, add the same value as a GitHub Actions secret.")
    return 0


def cmd_google_setup(args) -> int:
    from jobpipe.sinks.google_auth import GoogleCreds
    from jobpipe.sinks.sheets import format_layout, open_sheet

    cfg = _cfg(args)
    creds = GoogleCreds.from_env(cfg)
    sink, sheet_id = open_sheet(cfg, creds)
    sink.setup()
    format_layout(sink.store)  # type: ignore[arg-type]
    from jobpipe.sinks.drive import Drive

    folder = Drive(creds, cfg.google.drive_folder_name).root()
    print(f"Sheet ready: https://docs.google.com/spreadsheets/d/{sheet_id}/edit\nDrive folder id: {folder}\n"
          f"Put these in config.yaml under google: sheet_id: {sheet_id}  drive_folder_id: {folder}  and set enabled: yes")
    return 0


def cmd_notify_test(args) -> int:
    from jobpipe.sinks.notify import Alert, NtfyNotifier

    cfg = _cfg(args)
    topic = env("NTFY_TOPIC")
    if not topic:
        print("Set NTFY_TOPIC in .env first.")
        return 2
    NtfyNotifier(cfg, topic).send(Alert(title="jobpipe test", body="If you can read this, notifications work."))
    print("Sent a test notification.")
    return 0


def cmd_prune_sheet(args) -> int:
    from jobpipe.net.safe_http import SafeHttp
    from jobpipe.pipeline.prune import open_postings, prune
    from jobpipe.sinks.google_auth import GoogleCreds
    from jobpipe.sinks.sheets import GoogleSheetsStore
    from jobpipe.state import State

    cfg = _cfg(args)
    if not cfg.google.enabled or not cfg.google.sheet_id:
        print("Google Sheet is not set up; nothing to prune.")
        return 1
    posted, checked = open_postings(cfg, SafeHttp(cfg.http, "prune"), State(cfg.path("state/jobpipe.sqlite")))
    report = prune(cfg, GoogleSheetsStore(GoogleCreds.from_env(cfg), cfg.google.sheet_id), posted, checked,
                   apply=args.apply)
    print(f"open postings checked: {len(posted)}")
    for tab, why in report.items():
        print(f"  {tab}: " + ", ".join(f"{k} {v}" for k, v in why.items()))
    print("Deleted." if args.apply else "Dry run: nothing deleted. Add --apply to delete these rows.")
    return 0


def cmd_rebuild_resumes(args) -> int:
    from jobpipe.pipeline.rebuild import rebuild
    from jobpipe.pipeline.run import RunOptions, make_pipeline

    cfg = _cfg(args)
    p = make_pipeline(cfg, RunOptions(dry_run=not args.apply, notify=False, mode="rebuild"))
    results = rebuild(p, set(args.job_id or []) or None, apply=args.apply)
    for r in results:
        print(f"{r.company[:22]:22}  {r.title[:46]:46}  {r.kind:8}  {r.result[:90]}")
    print(f"\n{len(results)} open rows" + ("" if args.apply else ". Dry run: nothing rebuilt. Add --apply to rebuild them."))
    return 0


def cmd_reset_source(args) -> int:
    from jobpipe.state import State

    cfg = _cfg(args)
    state = State(cfg.path("state/jobpipe.sqlite"))
    for key in (f"disabled:{args.name}", f"health:{args.name}"):
        state.db.execute("DELETE FROM kv WHERE key=?", (key,))
    state.db.commit()
    print(f"Re-enabled {args.name} locally. If it was disabled in CI, also delete its rows from the Sheet's _state tab.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jobpipe", description="Personal, read-only job-search pipeline. It never submits anything.")
    p.add_argument("--config", help="path to config.yaml (default: repo root)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    def run_flags(sp):
        sp.add_argument("--dry-run", action="store_true", help="real fetches, mock Claude, write nothing")
        sp.add_argument("--limit", type=int, help="process at most N jobs after filtering")
        sp.add_argument("--source", action="append", help="only these sources (repeatable): fixture, greenhouse, anthropic, jsearch, gmail ...")
        sp.add_argument("--no-notify", action="store_true")
        sp.add_argument("--show-filtered", action="store_true", help="dry run: also list filtered jobs")

    sp = sub.add_parser("run", help="run the pipeline")
    run_flags(sp)
    sp.set_defaults(func=cmd_run)
    sp = sub.add_parser("backfill", help="like run, with a longer max-age window")
    run_flags(sp)
    sp.add_argument("--max-age-days", type=int, default=60)
    sp.set_defaults(func=cmd_run)
    sub.add_parser("check-config", help="validate config.yaml and show what is set up").set_defaults(func=cmd_check_config)
    for name, func, helptext in (("screen-one", cmd_screen_one, "screen one job URL and print the result"),
                                 ("tailor-one", cmd_tailor_one, "tailor a resume for one job URL"),
                                 ("answers-one", cmd_answers_one, "draft application answers for one job URL")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("url", nargs="?", help="a Greenhouse, Lever or Ashby job URL (optional with --text)")
        sp.add_argument("--company", help="company name (as in config.yaml, if it is there)")
        sp.add_argument("--text", metavar="FILE", help="a file holding the pasted posting, instead of fetching the URL")
        sp.add_argument("--title", help="job title (with --text)")
        sp.add_argument("--location", help="job location (with --text)")
        if name == "tailor-one":
            sp.add_argument("--variant")
            sp.add_argument("--out")
        sp.set_defaults(func=func)
    sp = sub.add_parser("build-base", help="build the base resume PDFs")
    sp.add_argument("--variant", action="append")
    sp.add_argument("--out")
    sp.set_defaults(func=cmd_build_base)
    sp = sub.add_parser("detect-ats", help="detect a company's ATS from a careers-page URL")
    sp.add_argument("url")
    sp.add_argument("--name")
    sp.add_argument("--offline", action="store_true", help="only parse the URL; don't fetch the page")
    sp.set_defaults(func=cmd_detect_ats)
    sp = sub.add_parser("google-auth", help="one-time Google OAuth; saves the refresh token to .env")
    sp.add_argument("--no-browser", action="store_true")
    sp.set_defaults(func=cmd_google_auth)
    sub.add_parser("google-setup", help="create/format the Sheet and Drive folder").set_defaults(func=cmd_google_setup)
    sub.add_parser("notify-test", help="send a test ntfy notification").set_defaults(func=cmd_notify_test)
    sp = sub.add_parser("prune-sheet", help="delete Sheet rows for postings past the age limits or no longer open")
    sp.add_argument("--apply", action="store_true", help="really delete (default: dry run)")
    sp.set_defaults(func=cmd_prune_sheet)
    sp = sub.add_parser("rebuild-resumes", help="rebuild the resumes of open Sheet rows after the profile or layout changes")
    sp.add_argument("--job-id", action="append", help="only these rows (repeatable)")
    sp.add_argument("--apply", action="store_true", help="really rebuild (default: list the rows)")
    sp.set_defaults(func=cmd_rebuild_resumes)
    sp = sub.add_parser("reset-source", help="re-enable a source that was auto-disabled (e.g. eightfold:microsoft)")
    sp.add_argument("name")
    sp.set_defaults(func=cmd_reset_source)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    load_dotenv()
    try:
        return args.func(args)
    except ConfigError as e:
        print(f"Config error:\n{e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
