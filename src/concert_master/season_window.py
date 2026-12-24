"""The yearly season window: prepare next year's season once, then stop.

Made for a season that follows the calendar year and is announced in October.  A scheduled job runs
only during the window months.  It reuses the season-check button for discovery
and preparation, puts every concert's reminders in Calendar and reads them back,
then writes a closure record.  Once closed, the job does nothing until the next
year's window; nothing here runs during the rest of the year.

Later changes on the orchestra's site are not watched after closure; the owner can still
press "Check for new season".  Works the App could not find stay listed for the
owner on the home page and are cleared through the discussion, independently of
this window.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from .archive import Archive, now_iso
from .config import Config

WINDOW_MONTHS = (10, 11)
SETTLED = ("done", "partial", "closed_with_gaps")


def record_path(cfg: Config, year: int) -> Path:
    return cfg.local_dir / "season-window" / f"{year}.json"


def _save(cfg: Config, year: int, rec: dict) -> None:
    path = record_path(cfg, year)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str))
    temporary.replace(path)


def load(cfg: Config, year: int) -> dict:
    path = record_path(cfg, year)
    return json.loads(path.read_text()) if path.exists() else {}


def run(cfg: Config, log, today: dt.date | None = None, deploy: bool = True,
        season_run=None, reminders=None, verify=None, pull=None) -> dict:
    """One scheduled pass.  Returns the window record; state "failed"/"unfinished" means act."""
    from . import gitsync, notify, season

    today = today or dt.datetime.now(cfg.tz).date()
    year = today.year + 1
    if int(cfg.section("orchestra").get("season_start_month") or 1) != 1:
        return {"year": year, "state": "not_for_this_season", "note": "this job expects a January-December season; use `cm run`"}
    if today.month not in WINDOW_MONTHS:
        return {"year": year, "state": "outside_window"}
    rec = load(cfg, year)
    if rec.get("state") == "closed":
        return rec
    rec = {**rec, "year": year, "checked_at": now_iso(), "state": "open"}
    (pull or gitsync.pull)(cfg)

    archive = Archive(cfg)
    concerts = [c for c in archive.concerts() if c.date.year == year]
    previous = season.last(cfg) or {}
    if not concerts or previous.get("state") not in SETTLED:
        # Same native path as the button: new pages only, resumable, one concert at a time.
        log(f"season window {year}: running the season check")
        result = (season_run or season.run)(cfg, log, trigger="window", deploy=deploy)
        rec["season_check"] = {"state": result.get("state"), "new_concerts": result.get("new_concerts", [])}
        archive = Archive(cfg)
        concerts = [c for c in archive.concerts() if c.date.year == year]
        if result.get("state") not in SETTLED:
            rec["state"] = "failed" if result.get("state") in ("failed", "interrupted") else "waiting"
            return _finish(cfg, year, rec, today)
    if not concerts:
        rec["state"] = "waiting_for_announcement"
        return _finish(cfg, year, rec, today)

    now = dt.datetime.now(cfg.tz)
    rec["reminders_written"] = (reminders or notify.process)(cfg, archive, now, log=log)
    archive = Archive(cfg)
    concerts = [c for c in archive.concerts() if c.date.year == year]
    problems = (verify or notify.verify)(cfg, concerts)
    rec["reminder_problems"] = problems
    rec["concerts"] = len(concerts)
    if problems or any(str(line).startswith("FAILED") for line in rec["reminders_written"]):
        rec["state"] = "failed"
        return _finish(cfg, year, rec, today)
    # Status files carry the reminder uids; publish them with the archive.
    rec["sync"] = gitsync.sync(cfg, f"concert-master: {year} season reminders")
    rec["programme_pending"] = [c.id for c in concerts if not c.data.get("program")]
    rec["state"] = "closed"
    rec["closed_at"] = now_iso()
    _save(cfg, year, rec)
    return rec


def _finish(cfg: Config, year: int, rec: dict, today: dt.date) -> dict:
    # The last window day without closure is reported once, never left to wait silently.
    if today.month == WINDOW_MONTHS[-1] and (today + dt.timedelta(days=1)).month != today.month:
        rec["unfinished_reason"] = rec["state"]
        rec["state"] = "unfinished"
    _save(cfg, year, rec)
    return rec
