import fcntl
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from concert_master import cli, gitsync, indexer, pipeline, site
from test_season_serial import seed_two
from test_core import env


def test_english_refresh_is_serial_deduped_and_never_enters_music_pipeline(env, monkeypatch):
    cfg, _, concerts = seed_two(env)
    seen = []
    monkeypatch.setattr(pipeline.Pipeline, "process", lambda *args, **kwargs: pytest.fail("music pipeline must not run"))
    monkeypatch.setattr(pipeline.Pipeline, "refresh_english", lambda self, concert: seen.append(concert.id) or {"english": "done"})
    events = []
    monkeypatch.setattr(indexer, "build", lambda archive: events.append("index"))
    monkeypatch.setattr(gitsync, "sync", lambda *args, **kwargs: "synced")
    monkeypatch.setattr(site, "deploy", lambda cfg: SimpleNamespace(publication={"state": "done", "published_ids": seen}))
    season_before = {"state": "waiting", "target_concerts": ["music-batch"]}
    (cfg.local_dir / "season-check.json").write_text(json.dumps(season_before))

    result = cli.run_english_refresh(
        cfg, lambda *_: None, trigger="online", deploy=True,
        concert_ids=[concerts[1].id, concerts[1].id, concerts[0].id],
    )

    assert result["state"] == "done"
    assert result["target_concerts"] == [concerts[1].id, concerts[0].id]
    assert seen == result["target_concerts"]
    assert events == ["index", "index"]
    assert json.loads((cfg.local_dir / "english-refresh.json").read_text())["results"] == result["results"]
    assert json.loads((cfg.local_dir / "season-check.json").read_text()) == season_before


def test_english_refresh_rejects_an_active_daily_lock_without_work(env, monkeypatch):
    cfg, _, _ = seed_two(env)
    monkeypatch.setattr(pipeline.Pipeline, "refresh_english", lambda *args: pytest.fail("refresh must not run"))
    lock = open(cfg.local_dir / "daily.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(RuntimeError, match="another concert preparation"):
            cli.run_english_refresh(cfg, lambda *_: None, resume_year=2027)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def test_empty_or_unknown_target_releases_lock_and_records_the_real_failure(env):
    cfg, _, _ = seed_two(env)
    with pytest.raises(RuntimeError, match="no archived upcoming concerts"):
        cli.run_english_refresh(cfg, lambda *_: None, resume_year=1990)
    receipt = json.loads((cfg.local_dir / "english-refresh.json").read_text())
    assert receipt["state"] == "failed" and receipt["target_concerts"] == []
    lock = open(cfg.local_dir / "daily.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def test_retained_target_is_a_publication_blocker_but_unrelated_retention_is_not(env, monkeypatch):
    cfg, _, concerts = seed_two(env)
    monkeypatch.setattr(pipeline.Pipeline, "refresh_english", lambda self, concert: {"english": "done"})
    monkeypatch.setattr(indexer, "build", lambda archive: None)
    monkeypatch.setattr(gitsync, "sync", lambda *args, **kwargs: "synced")
    monkeypatch.setattr(site, "deploy", lambda cfg: SimpleNamespace(publication={
        "published_ids": [concerts[1].id], "retained_ids": [concerts[0].id, "unrelated"],
        "blockers": {concerts[0].id: {"reason": "english_pending"}, "unrelated": {}},
    }))
    result = cli.run_english_refresh(cfg, lambda *_: None, deploy=True,
                                     concert_ids=[concerts[0].id, concerts[1].id])
    assert result["state"] == "publication_blocked"
    assert result["publication"]["target_blockers"] == [concerts[0].id]


def test_english_refresh_non_done_receipt_exits_two(monkeypatch):
    monkeypatch.setattr(cli, "run_english_refresh", lambda *args, **kwargs: {"state": "partial"})
    args = SimpleNamespace(trigger="local", deploy=False, resume_year=None, concert_id=None)
    with pytest.raises(SystemExit) as error:
        cli.cmd_english_refresh(SimpleNamespace(), args, lambda *_: None)
    assert error.value.code == 2


def test_workflow_can_select_english_only_without_replacing_season_command():
    workflow = (Path(__file__).resolve().parents[1] / "examples/github-workflows/season-check.yml").read_text()
    assert "english_only:" in workflow
    assert "cm english-refresh --deploy --trigger online" in workflow
    assert "cm season-check --deploy --trigger online" in workflow
