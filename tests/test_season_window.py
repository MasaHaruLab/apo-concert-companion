import datetime as dt
import json

from concert_master import notify, season_window
from concert_master.archive import Archive
from concert_master.config import Config, load_config
from concert_master.orchestra import Monitor


class NoLLM:
    def ask(self, *a, **k):
        raise AssertionError("model must not be called here")


def facts(date, slug):
    return {"url": f"https://aucklandphil.nz/concert/{slug}/", "title": slug.title(),
            "series": "Classic Series", "series_evidence": "Classic Series",
            "performances": [{"date": date, "time": "19:30", "venue": "Auckland Town Hall"}],
            "artists": [], "program": [{"order": 1, "composer": "Brahms", "work": "Symphony No.1", "version": "as_listed"}]}


def make(tmp_path, dates=("2027-02-12",), last_state="partial"):
    raw = json.loads(json.dumps(load_config().raw))
    raw["site"], raw["writing"] = {}, {}
    raw["github"] = {"repo": "your-name/concert-master", "branch": "", "discussion_issues": False}
    raw["reminders"] = {"channels": ["macos_calendar"], "macos_calendar_name": "Calendar", "prep_days_before": 21, "review_hour": 9}
    cfg = Config(raw=raw, root=tmp_path)
    (tmp_path / "local").mkdir()
    archive = Archive(cfg)
    for i, date in enumerate(dates):
        Monitor(cfg, archive, NoLLM(), log=lambda *_: None).upsert(f"https://aucklandphil.nz/concert/c{i}/", facts(date, f"c{i}"), f"h{i}", None)
    if last_state:
        (tmp_path / "local/season-check.json").write_text(json.dumps({"state": last_state}))
    return cfg


class FakeCalendar:
    """Writes through notify.process with a fake event store, then reads back."""
    def __init__(self):
        self.events, self.next = {}, 0

    def create(self, cal, item):
        self.next += 1
        uid = f"uid-{self.next}"
        self.events[uid] = {"title": item["title"], "start": item["at"].strftime("%Y-%m-%d %H:%M")}
        return uid

    def read(self, cal, uid):
        return self.events.get(uid)


def run(cfg, monkeypatch, today, calendar=None, season_run=None):
    calendar = calendar or FakeCalendar()
    monkeypatch.setattr(notify, "calendar_create", calendar.create)
    monkeypatch.setattr("concert_master.gitsync.sync", lambda *a, **k: "pushed")
    return season_window.run(cfg, lambda *_: None, today=today, pull=lambda cfg: "up to date",
                             verify=lambda cfg, concerts: notify.verify(cfg, concerts, reader=calendar.read),
                             season_run=season_run or (lambda *a, **k: (_ for _ in ()).throw(AssertionError("season check must not rerun")))), calendar


def test_outside_window_does_nothing(tmp_path, monkeypatch):
    cfg = make(tmp_path)
    rec, calendar = run(cfg, monkeypatch, dt.date(2026, 3, 1))
    assert rec["state"] == "outside_window" and not calendar.events


def test_existing_season_uses_records_writes_verified_reminders_then_closes(tmp_path, monkeypatch):
    cfg = make(tmp_path, dates=("2027-02-12", "2027-04-15"))
    rec, calendar = run(cfg, monkeypatch, dt.date(2026, 10, 21))
    assert rec["state"] == "closed" and rec["concerts"] == 2 and rec["reminder_problems"] == []
    starts = sorted(e["start"] for e in calendar.events.values())
    assert starts == ["2027-01-22 09:00", "2027-02-13 09:00", "2027-03-25 09:00", "2027-04-16 09:00"]
    assert all("保存" not in item["body"] for c in Archive(cfg).concerts() for item in notify.reminder_plan(cfg, c))
    # Closed: the next scheduled pass touches nothing.
    again, calendar2 = run(cfg, monkeypatch, dt.date(2026, 10, 22))
    assert again["state"] == "closed" and not calendar2.events


def test_wrong_calendar_readback_keeps_the_window_open(tmp_path, monkeypatch):
    cfg = make(tmp_path)
    calendar = FakeCalendar()
    rec, _ = run(cfg, monkeypatch, dt.date(2026, 10, 21), calendar=calendar)
    assert rec["state"] == "closed"
    record = season_window.record_path(cfg, 2027); record.unlink()
    uid = next(iter(calendar.events)); calendar.events[uid]["start"] = "2027-01-23 09:00"
    rec, _ = run(cfg, monkeypatch, dt.date(2026, 10, 22), calendar=calendar)
    assert rec["state"] == "failed" and rec["reminder_problems"][0]["found"]["start"] == "2027-01-23 09:00"


def test_unannounced_season_runs_the_button_check_and_reports_on_the_last_day(tmp_path, monkeypatch):
    cfg = make(tmp_path, dates=("2026-11-05",), last_state="done")
    calls = []
    def season_run(cfg, log, trigger, deploy):
        calls.append(trigger)
        return {"state": "done", "new_concerts": []}
    rec, _ = run(cfg, monkeypatch, dt.date(2026, 10, 2), season_run=season_run)
    assert calls == ["window"] and rec["state"] == "waiting_for_announcement"
    rec, _ = run(cfg, monkeypatch, dt.date(2026, 11, 30), season_run=season_run)
    assert rec["state"] == "unfinished" and rec["unfinished_reason"] == "waiting_for_announcement"
