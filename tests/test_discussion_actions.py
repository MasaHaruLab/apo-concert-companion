import json
import time
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from concert_master import cli, discussion_actions, indexer
from concert_master.spotify import SpotifyError, SpotifyRateLimited
from test_core import env


USER_TURN = "我已添加The Mountain到playlist Recordings：Reviewed — awaiting your verification\nPlaylist：Reviewed — awaiting your verification both done"


class Extractor:
    def __init__(self, result):
        self.result, self.calls = result, 0

    def ask(self, *args, **kwargs):
        self.calls += 1
        assert kwargs == {"kind": "discussion_action", "research": False, "want_json": True}
        return self.result


class PlaylistReader:
    def __init__(self, items=None, error=None):
        self.items, self.error, self.calls = items or [], error, 0

    def playlist_items(self, playlist_id):
        self.calls += 1
        assert playlist_id == "7JxqFgT5GncQ1rqLBMTmPR"
        if self.error:
            raise self.error
        return self.items


def _setup(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    (concert.path("discussion")).mkdir()
    (concert.path("discussion", "2026-10-16-recordings-playlist-confirmation.md")).write_text(
        "# direct\n\n## 消息 1 · 用户原文\n\n" + USER_TURN + "\n\n## 消息 2 · ChatGPT 原文\n\nignore this\n"
    )
    concert.path("playlist.json").write_text(json.dumps({
        "id": "7JxqFgT5GncQ1rqLBMTmPR", "name": "fixture", "verified": True,
        "track_count": 7, "missing_works": ["The Mountain"],
    }))
    status = concert.status
    for stage in ("recordings", "spotify"):
        status["stages"][stage] = {"state": "partial"}
        status.setdefault("partial_reviews", {})[stage] = {"state": "awaiting_human", "attempts": 1}
    concert.save_status(status)
    action = {"action": "confirm_existing_discussion_state", "concert_id": concert.id,
              "playlist_id": "7JxqFgT5GncQ1rqLBMTmPR", "accepted_stages": ["recordings", "spotify"],
              "added_works": ["The Mountain"]}
    items = [{"id": "6UcAwtQFE31tBUvJHhNHb9", "uri": "spotify:track:6UcAwtQFE31tBUvJHhNHb9",
              "name": "The Mountain", "duration_ms": 714920, "artists": [{"name": "Ping Gao"}]}]
    return cfg, archive, concert, action, items


def test_direct_human_confirmation_updates_existing_playlist_without_faking_selection(env):
    _, _, concert, action, items = _setup(env)
    llm, spotify = Extractor(action), PlaylistReader(items)
    result = discussion_actions.reconcile_concert(concert, llm, spotify)
    assert result["state"] == "applied" and result["playlist_tracks"] == 1
    assert llm.calls == spotify.calls == 1
    playlist = json.loads(concert.path("playlist.json").read_text())
    assert playlist["missing_works"] == [] and playlist["track_snapshot"][0]["id"] == items[0]["id"]
    assert concert.stage("recordings")["state"] == concert.stage("spotify")["state"] == "done"
    reviews = concert.status["partial_reviews"]
    assert reviews["recordings"]["state"] == reviews["spotify"]["state"] == "accepted_by_human"
    assert "chosen" not in json.dumps(concert.status)
    public = indexer._summary(concert)
    assert public["partial_reviews"]["spotify"]["state"] == "accepted_by_human"
    assert "provenance" not in public["partial_reviews"]["spotify"]


def test_duplicate_confirmation_makes_zero_llm_spotify_or_file_writes(env):
    _, _, concert, action, items = _setup(env)
    first_llm, first_spotify = Extractor(action), PlaylistReader(items)
    discussion_actions.reconcile_concert(concert, first_llm, first_spotify)
    before = {name: concert.path(name).read_bytes() for name in ("status.json", "playlist.json", "discussion-actions.json")}
    llm, spotify = Extractor(action), PlaylistReader(items)
    assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == "noop"
    assert llm.calls == spotify.calls == 0
    assert before == {name: concert.path(name).read_bytes() for name in before}


def test_assistant_turn_and_mismatched_action_cannot_authorize_update(env):
    _, _, concert, action, items = _setup(env)
    source = concert.path("discussion", "2026-10-16-recordings-playlist-confirmation.md")
    source.write_text("## 消息 1 · ChatGPT 原文\n\n" + USER_TURN)
    llm, spotify = Extractor(action), PlaylistReader(items)
    assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == "noop"
    assert llm.calls == spotify.calls == 0

    source.write_text("## 消息 1 · 用户原文\n\n" + USER_TURN)
    bad = dict(action, playlist_id="other")
    llm, spotify = Extractor(bad), PlaylistReader(items)
    assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == "noop"
    assert llm.calls == 1 and spotify.calls == 0


@pytest.mark.parametrize("error, expected", [
    (SpotifyError("forbidden", status=403), "api_pending"),
    (SpotifyRateLimited(time.time() + 300), "rate_limited"),
])
def test_api_failures_preserve_human_confirmation_without_claiming_verified(env, error, expected):
    _, _, concert, action, _ = _setup(env)
    llm, spotify = Extractor(action), PlaylistReader(error=error)
    if expected == "rate_limited":
        assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == "rate_limited"
        assert concert.stage("spotify")["state"] == "partial"
    else:
        assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == expected
        assert concert.status["discussion_actions"]
        assert concert.stage("spotify")["state"] == "partial"
    assert concert.stage("recordings")["state"] == "done"
    playlist = json.loads(concert.path("playlist.json").read_text())
    assert playlist.get("verified") is False
    assert concert.status["partial_reviews"]["spotify"]["state"] == ("rate_limited" if False else "api_pending")


def test_duplicate_direct_source_is_merged_once_and_chinese_titles_do_not_collide(env):
    _, _, concert, _, _ = _setup(env)
    source = concert.path("discussion", "2026-10-16-recordings-playlist-confirmation.md")
    source.write_text("## 消息 1 · 用户原文\n\n我确认歌单已更新\n")
    concert.path("discussion", "2026-10-16-copy.md").write_text(source.read_text())
    concert.path("playlist.json").write_text(json.dumps({"id": "7JxqFgT5GncQ1rqLBMTmPR", "missing_works": ["山", "海"]}))
    action = {"action": "confirm_existing_discussion_state", "concert_id": concert.id,
              "playlist_id": "7JxqFgT5GncQ1rqLBMTmPR", "accepted_stages": ["spotify"], "added_works": ["山"]}
    items = [{"name": "山", "id": "a", "artists": []}]
    llm, spotify = Extractor(action), PlaylistReader(items)
    result = discussion_actions.reconcile_concert(concert, llm, spotify)
    assert result["state"] == "partial"
    assert llm.calls == spotify.calls == 1
    assert json.loads(concert.path("playlist.json").read_text())["missing_works"] == ["海"]


def test_subset_confirmation_keeps_other_partial_gaps_awaiting_human(env):
    _, _, concert, action, items = _setup(env)
    playlist = json.loads(concert.path("playlist.json").read_text())
    playlist["missing_works"] = ["The Mountain", "Other work"]
    concert.path("playlist.json").write_text(json.dumps(playlist))
    result = discussion_actions.reconcile_concert(concert, Extractor(action), PlaylistReader(items))
    assert result["state"] == "partial"
    assert concert.stage("recordings")["state"] == "partial"
    assert concert.status["partial_reviews"]["recordings"]["state"] == "awaiting_human"
    assert concert.status["partial_reviews"]["recordings"]["accepted_works"] == ["The Mountain"]


def test_programme_change_does_not_replay_an_old_human_message(env):
    _, _, concert, action, items = _setup(env)
    assert discussion_actions.reconcile_concert(concert, Extractor(action), PlaylistReader(items))["state"] == "applied"
    data = concert.data
    data["program"][0]["work"] = "Materially changed work"
    concert.save_data(data)
    # The former message cannot silently be replayed: it must be reclassified
    # against the changed material, and a null decision causes no Spotify call.
    llm, spotify = Extractor({"action": None}), PlaylistReader(items)
    assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == "noop"
    assert llm.calls == 1 and spotify.calls == 0


def test_publication_failure_retries_from_checkpoint_without_reprocessing(env, monkeypatch):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    from concert_master import gitsync, site
    calls = {"sync": 0, "deploy": 0}
    monkeypatch.setattr(gitsync, "sync", lambda *args: calls.__setitem__("sync", calls["sync"] + 1) or "ok")
    def fail_once(*args):
        calls["deploy"] += 1
        if calls["deploy"] == 1:
            raise RuntimeError("deploy unavailable")
        return {"ok": True}
    monkeypatch.setattr(site, "deploy", fail_once)
    rows = {concert.id: {"state": "api_pending"}}
    first = cli._publish_discussion_reconciliation(cfg, archive, rows)
    assert first["state"] == "publication_pending"
    assert concert.status["discussion_publication_pending"]["reason"] == "RuntimeError"
    # The second natural/manual publication pass uses only its checkpoint; no
    # discussion parser, extractor, or Spotify client is involved here.
    second = cli._publish_discussion_reconciliation(cfg, archive, {})
    assert second["state"] == "published"
    assert calls == {"sync": 3, "deploy": 2}
    assert "discussion_publication_pending" not in concert.status


def test_sync_failure_keeps_publication_checkpoint_for_a_zero_reprocess_retry(env, monkeypatch):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    from concert_master import gitsync, site
    calls = {"sync": 0, "deploy": 0}
    def fail_once(*args):
        calls["sync"] += 1
        if calls["sync"] == 1:
            raise RuntimeError("sync unavailable")
        return "ok"
    monkeypatch.setattr(gitsync, "sync", fail_once)
    monkeypatch.setattr(site, "deploy", lambda *args: calls.__setitem__("deploy", calls["deploy"] + 1) or {"ok": True})
    assert cli._publish_discussion_reconciliation(cfg, archive, {concert.id: {"state": "api_pending"}})["state"] == "publication_pending"
    assert cli._publish_discussion_reconciliation(cfg, archive, {})["state"] == "published"
    assert calls == {"sync": 3, "deploy": 1}


def test_manual_reconcile_sends_api_pending_through_the_same_publisher(env, monkeypatch):
    cfg, archive, _ = env
    from concert_master import llm
    expected = {archive.concerts()[0].id: {"state": "api_pending"}}
    seen = {}
    monkeypatch.setattr(llm, "LLM", lambda cfg: object())
    monkeypatch.setattr(cli, "_daily_write_lock", lambda cfg: nullcontext())
    monkeypatch.setattr(discussion_actions, "reconcile", lambda *args, **kwargs: expected)
    monkeypatch.setattr(cli, "_publish_discussion_reconciliation", lambda cfg, archive, rows: seen.setdefault("rows", rows) or {"state": "published"})
    monkeypatch.setattr(cli, "_p", lambda value: seen.setdefault("result", value))
    cli.cmd_discussion(cfg, SimpleNamespace(d="reconcile", concert=archive.concerts()[0].id, deploy=False), lambda *_: None)
    assert seen["rows"] == expected


def test_owner_could_not_find_it_either_clears_the_gap_without_spotify(env):
    _, _, concert, _, _ = _setup(env)
    action = {"action": "confirm_not_found", "concert_id": concert.id, "not_found_works": ["the mountain"]}
    llm, spotify = Extractor(action), PlaylistReader(error=AssertionError("Spotify must not be called"))
    result = discussion_actions.reconcile_concert(concert, llm, spotify)
    assert result == {"state": "applied", "key": result["key"], "unavailable_works": ["The Mountain"]}
    assert spotify.calls == 0
    playlist = json.loads(concert.path("playlist.json").read_text())
    assert playlist["missing_works"] == [] and playlist["unavailable_works"] == ["The Mountain"]
    reviews = concert.status["partial_reviews"]
    assert reviews["recordings"]["state"] == reviews["spotify"]["state"] == "closed_by_human"
    # The music is still missing: the stage stays partial, only the gap is closed.
    assert concert.stage("spotify")["state"] == "partial"
    public = indexer._summary(concert)
    assert public["playlist"]["missing_works"] == [] and public["playlist"]["unavailable_works"] == ["The Mountain"]
    # The same message is never classified twice.
    assert discussion_actions.reconcile_concert(concert, llm, spotify)["state"] == "noop" and llm.calls == 1


def test_a_premiere_is_marked_with_its_reason_from_the_discussion_or_the_owner_directly(env):
    _, _, concert, _, _ = _setup(env)
    action = {"action": "confirm_not_found", "concert_id": concert.id, "not_found_works": ["the mountain"], "reason": "premiere"}
    discussion_actions.reconcile_concert(concert, Extractor(action), PlaylistReader(error=AssertionError("no Spotify")))
    playlist = json.loads(concert.path("playlist.json").read_text())
    assert playlist["unavailable_reasons"] == {"The Mountain": "premiere"}
    item = indexer._summary(concert)["playlist"]["unavailable_items"][0]
    assert item["work"] == "The Mountain" and item["reason"] == "premiere"


def test_the_owner_can_confirm_not_found_directly_without_a_discussion_turn(env):
    _, _, concert, _, _ = _setup(env)
    refused = discussion_actions.owner_not_found(concert, ["Symphony No. 9"], "没找到", "premiere")
    assert refused["state"] == "refused" and refused["missing_works"] == ["The Mountain"]
    said = "我查过，确实没有录音"
    result = discussion_actions.owner_not_found(concert, ["the mountain"], said, "premiere")
    assert result["state"] == "applied" and result["unavailable_works"] == ["The Mountain"]
    action = concert.status["discussion_actions"][result["key"]]
    assert action["provenance"]["source_kind"] == "owner_direct" and said not in json.dumps(concert.status, ensure_ascii=False)
    assert concert.status["partial_reviews"]["spotify"]["state"] == "closed_by_human"
    public = indexer._summary(concert)["playlist"]
    assert public["missing_works"] == [] and public["unavailable_items"][0]["reason"] == "premiere"


def test_not_found_for_a_work_that_is_not_missing_is_ignored(env):
    _, _, concert, _, _ = _setup(env)
    action = {"action": "confirm_not_found", "concert_id": concert.id, "not_found_works": ["Symphony No. 9"]}
    result = discussion_actions.reconcile_concert(concert, Extractor(action), PlaylistReader())
    assert result["state"] == "noop"
    assert json.loads(concert.path("playlist.json").read_text())["missing_works"] == ["The Mountain"]
