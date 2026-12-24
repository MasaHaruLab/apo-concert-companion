import json
from types import SimpleNamespace

import pytest

from concert_master import gitsync
from concert_master.config import Config


def _result(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _sync_fixture(monkeypatch, *, pull_result=None, cached_changes=True):
    events = []
    pull_result = pull_result or _result(stdout="Already up to date.\n")

    def fake_git(_cfg, *args, **_kwargs):
        events.append(("git", args))
        if args[0] == "pull":
            return pull_result
        if args[:3] == ("diff", "--cached", "--quiet"):
            return _result(returncode=1 if cached_changes else 0)
        return _result()

    monkeypatch.setattr(gitsync, "_git", fake_git)
    monkeypatch.setattr(gitsync, "current_branch", lambda _cfg: "main")
    monkeypatch.setattr(gitsync, "_remote", lambda _cfg: "origin")
    monkeypatch.setattr(gitsync, "_rebuild_indexes", lambda _cfg: events.append(("index", ())))
    return events


def test_sync_pulls_before_rebuilding_indexes_and_committing(monkeypatch):
    events = _sync_fixture(monkeypatch)

    assert gitsync.sync(object(), "concert-master: daily update") == "pushed to main"

    pull_at = next(i for i, event in enumerate(events) if event[0] == "git" and event[1][0] == "pull")
    index_at = events.index(("index", ()))
    add_at = next(i for i, event in enumerate(events) if event[1][:2] == ("add", "concerts"))
    commit_at = next(i for i, event in enumerate(events) if event[0] == "git" and event[1][0] == "commit")
    assert pull_at < index_at < add_at < commit_at


def test_sync_without_push_does_not_pull_but_still_rebuilds_before_commit(monkeypatch):
    events = _sync_fixture(monkeypatch)

    assert gitsync.sync(object(), "concert-master: local", push=False) == "committed"

    assert not any(event[0] == "git" and event[1][0] == "pull" for event in events)
    assert events.index(("index", ())) < next(i for i, event in enumerate(events) if event[1][:2] == ("add", "concerts"))


def test_sync_does_not_rebuild_or_commit_when_pull_fails(monkeypatch):
    events = _sync_fixture(monkeypatch, pull_result=_result(returncode=1, stderr="network unavailable"))

    with pytest.raises(RuntimeError, match="git pull --rebase failed"):
        gitsync.sync(object(), "concert-master: daily update")

    assert ("index", ()) not in events
    assert not any(event[0] == "git" and event[1][:2] == ("add", "concerts") for event in events)
    assert any(event[0] == "git" and event[1][:2] == ("rebase", "--abort") for event in events)


def test_sync_keeps_missing_remote_ref_as_a_nonfatal_initialization_case(monkeypatch):
    events = _sync_fixture(
        monkeypatch,
        pull_result=_result(returncode=1, stderr="fatal: couldn't find remote ref main"),
        cached_changes=False,
    )

    assert gitsync.sync(object(), "concert-master: daily update") == "pushed to main (no new commit)"
    assert ("index", ()) in events
    assert not any(event[0] == "git" and event[1][:2] == ("rebase", "--abort") for event in events)


def test_sync_rebuilds_readme_and_index_from_discussion_arriving_in_pull(tmp_path, monkeypatch):
    cfg = Config(raw={"github": {}}, root=tmp_path)
    concert = cfg.concerts_dir / "2026" / "2026-10-15-fixture"
    discussion = concert / "discussion"
    discussion.mkdir(parents=True)
    (concert / "concert.json").write_text(json.dumps({
        "title": "Fixture concert",
        "series": "Classic Series",
        "performances": [{"date": "2026-10-15", "time": "19:30", "venue": "Town Hall"}],
        "artists": [],
        "program": [],
        "url": "https://example.test/fixture",
    }))
    (concert / "status.json").write_text(json.dumps({"stages": {}, "notifications": {}}))

    def fake_git(_cfg, *args, **_kwargs):
        if args[0] == "pull":
            (discussion / "2026-10-14-continuation.md").write_text(
                "## 消息 1 · 用户原文\n\n继续聊这场音乐会。\n\n## 消息 2 · ChatGPT 原文\n\n好的。\n"
            )
        if args[:3] == ("diff", "--cached", "--quiet"):
            return _result(returncode=1)
        return _result()

    monkeypatch.setattr(gitsync, "_git", fake_git)
    monkeypatch.setattr(gitsync, "current_branch", lambda _cfg: "main")
    monkeypatch.setattr(gitsync, "_remote", lambda _cfg: "origin")

    assert gitsync.sync(cfg, "concert-master: discussion") == "pushed to main"

    readme = (concert / "README.md").read_text()
    index = json.loads((cfg.concerts_dir / "index.json").read_text())
    assert "discussion/2026-10-14-continuation.md" in readme
    assert "discussion/2026-10-14-continuation.md" in index["concerts"][0]["files"]
    assert index["concerts"][0]["discussion_archive"] == {"files": 1, "user": 1, "assistant": 1, "last_date": "2026-10-14"}
