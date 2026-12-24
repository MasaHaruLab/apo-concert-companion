"""cm — concert companion command line."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

from .archive import Archive, now_iso, read_json
from .config import SECRETS_FILE, load_config


class Tee:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, "a")

    def __call__(self, msg: str) -> None:
        line = f"{dt.datetime.now().strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()


def _p(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def cmd_status(cfg, args) -> None:
    from .archive import STAGES
    from .indexer import STATE_ICON
    a = Archive(cfg)
    print(f"{'concert':52} " + " ".join(f"{s[:8]:>8}" for s in STAGES))
    for c in a.concerts(args.year):
        st = c.status["stages"]
        print(f"{c.id[:52]:52} " + " ".join(f"{STATE_ICON.get(st.get(s, {}).get('state', 'pending'), '?'):>7}" for s in STAGES))
        for s, v in st.items():
            if v.get("state") == "failed":
                print(f"    ❌ {s}: {v.get('error', '')[:200]}")
        pl = read_json(c.path("playlist.json"))
        if pl:
            print(f"    🎧 {pl['name']} {pl['url']} verified={pl['verified']} missing={pl.get('missing_works')}")
    last = cfg.local_dir / "last-daily.json"
    if last.exists():
        print(f"last daily run: {read_json(last).get('at')}")


def cmd_doctor(cfg, args) -> None:
    import os
    checks = []

    def check(name, fn):
        try:
            checks.append((name, "ok", fn() or ""))
        except Exception as e:  # noqa: BLE001
            checks.append((name, "FAIL", str(e)[:200]))

    check("python>=3.11", lambda: sys.version.split()[0])
    check("config.toml", lambda: "present" if (cfg.root / "config.toml").exists() else (_ for _ in ()).throw(RuntimeError("missing; copy config.example.toml")))
    check("secrets file", lambda: f"{SECRETS_FILE} " + ("present" if SECRETS_FILE.exists() else "absent (env vars only)"))
    if cfg.section("llm").get("backend") == "codex":
        check("codex CLI", lambda: subprocess.run([cfg.section("llm").get("codex_bin", "codex"), "--version"], capture_output=True, text=True, check=True).stdout.strip())
    elif cfg.section("llm").get("backend") == "claude_cli":
        check("claude CLI", lambda: subprocess.run([cfg.section("llm").get("claude_bin", "claude"), "--version"], capture_output=True, text=True, check=True).stdout.strip())
    else:
        check("ANTHROPIC_API_KEY", lambda: "set" if os.environ.get("ANTHROPIC_API_KEY") else (_ for _ in ()).throw(RuntimeError("missing")))
    from .orchestra import http_get
    check("orchestra site", lambda: f"{len(http_get(cfg.section('orchestra')['listing_urls'][0]))} bytes (details: cm check-site)")
    from .spotify import Spotify
    check("Spotify auth", lambda: f"user={Spotify().me().get('id')}")
    from .recordings import DEFAULT_NAME_TEMPLATE
    check("playlist name format", lambda: cfg.section("spotify").get("name_template") or DEFAULT_NAME_TEMPLATE)
    from .github_channel import GitHub
    check("GitHub API", lambda: f"repo private={GitHub(cfg).req('GET', '/repos/' + cfg.section('github')['repo']).get('private')}")
    check("git remote", lambda: subprocess.run(["git", "-C", str(cfg.root), "remote", "get-url", "origin"], capture_output=True, text=True, check=True).stdout.strip())
    check("reminder channels", lambda: ", ".join(cfg.section("reminders").get("channels", [])))
    check("writing commands", lambda: "write_command + publish_command" if all(cfg.section("writing").get(k) for k in ("write_command", "publish_command"))
          else "not configured (cm handoff only prepares material)")
    for n, s, d in checks:
        print(f"{'✅' if s == 'ok' else '❌'} {n:24} {d}")


def cmd_run(cfg, args, log) -> None:
    from .pipeline import Pipeline
    stages = args.stages.split(",") if args.stages else None
    _p(Pipeline(cfg, log).run(concert=args.concert, stages=stages, force=args.force, monitor=not args.no_monitor,
                              jobs=args.jobs, push=not args.no_push))


def cmd_season_check(cfg, args, log) -> None:
    from . import season
    result = season.run(cfg, log, trigger=args.trigger, deploy=args.deploy, resume_year=args.resume_year,
                        concert_ids=args.concert_id, missing_recheck_request_id=getattr(args, "missing_recheck_request_id", None),
                        missing_recheck_confirmation_source_hash=getattr(args, "missing_recheck_confirmation_source_hash", None))
    _p(season.public(result))
    if result["state"] == "publication_blocked":
        raise SystemExit(2)  # content survived; workflow must not report a full success


def _english_refresh_path(cfg) -> Path:
    return cfg.local_dir / "english-refresh.json"


def _write_english_refresh(cfg, receipt: dict) -> None:
    cfg.local_dir.mkdir(parents=True, exist_ok=True)
    path = _english_refresh_path(cfg)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=1, default=str))
    temporary.replace(path)


def _english_refresh_targets(archive: Archive, *, resume_year: int | None, concert_ids: list[str] | None) -> list:
    """Resolve only archived targets; this command never discovers or prepares music."""
    known = {concert.id: concert for concert in archive.concerts()}
    if concert_ids:
        ids = list(dict.fromkeys(concert_ids))
        unknown = [ident for ident in ids if ident not in known]
        if unknown:
            raise RuntimeError("requested concert ids are not in the archive")
        return [known[ident] for ident in ids]
    if resume_year is not None:
        return [concert for concert in archive.concerts(resume_year)
                if str(concert.date) >= now_iso()[:10]]
    return [concert for concert in archive.concerts() if str(concert.date) >= now_iso()[:10]]


def run_english_refresh(cfg, log, *, trigger: str = "local", deploy: bool = False,
                        resume_year: int | None = None, concert_ids: list[str] | None = None) -> dict:
    """Refresh English/Chinese public pairs without invoking music preparation or Spotify."""
    import fcntl
    from . import gitsync, indexer, site
    from .pipeline import Pipeline

    lock = open(cfg.local_dir / "daily.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise RuntimeError("another concert preparation is still running") from None
    receipt = {"started_at": now_iso(), "run_id": os.environ.get("GITHUB_RUN_ID"), "trigger": trigger,
               "state": "running", "target_concerts": [], "results": {}, "publication": {}}
    try:
        archive = Archive(cfg)
        targets = _english_refresh_targets(archive, resume_year=resume_year, concert_ids=concert_ids)
        if not targets:
            raise RuntimeError("English refresh selected no archived upcoming concerts")
        receipt["target_concerts"] = [concert.id for concert in targets]
        _write_english_refresh(cfg, receipt)
        # Field localisation reads the public index, so rebuild it before asking
        # for any English work; rebuild again after document pairs have changed.
        indexer.build(archive)
        runner = Pipeline(cfg, log)
        for concert in targets:
            result = runner.refresh_english(concert)
            receipt["results"][concert.id] = result
            _write_english_refresh(cfg, receipt)
        indexer.build(archive)
        receipt["sync"] = gitsync.sync(cfg, "concert-master: refresh English public editions")
        if deploy:
            try:
                deployed = site.deploy(cfg)
                receipt["publication"] = getattr(deployed, "publication", {"state": "done"})
            except Exception as error:  # Site guard is the final public-pair check.
                receipt["publication"] = {"state": "blocked", "reason": getattr(error, "reason", type(error).__name__)}
        blocked = [ident for ident, result in receipt["results"].items() if result.get("english") != "done"]
        publication = receipt["publication"]
        target_ids = set(receipt["target_concerts"])
        published_ids = set(publication.get("published_ids") or [])
        retained_ids = set(publication.get("retained_ids") or [])
        explicit_blockers = set((publication.get("blockers") or {}).keys())
        pending_publication = target_ids & (retained_ids | explicit_blockers)
        if deploy and published_ids:
            pending_publication |= target_ids - published_ids
        if pending_publication:
            publication["target_blockers"] = sorted(pending_publication)
        if receipt["publication"].get("state") == "blocked":
            receipt["state"] = "publication_blocked"
        elif pending_publication:
            receipt["state"] = "publication_blocked"
        elif blocked:
            receipt["state"] = "partial"
        else:
            receipt["state"] = "done"
        receipt["finished_at"] = now_iso()
        _write_english_refresh(cfg, receipt)
        return receipt
    except BaseException as error:
        receipt.update(state="failed", error=type(error).__name__, finished_at=now_iso())
        _write_english_refresh(cfg, receipt)
        raise
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def cmd_english_refresh(cfg, args, log) -> None:
    result = run_english_refresh(cfg, log, trigger=args.trigger, deploy=args.deploy,
                                 resume_year=args.resume_year, concert_ids=args.concert_id)
    _p(result)
    if result["state"] != "done":
        raise SystemExit(2)


def cmd_season_window(cfg, args, log) -> None:
    from . import season_window
    today = dt.date.fromisoformat(args.today) if args.today else None
    rec = season_window.run(cfg, log, today=today, deploy=not args.no_deploy)
    _p(rec)
    if rec.get("state") in ("failed", "unfinished"):
        raise SystemExit(1)


def cmd_recordings(cfg, args, log) -> None:
    """Apply an owner-confirmed selection standard once: accept named picks, recompare the rest."""
    from .llm import LLM
    from .recordings import RecordingPipeline
    plan = json.loads(Path(args.plan).read_text())
    standard = plan["standard"]
    todo: dict[str, dict] = {}
    for key in ("accept", "recompare"):
        for row in plan.get(key, []):
            todo.setdefault(row["concert"], {"accept": [], "recompare": []})[key].append(row["work"])
    archive = Archive(cfg)
    pipeline = RecordingPipeline(cfg, archive, LLM(cfg), log=log)
    report = {}
    with _daily_write_lock(cfg):
        for concert_id, works in todo.items():
            c = archive.get(concert_id)
            accepted = pipeline.accept_under_standard(c, works["accept"], standard) if works["accept"] else []
            outcomes = pipeline.recompare(c, works["recompare"], standard) if works["recompare"] else []
            # A changed pick needs a new playlist and guide; a confirmed pick needs its reasons rewritten.
            if any(row["outcome"] == "replaced" for row in outcomes):
                c.invalidate("spotify", "guide")
            elif any(row["outcome"] == "confirmed" for row in outcomes):
                c.invalidate("guide")
            report[concert_id] = {"accepted": accepted, "not_found": [w for w in works["accept"] if w not in accepted],
                                  "recompared": outcomes}
    _p(report)
    if any(row["not_found"] for row in report.values()):
        raise SystemExit(1)


def cmd_daily(cfg, args, log) -> None:
    from .pipeline import Pipeline
    rep = Pipeline(cfg, log).daily(push=not args.no_push)
    (cfg.local_dir / "last-daily.json").write_text(json.dumps({"at": now_iso(), "report": rep}, ensure_ascii=False, default=str, indent=2))
    _p(rep)
    # A failed pull, push or deploy is a failed run, never a quiet line in the report.
    if any(str(rep.get(key, "")).startswith("failed") for key in ("sync", "site", "reminders")):
        raise SystemExit(1)


def cmd_monitor(cfg, args, log) -> None:
    from .orchestra import Monitor
    from .llm import LLM
    a = Archive(cfg)
    if args.include_past and not args.url:
        sys.exit("--include-past needs --url: past concerts are added one at a time")
    if args.page and not args.url:
        sys.exit("--page needs --url: the address the page was saved from")
    result = Monitor(cfg, a, LLM(cfg), log).run(dt.datetime.now(cfg.tz).date(), force=args.force, only_url=args.url,
                                                include_past=args.include_past, limit=args.limit,
                                                saved_page=Path(args.page).expanduser().read_text(errors="replace") if args.page else None)
    from . import indexer
    indexer.build(a)
    _p(result)
    if result["errors"]:
        raise SystemExit(1)


def cmd_new_orchestra(cfg, args, log) -> None:
    """Asks for whatever was not given on the command line."""
    from . import setup_orchestra

    def need(value, question):
        if value:
            return value
        if not sys.stdin.isatty():
            sys.exit(f"missing: {question}")
        return input(f"{question}: ").strip()

    name = need(args.name, "Orchestra's name (--name)")
    result = setup_orchestra.new_orchestra(
        cfg, name=name, short_name=args.short or name,
        timezone=need(args.timezone, "Time zone, e.g. America/Chicago (--timezone)"),
        listing=args.listing or [need(None, "Address of the page that lists the concerts (--listing)")],
        concert=args.concert or [need(None, "Address of any one concert's page (--concert)")],
        season_start_month=args.season_start)
    _p(result)


def cmd_check_site(cfg, args, log) -> None:
    from . import setup_orchestra
    if not setup_orchestra.check_site(cfg, dt.datetime.now(cfg.tz).date()):
        raise SystemExit(1)


def cmd_concert_import(cfg, args, log) -> None:
    """Seed/override one concert from a facts JSON (same shape the page extractor produces)."""
    from .orchestra import Monitor
    from .llm import LLM
    facts = json.loads(Path(args.file).read_text())
    a = Archive(cfg)
    m = Monitor(cfg, a, LLM(cfg), log)
    res = m.upsert(facts["url"], facts, "manual:" + now_iso(), a.by_url(facts["url"]))
    c = a.by_url(facts["url"])
    d = c.data
    d["source"]["method"] = args.source_note
    c.save_data(d)
    _p({"result": res, "id": c.id})


def cmd_spotify(cfg, args, log) -> None:
    from .spotify import Spotify, authorize_interactive
    if args.sp == "auth":
        print(f"refresh token saved to {authorize_interactive()}")
    elif args.sp == "names":
        sp = Spotify()
        me = sp.me().get("id")
        allp = sp.my_playlists()
        mine = [p for p in allp if (p.get("owner") or {}).get("id") in (me, None)]
        rows = [p for p in mine if str(args.year) in (p.get("name") or "")]
        print(f"account={me}  playlists fetched={len(allp)}  owned={len(mine)}  matching '{args.year}'={len(rows)}\n")
        for p in sorted(rows or allp, key=lambda p: p.get("name") or ""):
            owner = (p.get("owner") or {}).get("id")
            print(f"{p.get('name')}    owner={owner}    {(p.get('external_urls') or {}).get('spotify')}")
        if not rows:
            print(f"\nNo playlist name contains '{args.year}'; listed all playlists above so the naming format can be read.")
        print("\nSet [spotify].name_template and seq_base in config.toml to match these.")
    elif args.sp == "build":
        from .pipeline import Pipeline
        _p(Pipeline(cfg, log).process(Archive(cfg).get(args.concert), ["recordings", "spotify"], force=args.force))


def cmd_discussion(cfg, args, log) -> None:
    from .github_channel import GitHub, import_export, pull_discussion
    a = Archive(cfg)
    if args.d == "pull":
        gh = GitHub(cfg)
        cs = [a.get(args.concert)] if args.concert else [c for c in a.concerts() if c.status.get("discussion_issue")]
        _p({c.id: pull_discussion(gh, c, cfg.tz) for c in cs})
    elif args.d == "import":
        _p(import_export(a, Path(args.file).expanduser(), args.concert, args.title))
    elif args.d == "status":
        cmd_discussion_status(cfg, a, a.get(args.concert))
    elif args.d == "not-found":
        from . import discussion_actions
        with _daily_write_lock(cfg):
            outcome = discussion_actions.owner_not_found(a.get(args.concert), args.work, args.said, args.reason)
            result = {args.concert: outcome}
            if outcome["state"] == "applied":
                result["publication"] = _publish_discussion_reconciliation(cfg, a, result)
            _p(result)
            if outcome["state"] != "applied" or (result.get("publication") or {}).get("state") == "publication_pending":
                raise SystemExit(1 if outcome["state"] != "applied" else 2)
    elif args.d == "reconcile":
        from . import discussion_actions
        from .llm import LLM
        with _daily_write_lock(cfg):
            result = discussion_actions.reconcile(cfg, a, LLM(cfg), concert_id=args.concert, log=log)
            result["publication"] = _publish_discussion_reconciliation(cfg, a, result)
            _p(result)
            if ((result.get("publication") or {}).get("state") == "publication_pending"
                    or any(row.get("state") == "rate_limited" for row in result.values() if isinstance(row, dict))):
                raise SystemExit(2)


def cmd_verify_channel(cfg, args, log) -> None:
    """Acceptance check of the ChatGPT <-> GitHub discussion channel for one concert."""
    from . import discussions, gitsync
    from .github_channel import GitHub, pull_discussion
    a = Archive(cfg)
    c = a.get(args.concert)
    print(f"0) sync from GitHub: {gitsync.pull(cfg)}")
    gh = GitHub(cfg)
    branch = gitsync.current_branch(cfg)
    rel = c.dir.relative_to(cfg.root).as_posix()
    remote_readme = gh.read_file(f"{rel}/README.md", branch)
    print(f"1) read path: {rel}/README.md on GitHub {'matches local' if remote_readme == c.path('README.md').read_text() else 'DIFFERS from local (run cm sync)'}")
    if c.status.get("discussion_issue"):
        n = pull_discussion(gh, c, cfg.tz)
        print(f"   optional issue #{c.status['discussion_issue']}: {n} comments pulled into discussion/chatgpt-log.md")
    else:
        print("   optional issue channel: not used")
    rows = discussions.summary(c)
    single_ok = False
    print(f"2) discussion files in {rel}/discussion/ (local re-read after sync):")
    for r in rows:
        remote = gh.read_file(f"{rel}/discussion/{r['file']}", branch)
        same = remote is not None and remote == c.path("discussion", r["file"]).read_text()
        two_sided = r["user"] > 0 and r["assistant"] > 0
        if r["kind"] == "direct" and same and two_sided:
            single_ok = True
        print(f"   - {r['file']} [{r['kind']}] user={r['user']} chatgpt={r['assistant']}"
              f"{' (no message markers, kept whole)' if r['unparsed'] else ''} | GitHub copy {'identical' if same else 'MISSING/DIFFERENT'}")
    merged = discussions.merge(c)
    print(f"3) writing bundle view: {merged['counts']['user']} user + {merged['counts']['assistant']} ChatGPT messages, "
          f"{len(merged['duplicates'])} duplicate(s) skipped")
    print(f"\nSingle write-back (ChatGPT wrote a two-sided file, GitHub == local): {'PASS' if single_ok else 'NOT YET'}")
    print("Per-round automatic saving: NOT VERIFIED by this check. Accept it separately: in one conversation, after "
          "several rounds without asking, every round must already be in discussion/ (see chatgpt/SETUP.md, step 4).")


def cmd_discussion_status(cfg, a, c) -> None:
    from . import discussions
    _p({"files": discussions.summary(c), "merged_counts": discussions.merge(c)["counts"]})


@contextlib.contextmanager
def _daily_write_lock(cfg):
    """One writer at a time: the scheduled runs hold the same lock."""
    lock = open(cfg.local_dir / "daily.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise RuntimeError("another concert preparation is still running") from None
    try:
        yield
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _publish_discussion_reconciliation(cfg, archive, rows):
    """Publish a discussion action, or checkpoint a retry without reprocessing it."""
    from . import gitsync, indexer, site
    affected = [concert_id for concert_id, row in rows.items()
                if row.get("state") in ("applied", "partial", "api_pending", "rate_limited")]
    pending = [concert.id for concert in archive.concerts()
               if concert.status.get("discussion_publication_pending")]
    targets = sorted(set(affected + pending))
    if not targets:
        return None
    # Checkpoint first.  A sync or deploy error must leave a durable retry
    # marker; a subsequent natural scan republishes without revisiting LLM or
    # Spotify for the already-deduped discussion turn.
    for concert_id in targets:
        concert = archive.get(concert_id)
        status = concert.status
        status["discussion_publication_pending"] = {"at": now_iso(), "reason": "pending"}
        concert.save_status(status)
    receipt = {"targets": targets}
    try:
        indexer.build(archive)
        receipt["sync"] = gitsync.sync(cfg, "concert-master: reconcile human discussion confirmation")
        receipt["site"] = site.deploy(cfg)
    except Exception as error:
        for concert_id in targets:
            concert = archive.get(concert_id)
            status = concert.status
            status["discussion_publication_pending"] = {"at": now_iso(), "reason": type(error).__name__}
            concert.save_status(status)
        indexer.build(archive)
        receipt["state"] = "publication_pending"
        receipt["reason"] = type(error).__name__
        return receipt
    for concert_id in targets:
        concert = archive.get(concert_id)
        status = concert.status
        status.pop("discussion_publication_pending", None)
        concert.save_status(status)
    indexer.build(archive)
    receipt["checkpoint_sync"] = gitsync.sync(cfg, "concert-master: clear discussion publication checkpoint")
    receipt["state"] = "published"
    return receipt


def cmd_remind(cfg, args, log) -> None:
    from . import notify
    if args.calendars:
        _p(notify.list_calendars())
        return
    now = dt.datetime.fromisoformat(args.now).replace(tzinfo=cfg.tz) if args.now else dt.datetime.now(cfg.tz)
    _p(notify.process(cfg, Archive(cfg), now, dry_run=args.dry_run, log=log))


def cmd_handoff(cfg, args, log) -> None:
    """Prepare one concert's material and its handoff for inspection; nothing is written or sent."""
    from .collections import build_bundle
    from . import public_handoff
    archive = Archive(cfg)
    bundle, manifest = build_bundle(cfg, archive, [args.concert])
    _p({"bundle": bundle, "handoff": str(public_handoff.write(cfg, archive, bundle, manifest))})


def cmd_draft(cfg, args, log) -> None:
    """One concert through the same path as the website button."""
    cmd_collection(cfg, argparse.Namespace(concerts=[args.concert], name=None, draft=True), log)


def _publish_article_progress(cfg, archive, ids, request_id, state):
    """Persist only the public progress of a website request (sent_to_draft_box or failed)."""
    from . import gitsync, indexer, site
    from .archive import now_iso
    from .writing_lifecycle import fingerprint
    for ident in ids:
        concert = archive.get(ident)
        status = concert.status
        history = [entry for entry in status.get("article_workflow_history", []) if entry.get("request_id") != request_id]
        previous = status.get("article_workflow")
        if isinstance(previous, dict) and previous.get("request_id") and previous.get("request_id") != request_id:
            history.append(previous)
        status["article_workflow_history"] = history[-5:]
        status["article_workflow"] = {"request_id": request_id, "state": state,
                                      "input_fingerprint": fingerprint(concert), "selected_count": len(ids), "at": now_iso(),
                                      "time_phase": "pre_concert" if any(archive.get(i).date >= dt.datetime.now(cfg.tz).date() for i in ids) else "post_concert",
                                      "writing_protocol": "public-handoff-v1"}
        concert.save_status(status)
    indexer.build(archive)
    gitsync.sync(cfg, "concert-master: update article workflow status")
    site.deploy(cfg)


def cmd_collection(cfg, args, log) -> None:
    """Serialize collection material, research, publication and delivery."""
    cfg.local_dir.mkdir(parents=True, exist_ok=True)
    with _daily_write_lock(cfg):
        _cmd_collection_locked(cfg, args, log)


def _cmd_collection_locked(cfg, args, log) -> None:
    """Collect source material and hand it to the existing recap -> WeChat workflow."""
    import os
    import uuid
    from .collections import build_bundle
    from . import gitsync, public_handoff
    gitsync.pull(cfg)
    archive = Archive(cfg)
    bundle, manifest = build_bundle(cfg, archive, args.concerts, args.name)
    ids = [row["id"] for row in manifest["concerts"]]
    if not args.draft:
        _p({"state": "bundle_only", "bundle": bundle, "concert_ids": ids})
        return
    request_id = os.environ.get("CM_COLLECTION_REQUEST_ID")
    if request_id:
        try:
            if str(uuid.UUID(request_id)) != request_id:
                raise ValueError
        except ValueError:
            raise SystemExit("invalid collection request id")
    def publish(state):
        if request_id:
            _publish_article_progress(cfg, archive, ids, request_id, state)
    # A missing announced-programme research file is prepared first: it is material, not writing.
    from .research import supplement_for_article
    from .llm import LLM
    prepared = False
    for ident in ids:
        concert = archive.get(ident)
        if (not concert.path("research.md").exists() and not concert.path("research.en.md").exists()
                and concert.data.get("program")):
            if supplement_for_article(concert, LLM(cfg), ["Research the entire announced programme and performers."]):
                gitsync.sync(cfg, "concert-master: checkpoint writing research")
                prepared = True
    if prepared:
        bundle, manifest = build_bundle(cfg, archive, ids, args.name)
    result = public_handoff.run(cfg, archive, bundle, manifest)
    if result["state"] == "blocked":
        _p({"state": "blocked", "message": "公众号写作入口尚未连接。"})
        raise SystemExit(1)
    if result["state"] in ("sent_to_draft_box", "already_sent"):
        publish("sent_to_draft_box")
        _p({"state": "sent_to_draft_box", "message": "稿已送到草稿箱，可在公众号后台继续修改。",
            "article": result.get("article"), "already_sent": result["state"] == "already_sent"})
        return
    publish("failed")
    _p({"state": "failed", "message": "文章或草稿箱送达没有完成，原因已记录。", "reason": result.get("reason")})
    raise SystemExit(1)



def cmd_social(cfg, args, log) -> None:
    """X / LinkedIn posts for articles the owner has published on WeChat."""
    from . import social
    from .archive import read_json
    if args.so == "scan":
        _p(social.scan(cfg))
    elif args.so == "approve":
        bundle = cfg.local_dir / "collections" / args.collection
        if not (bundle / "drafts" / social.RECEIPT).is_file():
            raise SystemExit(f"{args.collection} has no social posts yet")
        rec = social.advance(cfg, bundle, approve=True)
        _p(rec)
        if rec["state"] not in ("posted", "waiting_for_credentials"):
            raise SystemExit(1)
    elif args.so == "mark":
        _p(social.mark(cfg, args.collection, args.post, args.posted))
    elif args.so == "published":
        _p(social.published(cfg, args.collection, args.url))
    elif args.so == "linkedin-auth":
        _p(social.linkedin_auth(cfg))
    else:
        _p([{k: rec.get(k) for k in ("collection", "state", "title", "wechat_url", "preview", "waiting", "reason")}
            | {"sent": {key: (row or {}).get("url") or (row or {}).get("state") for key, row in (rec.get("sent") or {}).items()}}
            for rec in (read_json(b / "drafts" / social.RECEIPT, None) for b in social.bundles(cfg)) if rec])


def cmd_sync(cfg, args, log) -> None:
    from . import gitsync, indexer
    indexer.build(Archive(cfg))
    print(gitsync.sync(cfg, args.message or "concert-master: sync"))


def cmd_serve(cfg, args, log) -> None:
    from .serve import serve
    serve(cfg, args.port)


def cmd_site(cfg, args, log) -> None:
    from . import site
    if args.deploy:
        print(site.deploy(cfg))
    else:
        print(site.export(cfg, Path(args.out).expanduser() if args.out else site.out_dir(cfg)))


def cmd_index(cfg, args, log) -> None:
    from . import indexer
    indexer.build(Archive(cfg))
    print("index rebuilt")


def cmd_user_playlist(cfg, args, log) -> None:
    from . import gitsync, indexer, site, user_playlist
    cfg.local_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.local_dir / "daily.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("App is busy; retry after the active task finishes") from None
        gitsync.pull(cfg)
        archive = Archive(cfg)
        ids = user_playlist.associate(archive, args.link)
        indexer.build(archive)
        gitsync.sync(cfg, "concert-master: associate user-provided playlists")
        deployed = site.deploy(cfg) if args.deploy else None
        _p({"concert_ids": ids, "site": deployed})


def cmd_partial_review(cfg, args, log):
    import fcntl
    from . import partial_review, gitsync, site, season
    archive = Archive(cfg)
    if args.review_action == "close":
        with open(cfg.local_dir / "daily.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Another run is writing; confirm after it finishes") from None
            c = archive.get(args.concert)
            partial_review.close(c, args.stage, args.confirmation)
            gitsync.sync(cfg, f"concert-master: {c.id} {args.stage} human-confirmed gap")
            rec = season.last(cfg)
            if rec:
                targets = [item for item in archive.concerts() if item.id in rec.get("results", {})]
                rec["review_requests"] = [{"id": item.id, "stage": name, "state": review["state"]}
                    for item in targets for name, review in partial_review.public(item).items()
                    if review["state"] == "awaiting_human"]
                if rec.get("state") == "partial" and targets and all(
                    partial_review.is_terminal(item, name) for item in targets for name in rec["results"][item.id]):
                    rec["state"] = "closed_with_gaps"
                season._save(cfg, rec)
            site.deploy(cfg)
    _p(partial_review.public(archive.get(args.concert)))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="cm", description="concert companion")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status"); s.add_argument("--year", type=int)
    sub.add_parser("doctor")
    s = sub.add_parser("run", help="look for new concerts and process every upcoming concert (resumable)")
    s.add_argument("--concert"); s.add_argument("--stages"); s.add_argument("--force", action="store_true")
    s.add_argument("--no-monitor", action="store_true"); s.add_argument("--jobs", type=int, default=2)
    s.add_argument("--no-push", action="store_true")
    s = sub.add_parser("season-check", help="the season-check button: run, record when and what it found, optionally redeploy")
    s.add_argument("--deploy", action="store_true", help="redeploy the online copy afterwards (cm site --deploy)")
    s.add_argument("--trigger", default="local", choices=["local", "online"], help="which button started it")
    s.add_argument("--concert-id", action="append", help="only prepare these already archived concerts")
    s.add_argument("--resume-year", type=int, help="resume archived concerts of this year without rediscovering the season")
    s.add_argument("--missing-recheck-request-id", help="explicit bounded missing-work recheck request")
    s.add_argument("--missing-recheck-confirmation-source-hash", help="SHA-256 of the approving discussion quote")
    s = sub.add_parser("english-refresh", help="refresh English-primary public pairs without music preparation")
    s.add_argument("--deploy", action="store_true")
    s.add_argument("--trigger", default="local", choices=["local", "online"])
    s.add_argument("--concert-id", action="append", help="only refresh these already archived concerts")
    s.add_argument("--resume-year", type=int, help="refresh archived upcoming concerts of this year")
    s = sub.add_parser("recordings", help="one-time selection-standard actions on archived recordings")
    sr = s.add_subparsers(dest="r", required=True)
    x = sr.add_parser("recompare", help="accept named picks and research/compare the others once (plan JSON)")
    x.add_argument("--plan", required=True)
    s = sub.add_parser("season-window", help="October/November job: prepare next season once, write and verify reminders, then close")
    s.add_argument("--today", help="override the date, YYYY-MM-DD"); s.add_argument("--no-deploy", action="store_true")
    s = sub.add_parser("social", help="X / LinkedIn posts after the owner publishes an article on WeChat")
    sso = s.add_subparsers(dest="so", required=True)
    sso.add_parser("scan", help="scheduled: check publication, write posts, post what is approved")
    sso.add_parser("status")
    x = sso.add_parser("published", help="the owner published the article on WeChat: record its link, write the posts")
    x.add_argument("collection"); x.add_argument("--url", required=True)
    x = sso.add_parser("approve", help="post a reviewed batch (edits in the vault preview are used)"); x.add_argument("collection")
    x = sso.add_parser("mark", help="settle a post whose outcome was unknown"); x.add_argument("collection")
    x.add_argument("post", choices=["x_en", "x_zh", "li_en", "li_zh"])
    g = x.add_mutually_exclusive_group(required=True); g.add_argument("--posted", metavar="URL"); g.add_argument("--not-posted", action="store_true")
    sso.add_parser("linkedin-auth", help="one-time LinkedIn consent on this Mac (about 60 days)")
    s = sub.add_parser("daily", help="scheduled job: run + discussions + reminders + sync")
    s.add_argument("--no-push", action="store_true")
    s = sub.add_parser("new-orchestra", help="point this copy at another orchestra: moves the current concerts aside and writes orchestra.toml")
    s.add_argument("--name"); s.add_argument("--short", help="short name used in titles (default: the name)")
    s.add_argument("--timezone"); s.add_argument("--listing", action="append", help="page that lists the concerts (repeatable)")
    s.add_argument("--concert", action="append", help="address of any one concert's page (repeatable)")
    s.add_argument("--season-start", type=int, default=9, metavar="MONTH", help="month a season starts (default 9)")
    sub.add_parser("check-site", help="check orchestra.toml against the orchestra's website; no model, no key")
    s = sub.add_parser("monitor", help="read concert pages into the archive; no Spotify needed")
    s.add_argument("--limit", type=int, help="stop after this many pages have been read by the model")
    s.add_argument("--page", metavar="FILE", help="with --url: read this saved copy instead of opening the site")
    s.add_argument("--url"); s.add_argument("--force", action="store_true")
    s.add_argument("--include-past", action="store_true", help="with --url: also archive a concert that already took place")
    s = sub.add_parser("concert-import"); s.add_argument("file"); s.add_argument("--source-note", default="manual seed (not read from the orchestra's page)")
    s = sub.add_parser("spotify"); ssp = s.add_subparsers(dest="sp", required=True)
    ssp.add_parser("auth")
    x = ssp.add_parser("names"); x.add_argument("year", type=int)
    x = ssp.add_parser("build"); x.add_argument("concert"); x.add_argument("--force", action="store_true")
    s = sub.add_parser("discussion"); sd = s.add_subparsers(dest="d", required=True)
    x = sd.add_parser("pull"); x.add_argument("concert", nargs="?")
    x = sd.add_parser("status", help="discussion files and message counts for one concert"); x.add_argument("concert")
    x = sd.add_parser("not-found", help="the owner said directly that they could not find these missing works either")
    x.add_argument("concert"); x.add_argument("--work", action="append", required=True, help="a currently missing work, as listed")
    x.add_argument("--said", required=True, help="the owner's own words (only a hash is kept)")
    x.add_argument("--reason", choices=["premiere", "unreleased"], help="shown next to the work on the concert page")
    x = sd.add_parser("reconcile", help="apply typed user discussion confirmations")
    x.add_argument("--concert"); x.add_argument("--deploy", action="store_true")
    x = sd.add_parser("import", help="import ChatGPT data export (zip or conversations.json)")
    x.add_argument("file"); x.add_argument("--concert"); x.add_argument("--title")
    s = sub.add_parser("verify-channel"); s.add_argument("concert")
    s = sub.add_parser("partial-review", help="re-check partly completed work and record your confirmation")
    st = s.add_subparsers(dest="review_action", required=True)
    x = st.add_parser("status"); x.add_argument("concert")
    x = st.add_parser("close"); x.add_argument("concert"); x.add_argument("stage")
    x.add_argument("--confirmation", required=True, help="your confirmation, in your own words, after checking by hand")
    s = sub.add_parser("remind"); s.add_argument("--dry-run", action="store_true"); s.add_argument("--calendars", action="store_true", help="list Calendar.app calendar names"); s.add_argument("--now", help="simulate time, e.g. 2026-11-06T09:05")
    s = sub.add_parser("handoff", help="prepare one concert's material and handoff without writing")
    s.add_argument("concert")
    s = sub.add_parser("draft", help="one concert through the website's article path")
    s.add_argument("concert"); s.add_argument("--deploy", action="store_true")
    s = sub.add_parser("collection", help="combine selected concert materials; --draft hands them to the existing article workflow")
    s.add_argument("concerts", nargs="+"); s.add_argument("--name")
    s.add_argument("--draft", action="store_true", help="write through public-from-handoff and send to the draft box")
    s = sub.add_parser("sync"); s.add_argument("-m", "--message")
    s = sub.add_parser("user-playlist", help="associate user-provided Spotify playlist links without changing Spotify")
    s.add_argument("--link", action="append", required=True, help="archived concert id=Spotify playlist id")
    s.add_argument("--deploy", action="store_true")
    sub.add_parser("index")
    s = sub.add_parser("serve", help="read-only local HTTP API for other apps (127.0.0.1)"); s.add_argument("--port", type=int, default=8787)
    s = sub.add_parser("site", help="static copy of the viewer for a web host (read-only, public content only)")
    s.add_argument("--out", help="export folder (default [site].out_dir or local/site)")
    s.add_argument("--deploy", action="store_true", help="export, then run [site].deploy_command in the export folder")
    args = ap.parse_args(argv)
    cfg = load_config()
    log = Tee(cfg.local_dir / "logs" / f"{dt.date.today().isoformat()}.log")
    fn = globals()[f"cmd_{args.cmd.replace('-', '_')}"]
    if args.cmd in ("status", "doctor"):
        fn(cfg, args)
    else:
        log(f"$ cm {' '.join(sys.argv[1:] if argv is None else argv)}")
        fn(cfg, args, log)


if __name__ == "__main__":
    main()
