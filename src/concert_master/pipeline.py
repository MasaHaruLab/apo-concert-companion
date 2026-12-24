"""Batch orchestration: one start processes every tracked concert; resumable; one failure never blocks others."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import fcntl
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import gitsync, indexer, notify, partial_review
from .orchestra import Monitor
from .archive import Archive, Concert, read_json, write_json
from .config import Config
from .github_channel import GitHub, ensure_issue, pull_discussion
from .llm import LLM
from .recordings import (CRITERIA_VERSION, REFERENCE_PREFERENCE_POLICY, SELECTION_POLICY, RecordingPipeline,
                         ReferencePlaylistBlocked, archive_previous_selection, wants_playlist)
from .research import write_guide, write_research
from .spotify import SpotifyRateLimited

ORDER = ["recordings", "spotify", "research", "guide", "issue"]
DEPS = {"spotify": ["recordings"], "guide": ["recordings", "research"]}
OK = ("done", "partial", "skipped")
_publish_lock = threading.Lock()


class Pipeline:
    def __init__(self, cfg: Config, log=print):
        self.cfg, self.log = cfg, log
        self.archive = Archive(cfg)
        self.llm = LLM(cfg)
        self.rec = RecordingPipeline(cfg, self.archive, self.llm, log=log)
        self._gh = None

    @property
    def gh(self) -> GitHub:
        if self._gh is None:
            self._gh = GitHub(self.cfg)
        return self._gh

    def today(self) -> dt.date:
        return dt.datetime.now(self.cfg.tz).date()

    # --- stages ---------------------------------------------------------------
    def _stage(self, c: Concert, name: str) -> str:
        if not c.data.get("program") and name in ORDER[:4]:
            # Announced events may have no confirmed repertoire yet. Never invent it.
            if name == "spotify":
                reference = self.rec.reference_preference(c)
                if reference:
                    try:
                        result = self.rec.reference_playlist(c, reference)
                        if result.get("human_confirmed_prelistening"):
                            policy = f"{REFERENCE_PREFERENCE_POLICY}:{result['preference_fingerprint']}"
                            partial_review.programme_pending(c, "spotify", policy, result["confirmation_record"])
                    except ReferencePlaylistBlocked as error:
                        if error.reason == "access_error":
                            raise
                        self.log(f"[{c.id}] reference playlist not checked yet: {error.reason}")
                    return "partial"  # a listening reference is not a confirmed concert programme
                return "skipped"
            if name == "recordings":
                write_json(c.path("recordings.json"), {"works": [], "program_pending": True, "criteria": CRITERIA_VERSION})
            else:
                file = "research.md" if name == "research" else "listening-guide.md"
                pl = read_json(c.path("playlist.json")) or {}
                reference = f"\n\n听前参考：{pl['name']}。这份歌单不代表本场已确认的演出曲目。" if pl.get("reference_only") else ""
                c.path(file).write_text(f"# {c.title}\n\n目前尚未取得已确认的演出曲目。待取得官网的具体曲目与顺序后，再补齐作品研究、选版和聆听指南。{reference}\n\n[乐团演出页面]({c.data['url']})\n")
            return "partial"
        if name == "recordings":
            before = read_json(c.path("recordings.json")) or {}
            rec = self.rec.match(c)
            if before and [w.get("chosen") for w in before.get("works", [])] != [w.get("chosen") for w in rec["works"]]:
                # Only a human album override retains its partial-review history;
                # ordinary automatic selection changes keep the established reset behavior.
                if rec.get("album_override"):
                    c.set_stage("spotify", "stale", reason="recording_selection_changed")
                    c.set_stage("guide", "stale", reason="recording_selection_changed")
                else:
                    c.invalidate("spotify", "guide")
            return "done" if all(w.get("chosen") for w in rec["works"]) else "partial"
        if name == "spotify":
            if not wants_playlist(self.cfg, c):
                # The owner's own playlist counts as done unless it is known to lack something;
                # recordings are still chosen for the listening guide.
                own = read_json(c.path("user-linked-playlist.json")) or {}
                return ("partial" if own.get("missing") else "done") if own.get("url") else "skipped"
            pl = self.rec.build_playlist(c)
            if not pl["verified"]:
                raise RuntimeError("playlist read-back did not match the selected tracks")
            return "partial" if pl["missing_works"] or pl.get("unavailable_works") else "done"
        if name == "research":
            write_research(c, self.llm, self.cfg.orchestra["name"])
            return "done"
        if name == "guide":
            write_guide(c, self.llm)
            return "done"
        if name == "issue":
            if not self.cfg.section("github").get("discussion_issues", False):
                return "skipped"
            ensure_issue(self.gh, c)
            return "done"
        raise ValueError(name)

    def refresh_english(self, c: Concert) -> dict:
        """Maintain source-bound public English without redoing music stages."""
        from . import english_update
        try:
            documents = english_update.refresh_concert(c, self.llm)
            fields = english_update.refresh_fields(self.cfg, self.llm)
            blocked = [*documents.get("blocked", []), *fields.get("blocked", [])]
        except Exception as error:
            blocked = [{"scope": "english", "reason": type(error).__name__}]
        if blocked:
            c.set_stage("english", "failed", reason="translation_blocked")
            self.log(f"[{c.id}] English update blocked; the music work is kept and publication still checks both languages")
            return {"english": "blocked"}
        if c.stage("english")["state"] != "done":
            c.set_stage("english", "done")
        return {"english": "done"}

    def process(self, c: Concert, stages: list[str] | None = None, force: bool = False, push: bool = True, *, _review_pass: bool = False, missing_recheck: dict | None = None) -> dict:
        ran = {}
        prior_match = read_json(c.path("recordings.json")) or {}
        override = self.rec.album_override(c)
        reference = self.rec.reference_preference(c)
        reference_only = bool(reference) and not c.data.get("program")
        reference_policy = (f"{REFERENCE_PREFERENCE_POLICY}:{reference['preference_fingerprint']}"
                            if reference_only and reference.get("preference_fingerprint") else None)
        if reference_policy and c.stage("spotify")["state"] == "partial":
            partial_review.reassess_for_policy(c, ["spotify"], reference_policy)
        # Keep first-time no-programme behaviour unchanged.  Once the official
        # page has already been reviewed, every reference-only resume (including
        # a human-closed Spotify gap) is constrained to Spotify alone.
        reference_resume_only = bool(reference_only and c.status.get("programme_review_at"))
        plan = read_json(c.path("listening-plan.json"), {})
        confirmation = (reference or {}).get("user_confirmation") or {}
        plan_id = plan.get("playlist_id")
        confirmed_plan = bool(
            reference_only and plan.get("source") == "selected_by_you"
            and plan.get("preference_fingerprint") == (reference or {}).get("preference_fingerprint")
            and plan.get("official_programme") == "not_announced"
            and plan.get("confirmation_record") == confirmation.get("record_id")
            and plan_id == confirmation.get("playlist_id")
            and isinstance(plan_id, str) and re.fullmatch(r"[A-Za-z0-9]{22}", plan_id)
            and plan.get("url") == f"https://open.spotify.com/playlist/{plan_id}"
            and isinstance(plan.get("name"), str) and plan["name"].strip()
            and plan.get("repertoire_confirmed_by_you") is True
            and plan.get("order_confirmed_by_you") is True
            and plan.get("order_matches_25th_budokan") is True
            and plan.get("recording_is_budokan_live") is False
            and plan.get("recording_versions_may_differ") is True
            and plan.get("api_verified") is False
            and plan.get("items_readback") == "not_requested_for_prelistening"
        )
        if confirmed_plan and reference_policy:
            partial_review.programme_pending(c, "spotify", reference_policy, plan.get("confirmation_record"))
        if override and self.rec.album_override_programme_changed(c):
            raise RuntimeError("album_override_programme_material_changed")
        if override and self.rec.album_override_needs_apply(c):
            affected_stages = ("recordings", "spotify")
            closed = [name for name in affected_stages
                      if c.status.get("partial_reviews", {}).get(name, {}).get("state") == "closed_by_human"]
            if closed:
                raise RuntimeError("album_override_closed_by_human")
            policy = f"{override['selection_policy']}:{override['fingerprint']}"
            reopened = partial_review.reassess_for_policy(c, affected_stages, policy)
            if not reopened:
                # New human input can supersede a prior completed auto-match;
                # set stale without discarding existing review history.
                for name in ("recordings", "spotify", "guide"):
                    c.set_stage(name, "stale", reason="album_override_changed")
        affected = any((work.get("chosen") or {}).get("status") != "pass"
                       and (work.get("spec") or {}).get("selection_policy") != SELECTION_POLICY
                       for work in prior_match.get("works", []))
        if affected:
            partial_review.reassess_for_policy(c, ["recordings", "spotify"], SELECTION_POLICY)
        # Missing programme needs a fresh source check, not another read of cached facts.
        needs_source = not reference_resume_only and (c.stage("extract")["state"] == "partial" or (
            not c.data.get("program") and any(c.stage(n)["state"] == "partial" for n in ORDER)))
        if needs_source and not c.status.get("programme_review_at"):
            if c.stage("extract")["state"] == "partial":
                partial_review.begin(c, "extract")
            report = Monitor(self.cfg, self.archive, self.llm, self.log).run(
                self.today(), force=True, only_url=c.data["url"], include_past=True)
            if report.get("errors"):
                raise RuntimeError("Could not re-check the programme source; the gap is kept until it can be read again")
            status = c.status
            status["programme_review_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            c.save_status(status)
        old = archive_previous_selection(c)
        if old:  # selection criteria changed since this concert was done: redo with the new rules
            self.log(f"[{c.id}] selection criteria updated: previous version kept as *.{old}.*, redoing")
            c.invalidate("recordings", "spotify", "guide")
        if missing_recheck:
            # Explicit user-requested second pass: preserve successful work and
            # only reopen unresolved recording/playlist stages once.
            rec = read_json(c.path("recordings.json")) or {}
            names = [str((w.get("spec") or {}).get("work") or "").strip() for w in rec.get("works", [])
                     if (w.get("chosen") or {}).get("status") != "pass"]
            eligible = [name for name in ("recordings", "spotify")
                        if ((c.stage(name)["state"] == "partial"
                             and c.status.get("partial_reviews", {}).get(name, {}).get("state") == "awaiting_human")
                            or (c.stage(name)["state"] == "partial"
                                and c.status.get("partial_reviews", {}).get(name, {}).get("state") == "pending"
                                and c.status.get("partial_reviews", {}).get(name, {}).get("request_id") == missing_recheck["request_id"])
                            or (c.stage(name)["state"] == "deferred"
                                and c.status.get("partial_reviews", {}).get(name, {}).get("state") == "pending"))]
            programme_fingerprint = hashlib.sha256(json.dumps(c.data.get("program") or [], sort_keys=True).encode()).hexdigest()
            recordings_review = c.status.get("partial_reviews", {}).get("recordings", {}).get("state")
            if recordings_review in ("closed_by_human", "accepted_by_human"):
                # Explicitly preserve a human-closed recording decision. A
                # Spotify snapshot recovery has its own discussion pathway.
                completed_resume, stage_plan = True, []
            else:
                started = names and partial_review.start_missing_recheck(
                        c, missing_recheck["request_id"], missing_recheck["confirmation_source_hash"], programme_fingerprint, names)
                completed_resume = not started
                if not started:
                    # No catalogue/model call; fall through the ordinary sync and
                    # publication tail so a prior archive/site failure can recover.
                    stage_plan = []
                elif not eligible:
                    return {"missing_recheck": "no_reopenable_partial"}
                else:
                    reopened = partial_review.reopen_for_missing_recheck(c, eligible, missing_recheck["request_id"])
                    stage_plan = reopened
            if not completed_resume and started:
                try:
                    self.rec.prepare_missing_recheck(c, missing_recheck["request_id"])
                except SpotifyRateLimited as e:
                    partial_review.defer_missing_recheck(c, e.retry_at)
                    raise
        else:
            completed_resume = False
            stage_plan = stages if stages is not None else ([] if confirmed_plan else (["spotify"] if reference_resume_only else ORDER))
        for name in stage_plan:
            cur = c.stage(name)["state"]
            # A partial recordings/spotify stage is retried each run (Spotify catalogue may change).
            if not force and cur in ("done", "skipped"):
                continue
            missing = [d for d in DEPS.get(name, []) if c.stage(d)["state"] not in OK]
            if missing:
                ran[name] = f"waiting on {missing}"
                continue
            reviewing = cur == "partial" or (cur == "deferred" and
                c.status.get("partial_reviews", {}).get(name, {}).get("state") == "pending")
            if reviewing and not partial_review.begin(c, name):
                self.log(f"[{c.id}] {name}: already re-checked; waiting for you to confirm, or closed by you")
                continue
            old_retry = self.rec.retry_now
            if reviewing:
                self.rec.retry_now = True
            self.log(f"[{c.id}] {name} ...")
            try:
                state = self._stage(c, name)
                c.set_stage(name, state)
                ran[name] = state
            except SpotifyRateLimited as e:
                c.set_stage(name, "deferred", retry_at=e.retry_at, reason="spotify_rate_limit")
                if reviewing:
                    status = c.status
                    status["partial_reviews"][name].update(state="pending", attempts=0)
                    c.save_status(status)  # technical interruption is not a completed content review
                with _publish_lock:
                    try:
                        gitsync.sync(self.cfg, f"concert-master: {c.id} {name}=deferred Spotify429", push=push)
                    except Exception as sync_error:
                        self.log(f"[{c.id}] rate-limit checkpoint saved on this computer only: {type(sync_error).__name__}")
                        c.set_stage(name, "deferred", retry_at=e.retry_at, reason="spotify_rate_limit", checkpoint_sync="failed")
                raise
            except Exception as e:  # noqa: BLE001 - record and continue with independent stages
                c.set_stage(name, "failed", error=f"{type(e).__name__}: {e}"[:1500])
                ran[name] = f"failed: {e}"[:300]
                self.log(f"[{c.id}] {name} FAILED: {e}")
                (self.cfg.local_dir / "logs").mkdir(exist_ok=True)
                with open(self.cfg.local_dir / "logs" / "errors.log", "a") as f:
                    f.write(f"--- {c.id} {name}\n{traceback.format_exc()}\n")
            finally:
                self.rec.retry_now = old_retry
        if missing_recheck and not completed_resume:
            # A successful new match invalidates the guide; rebuild it once,
            # through the existing English-primary -> Chinese path.
            if c.stage("guide")["state"] in ("stale", "pending"):
                try:
                    state = self._stage(c, "guide")
                    c.set_stage("guide", state)
                    ran["guide"] = state
                except Exception as e:  # keep later concerts independent
                    c.set_stage("guide", "failed", error=f"{type(e).__name__}: {e}"[:1500])
                    ran["guide"] = f"failed: {e}"[:300]
            if any(str(value).startswith("failed:") for value in ran.values()):
                partial_review.fail_missing_recheck(c, "stage_failed")
            else:
                self.rec.finish_missing_recheck(c)
        if not _review_pass and not missing_recheck and partial_review.pending(c):
            # Recheck before publication; dependencies invalidated by a new selection
            # are rebuilt in the same ordered pass. Completed stages are preserved.
            return {**ran, **self.process(c, stages=stage_plan, push=push, _review_pass=True)}
        waiting = [n for n, item in c.status.get("partial_reviews", {}).items() if item["state"] == "awaiting_human"]
        if waiting:
            self.log(f"[{c.id}] needs your own check: {', '.join(waiting)}; still partly complete")
        with _publish_lock:
            indexer.build(self.archive)
            if not completed_resume:
                ran.update(self.refresh_english(c))
            else:
                ran["missing_recheck"] = "publication_retry"
            try:
                msg = gitsync.sync(self.cfg, f"concert-master: {c.id} " + ", ".join(f"{k}={v.split(':')[0]}" for k, v in ran.items()), push=push)
                self.log(f"[{c.id}] sync: {msg}")
            except Exception as e:  # noqa: BLE001
                self.log(f"[{c.id}] sync FAILED (will retry next run): {e}")
                ran["_sync_error"] = type(e).__name__
        return ran

    # --- entry points -----------------------------------------------------------
    def run(self, concert: str | None = None, stages: list[str] | None = None, force: bool = False,
            monitor: bool = True, jobs: int = 2, push: bool = True, retry: bool = True, new_only: bool = False,
            resume_ids: list[str] | None = None, on_processed=None, on_targets=None, missing_recheck: dict | None = None) -> dict:
        report = {}
        before = {c.id for c in self.archive.concerts()} if new_only else set()
        self.rec.retry_now = retry or force  # manual runs retry unresolved works now; the scheduled job backs off
        if monitor and not concert:
            try:
                report["monitor"] = Monitor(self.cfg, self.archive, self.llm, self.log).run(self.today(), new_only=new_only)
                self.log(f"monitor: {report['monitor']}")
                if new_only and report["monitor"].get("errors"):
                    raise RuntimeError("Some orchestra pages could not be read, so new concerts cannot be ruled out")
            except Exception as e:  # noqa: BLE001 - archived concerts still get processed
                if new_only:
                    raise
                report["monitor"] = f"failed: {e}"
                self.log(f"monitor FAILED: {e}")
        targets = [self.archive.get(concert)] if concert else [c for c in self.archive.concerts() if c.date >= self.today()]
        if new_only:
            changed = set((report.get("monitor") or {}).get("changed", []))
            targets = [c for c in targets if c.id not in before or c.id in (resume_ids or []) or c.id in changed]
        if on_targets is not None:
            on_targets([c.id for c in targets])
        if on_processed is not None:
            results = []
            for c in sorted(targets, key=lambda c: (
                    not bool(c.data.get("program")), not all(c.stage(name)["state"] in ("done", "skipped") for name in ORDER[:4]), c.date, c.id)):
                ran = self.process(c, stages, force, push, missing_recheck=missing_recheck)
                on_processed(c, ran)  # checkpoint and attempt publication before the next concert
                results.append((c.id, ran))
        else:
            with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
                if missing_recheck:
                    results = list(ex.map(lambda c: (c.id, self.process(c, stages, force, push, missing_recheck=missing_recheck)), targets))
                else:
                    results = list(ex.map(lambda c: (c.id, self.process(c, stages, force, push)), targets))
        report["concerts"] = dict(results)
        return report

    def pull_discussions(self) -> dict:
        out = {}
        for c in self.archive.concerts():
            if c.status.get("discussion_issue") and (self.today() - c.date).days <= 60:
                try:
                    out[c.id] = pull_discussion(self.gh, c, self.cfg.tz)
                except Exception as e:  # noqa: BLE001
                    out[c.id] = f"failed: {e}"
        return out

    def daily(self, push: bool = True) -> dict:
        lock = open(self.cfg.local_dir / "daily.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"skipped": "another run is in progress"}
        # The orchestra's site is checked only on demand (season-check button / `cm run`) unless auto_monitor is on.
        report = self.run(push=False, retry=False, monitor=bool(self.cfg.section("orchestra").get("auto_monitor", False)))
        report["discussions"] = self.pull_discussions()
        try:
            report["reminders"] = notify.process(self.cfg, self.archive, dt.datetime.now(self.cfg.tz), log=self.log)
        except Exception as e:  # noqa: BLE001
            report["reminders"] = f"failed: {e}"
        indexer.build(self.archive)
        try:
            report["sync"] = gitsync.sync(self.cfg, "concert-master: daily update", push=push)
        except Exception as e:  # noqa: BLE001
            report["sync"] = f"failed: {e}"
        # Publish only what GitHub already holds; a checkout that cannot sync must not deploy.
        if self.cfg.section("site").get("deploy_command") and not str(report["sync"]).startswith("failed"):
            try:
                from . import site
                report["site"] = site.deploy(self.cfg)
            except Exception as e:  # noqa: BLE001
                report["site"] = f"failed: {e}"
        return report
