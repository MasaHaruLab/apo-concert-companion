"""Check for newly discovered concerts without reopening completed archives.

Both local and online buttons use this command. The public record contains time,
state and added concert ids only; authenticated online requests run on this Mac.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .archive import Archive, now_iso
from .config import Config


def record_path(cfg: Config) -> Path:
    return cfg.local_dir / "season-check.json"


def last(cfg: Config) -> dict | None:
    p = record_path(cfg)
    return json.loads(p.read_text()) if p.exists() else None


def _save(cfg: Config, rec: dict) -> None:
    cfg.local_dir.mkdir(parents=True, exist_ok=True)
    path = record_path(cfg)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str))
    temporary.replace(path)


def run(cfg: Config, log, trigger: str = "local", deploy: bool = False, resume_year: int | None = None,
        concert_ids: list[str] | None = None, missing_recheck_request_id: str | None = None,
        missing_recheck_confirmation_source_hash: str | None = None) -> dict:
    """Resume an unfinished season, processing and publishing one concert at a time."""
    import fcntl
    import os
    from .pipeline import Pipeline, ORDER, OK
    from . import site, partial_review
    from .spotify import Spotify, SpotifyRateLimited

    lock = open(cfg.local_dir / "daily.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise RuntimeError("another concert preparation is still running") from None
    archive = Archive(cfg)
    if bool(missing_recheck_request_id) != bool(missing_recheck_confirmation_source_hash):
        lock.close()
        raise RuntimeError("missing recheck requires both request id and confirmation source hash")
    if missing_recheck_request_id and (not concert_ids or not re.fullmatch(r"[A-Za-z0-9._-]{8,128}", missing_recheck_request_id)
                                       or not re.fullmatch(r"[0-9a-f]{64}", missing_recheck_confirmation_source_hash or "")):
        lock.close()
        raise RuntimeError("missing recheck requires explicit targets, a valid request id, and a SHA-256 confirmation hash")
    missing_recheck = ({"request_id": missing_recheck_request_id,
                        "confirmation_source_hash": missing_recheck_confirmation_source_hash}
                       if missing_recheck_request_id else None)
    previous = last(cfg) or {}
    before = {c.id for c in archive.concerts()}
    resume = previous.get("target_concerts") or previous.get("new_concerts") or []
    interrupted = previous.get("state") in ("running", "failed", "partial", "interrupted", "waiting", "publication_blocked")
    if interrupted and not resume:
        # The old producer did not checkpoint its target ids before the four-hour cancellation.
        future = [c for c in archive.concerts() if str(c.date) >= now_iso()[:10]]
        year = max((c.date.year for c in future), default=0)
        resume = [c.id for c in future if c.date.year == year
                  and any(c.stage(name)["state"] not in ("done", "skipped") for name in ORDER)]
    if resume_year is not None:
        resume = [c.id for c in archive.concerts() if c.date.year == resume_year and str(c.date) >= now_iso()[:10]]
        if not resume:
            lock.close()
            raise RuntimeError("requested season has no archived upcoming concerts")
    if concert_ids is not None:
        if not concert_ids or any(cid not in before for cid in concert_ids):
            lock.close()
            raise RuntimeError("requested concert ids are not in the archive")
        resume = list(dict.fromkeys(concert_ids))
    history = cfg.local_dir / "season-history"
    history.mkdir(exist_ok=True)
    if previous:
        (history / (now_iso().replace(":", "-") + ".json")).write_text(json.dumps(previous, ensure_ascii=False, indent=1))
    rec = {"started_at": now_iso(), "previous_started_at": previous.get("started_at"),
           "trigger": trigger, "run_id": os.environ.get("GITHUB_RUN_ID"), "state": "running",
           "target_concerts": list(resume), "published_concerts": [], "publication_errors": {}, "results": {}}
    _save(cfg, rec)

    def attempt_publish():
        # A rejected site candidate must not roll back Spotify/archive work or
        # prevent the next concert from preparing. The site guard still runs.
        try:
            deployed = site.deploy(cfg)
        except Exception as error:
            rec["deploy"] = "failed"
            for ident in rec["results"]:
                rec["publication_errors"][ident] = {
                    "reason": error.reason if isinstance(error, site.PublicationBlocked) else "deployment_failed",
                    "at": now_iso(),
                    "blockers": error.blockers if isinstance(error, site.PublicationBlocked) else [],
                }
            log("website publication blocked; the work is saved, continuing with the next concert")
            _save(cfg, rec)
            return False
        # An upload may retain an older valid bilingual pair. Only current
        # pairs count as this run's publication; retained pairs stay pending.
        receipt = getattr(deployed, "publication", None)
        fresh = set(receipt.get("published_ids", [])) if receipt is not None else set(rec["results"])
        blockers = receipt.get("blockers", {}) if receipt is not None else {}
        published = {row["id"] for row in rec["published_concerts"]}
        for ident in rec["results"]:
            if ident in fresh:
                if ident not in published:
                    rec["published_concerts"].append({"id": ident, "at": now_iso()})
                rec["publication_errors"].pop(ident, None)
            else:
                detail = blockers.get(ident, {})
                rec["publication_errors"][ident] = {
                    "reason": detail.get("reason", "english_pending"),
                    "at": now_iso(),
                    "blockers": detail,
                }
        rec["deploy"] = "partial" if rec["publication_errors"] else "done"
        _save(cfg, rec)
        return not rec["publication_errors"]

    def publish_one(c, ran):
        if c.id not in rec["target_concerts"]:
            rec["target_concerts"].append(c.id)
        rec["current_concert"] = c.id
        rec["results"][c.id] = {name: c.stage(name)["state"] for name in ORDER}
        rec["review_requests"] = [{"id": target.id, "stage": name, "state": item["state"]}
            for target in archive.concerts() if target.id in rec["target_concerts"]
            for name, item in partial_review.public(target).items() if item["state"] == "awaiting_human"]
        _save(cfg, rec)
        if ran.get("_sync_error"):
            raise RuntimeError("concert archive sync failed; publication stopped")
        blocking = [name for name in ORDER if c.stage(name)["state"] not in OK]
        # A regenerated guide can fail its bilingual validation after a valid
        # recording/playlist update.  During this explicitly bounded missing
        # recheck, retain that blocker but do not abandon later music targets.
        if missing_recheck:
            blocking = [name for name in blocking if name != "guide"]
        if blocking:
            raise RuntimeError("concert preparation incomplete; resume this concert before advancing")
        if deploy:
            attempt_publish()

    def save_targets(ids):
        rec["target_concerts"] = ids
        _save(cfg, rec)

    try:
        Spotify(cooldown_path=cfg.local_dir / "spotify-cooldown.json").ensure_ready()
        runner = Pipeline(cfg, log)
        if cfg.section("github").get("discussion_issues", False):
            runner.gh.req("GET", f"/repos/{runner.gh.repo}")  # authenticate before spending on models
        report = runner.run(new_only=True, jobs=1, monitor=concert_ids is None and resume_year is None and not (previous.get("state") in ("running", "failed", "interrupted", "waiting", "publication_blocked") and bool(resume)),
                                        resume_ids=resume, on_processed=publish_one, on_targets=save_targets,
                                        missing_recheck=missing_recheck)
        after = archive.concerts()
        new = sorted(c.id for c in after if c.id not in before)
        rec["new_concerts"] = sorted(set(new) | set(resume))
        rec["upcoming"] = sum(str(c.date) >= rec["started_at"][:10] for c in after)
        rec["report"] = report
        incomplete = any(state not in ("done", "skipped") for stages in rec["results"].values() for state in stages.values())
        unresolved = any(not partial_review.is_terminal(c, name) for c in after
                         if c.id in rec["results"] for name in ORDER)
        rec["preparation_state"] = "partial" if unresolved else ("closed_with_gaps" if incomplete else "done")
        rec["state"] = rec["preparation_state"]
        rec["finished_at"] = now_iso()
        _save(cfg, rec)
        if deploy:  # one final snapshot/status attempt; no unbounded retry
            if not attempt_publish():
                if not rec["results"]:
                    raise RuntimeError("season check deployment failed")
                rec["state"] = "publication_blocked"
        _save(cfg, rec)
        return rec
    except BaseException as e:
        rec["state"] = "waiting" if isinstance(e, SpotifyRateLimited) else ("interrupted" if isinstance(e, (KeyboardInterrupt, SystemExit)) else "failed")
        if isinstance(e, SpotifyRateLimited):
            rec["retry_at"] = e.retry_at
        rec["error"] = str(e)[:500] if isinstance(e, RuntimeError) else type(e).__name__
        rec["finished_at"] = now_iso()
        raise
    finally:
        _save(cfg, rec)
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def public(rec: dict | None) -> dict | None:
    """What the online copy may show: times, state and the new concert ids; no logs or reports."""
    if not rec:
        return None
    return {k: rec.get(k) for k in ("started_at", "finished_at", "state", "trigger", "new_concerts", "upcoming", "current_concert", "target_concerts", "published_concerts", "review_requests", "retry_at", "preparation_state", "publication_errors") if k in rec}
