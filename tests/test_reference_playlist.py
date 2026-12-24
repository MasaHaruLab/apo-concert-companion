import json
import tomllib
from pathlib import Path

import pytest

from concert_master import gitsync, indexer, pipeline
from concert_master.archive import write_json
from concert_master.recordings import REFERENCE_PREFERENCE_POLICY, RecordingPipeline, ReferencePlaylistBlocked
from concert_master.spotify import SpotifyError, SpotifyRateLimited
from test_core import env


HISAISHI_URL = "https://aucklandphil.nz/concert/art-of-the-score-the-music-of-joe-hisaishi/"
EXPLICIT_ID = "6YTNAKQAaLxWYcPElpIA4H"

PREFERENCE = {
    "queries": ["Joe Hisaishi 25 Years Budokan", "久石让 25周年 武道馆"],
    "name_terms": [["25 years", "25th", "25周年"], ["hisaishi", "久石让", "久石譲"], ["budokan", "武道馆"]],
}


def _reference_partial(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data)
    data.update(url=HISAISHI_URL, program=[])
    write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: PREFERENCE}
    status = c.status
    status["programme_review_at"] = "2026-10-01T00:00:00+00:00"
    status["stages"].update({"extract": {"state": "done"}, "recordings": {"state": "partial"},
                             "spotify": {"state": "partial"}, "research": {"state": "partial"},
                             "guide": {"state": "partial"}})
    status["partial_reviews"] = {"spotify": {"state": "awaiting_human", "attempts": 1}}
    c.save_status(status)
    return cfg, archive, c


def _quiet_process(monkeypatch, runner):
    monkeypatch.setattr(runner, "refresh_english", lambda _c: {})
    monkeypatch.setattr(gitsync, "sync", lambda *args, **kwargs: "synced")
    monkeypatch.setattr(indexer, "build", lambda _archive: None)
    class NoMonitor:
        def __init__(self, *args, **kwargs):
            raise AssertionError("resumed reference preference must not re-monitor the official programme")
    monkeypatch.setattr(pipeline, "Monitor", NoMonitor)


def test_hisaishi_config_requires_25th_budokan_terms():
    raw = tomllib.loads(Path("tests/fixtures/apo.toml").read_text())
    preference = raw["listening_references"][HISAISHI_URL]
    assert all("25" not in term or term in {"25 years", "25th", "25周年"}
               for group in preference["name_terms"] for term in group)
    assert {"25 years", "25th", "25周年"}.issubset(set(preference["name_terms"][0]))
    assert {"hisaishi", "久石让", "久石譲"}.issubset(set(preference["name_terms"][1]))
    assert {"budokan", "武道馆"}.issubset(set(preference["name_terms"][2]))
    assert preference["availability_revision"] == "decl-hisaishi-library-ready-20261016"
    assert preference["playlist_ids"] == [EXPLICIT_ID]


def test_availability_revision_changes_preference_fingerprint_without_breaking_legacy(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    rec = RecordingPipeline(cfg, archive, None, sp=object(), log=lambda *_: None)
    cfg.raw["listening_references"] = {HISAISHI_URL: PREFERENCE}
    legacy = rec.reference_preference(c)
    assert rec._reference_preference_from_raw({**PREFERENCE, "availability_revision": None})["preference_fingerprint"] == legacy["preference_fingerprint"]
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "availability_revision": "decl-hisaishi-library-ready-20261016"}}
    revised = rec.reference_preference(c)
    assert revised["availability_revision"] == "decl-hisaishi-library-ready-20261016"
    assert revised["preference_fingerprint"] != legacy["preference_fingerprint"]
    explicit = rec._reference_preference_from_raw({**PREFERENCE, "playlist_ids": [EXPLICIT_ID]})
    assert explicit["preference_fingerprint"] != legacy["preference_fingerprint"]


def test_explicit_user_playlist_id_uses_metadata_and_readback_without_name_filter(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID]}}

    class Source:
        def playlist(self, pid):
            assert pid == EXPLICIT_ID
            return {"id": pid, "name": "renamed fan compilation"}
        def playlist_items(self, pid):
            assert pid == EXPLICIT_ID
            return [{"uri": "spotify:track:one", "is_playable": True}, {"uri": "spotify:track:two"}]
        def my_playlists(self): pytest.fail("explicit ID must not scan library")
        def search(self, *args): pytest.fail("explicit ID must not search alternatives")

    rec = RecordingPipeline(cfg, archive, None, sp=Source(), log=lambda *_: None)
    out = rec.reference_playlist(c, rec.reference_preference(c))
    assert out["id"] == EXPLICIT_ID and out["reference_only"]
    assert out["reference_source"] == {"selector": "user_supplied_link",
        "playlist": {"id": EXPLICIT_ID, "name": "renamed fan compilation"},
        "order": "Spotify playlist order, read back unchanged", "official_status": "not_verified_official"}
    diagnostic = json.loads(c.path("reference-discovery.json").read_text())
    assert diagnostic["candidates"] == [{"id": EXPLICIT_ID, "source": "explicit:user_supplied_link",
        "selector": "user_supplied_link", "metadata": {"id": EXPLICIT_ID, "name": "renamed fan compilation"},
        "result": "verified", "track_count": 2}]


def test_explicit_user_playlist_403_is_blocked_without_fallback(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID]}}
    existing = {"id": "old-reference", "verified": True, "reference_only": True}
    write_json(c.path("playlist.json"), existing)

    class Source:
        def playlist(self, pid):
            assert pid == EXPLICIT_ID
            raise SpotifyError("forbidden", status=403)
        def my_playlists(self): pytest.fail("403 explicit ID must not fall back to library")
        def search(self, *args): pytest.fail("403 explicit ID must not fall back to search")

    rec = RecordingPipeline(cfg, archive, None, sp=Source(), log=lambda *_: None)
    with pytest.raises(ReferencePlaylistBlocked) as exc:
        rec.reference_playlist(c, rec.reference_preference(c))
    assert exc.value.reason == "permission_blocked"
    assert json.loads(c.path("playlist.json").read_text()) == existing
    diagnostic = json.loads(c.path("reference-discovery.json").read_text())
    assert diagnostic["candidates"][0]["source"] == "explicit:user_supplied_link"
    assert diagnostic["candidates"][0]["result"] == "access_forbidden"


def test_reference_preference_is_persisted_for_success_and_403(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "availability_revision": "decl-hisaishi-library-ready-20261016"}}
    rec = RecordingPipeline(cfg, archive, None, sp=object(), log=lambda *_: None)
    pref = rec.reference_preference(c)
    assert pref["preference_policy"] == REFERENCE_PREFERENCE_POLICY

    class Forbidden:
        def my_playlists(self): return [{"id": "x", "name": "Joe Hisaishi 25 Years Budokan"}]
        def search(self, *args): return {"playlists": {"items": []}}
        def playlist_items(self, _pid): raise SpotifyError("forbidden", status=403)

    rec._sp = Forbidden()
    with pytest.raises(ReferencePlaylistBlocked, match="not readable with this account") as exc:
        rec.reference_playlist(c, pref)
    assert exc.value.reason == "permission_blocked"
    diagnostic = json.loads(c.path("reference-discovery.json").read_text())
    assert diagnostic["preference_fingerprint"] == pref["preference_fingerprint"]
    assert pref["availability_revision"] == "decl-hisaishi-library-ready-20261016"
    assert diagnostic["candidates"][0]["result"] == "access_forbidden"


def test_new_reference_fingerprint_reopens_spotify_once_without_monitor_or_other_stages(env, monkeypatch):
    cfg, _archive, c = _reference_partial(env)
    runner = pipeline.Pipeline(cfg, log=lambda *_: None)
    _quiet_process(monkeypatch, runner)
    calls = []
    def consume(concert, preference):
        calls.append((concert.id, preference["preference_fingerprint"]))
        return {"reference_only": True}
    monkeypatch.setattr(runner.rec, "reference_playlist", consume)

    result = runner.process(c, push=False)
    policy = f"{REFERENCE_PREFERENCE_POLICY}:{calls[0][1]}"
    assert result["spotify"] == "partial" and len(calls) == 1
    assert c.status["partial_reviews"]["spotify"]["reassessed_policies"] == [policy]
    assert c.status["partial_reviews"]["spotify"]["state"] == "awaiting_human"
    assert c.stage("research")["state"] == c.stage("guide")["state"] == "partial"

    runner.process(c, push=False)
    assert len(calls) == 1  # same input remains awaiting_human; no duplicate query/review


def test_closed_reference_review_is_not_reopened(env, monkeypatch):
    cfg, _archive, c = _reference_partial(env)
    status = c.status
    status["partial_reviews"]["spotify"]["state"] = "closed_by_human"
    c.save_status(status)
    runner = pipeline.Pipeline(cfg, log=lambda *_: None)
    monkeypatch.setattr(runner.rec, "reference_playlist", lambda *_: pytest.fail("closed human review must not consume preference"))
    monkeypatch.setattr(runner, "refresh_english", lambda _c: {})
    monkeypatch.setattr(gitsync, "sync", lambda *args, **kwargs: "synced")
    monkeypatch.setattr(indexer, "build", lambda _archive: None)
    class MonitorStub:
        def __init__(self, *args, **kwargs):
            pytest.fail("resumed reference-only concert must not re-monitor")
    monkeypatch.setattr(pipeline, "Monitor", MonitorStub)
    before = {name: c.stage(name)["state"] for name in ("recordings", "research", "guide")}
    runner.process(c, push=False)  # default stage plan must still be Spotify only
    assert c.status["partial_reviews"]["spotify"]["state"] == "closed_by_human"
    assert {name: c.stage(name)["state"] for name in before} == before


def test_rate_limit_leaves_reassessment_pending_for_retry(env, monkeypatch):
    cfg, _archive, c = _reference_partial(env)
    runner = pipeline.Pipeline(cfg, log=lambda *_: None)
    _quiet_process(monkeypatch, runner)
    monkeypatch.setattr(runner.rec, "reference_playlist", lambda *_: (_ for _ in ()).throw(SpotifyRateLimited(None)))
    with pytest.raises(SpotifyRateLimited):
        runner.process(c, push=False)
    review = c.status["partial_reviews"]["spotify"]
    assert c.stage("spotify")["state"] == "deferred"
    assert review["state"] == "pending" and review["attempts"] == 0


CONFIRMATION = {
    "record_id": "decl-hisaishi-human-curation-20261016",
    "playlist_id": EXPLICIT_ID,
    "repertoire_confirmed": True,
    "order_confirmed": True,
    "order_matches_25th_budokan": True,
    "recording_is_budokan_live": False,
    "recording_versions_may_differ": True,
}


def test_hisaishi_config_binds_human_confirmation_to_exact_playlist():
    raw = tomllib.loads(Path("tests/fixtures/apo.toml").read_text())
    confirmation = raw["listening_references"][HISAISHI_URL]["user_confirmation"]
    assert confirmation == CONFIRMATION


def test_human_confirmed_prelistening_plan_needs_only_public_metadata(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID],
                                                       "user_confirmation": CONFIRMATION}}

    class Source:
        def playlist(self, pid):
            assert pid == EXPLICIT_ID
            return {"id": pid, "name": "久石讓 in 武道館", "public": True,
                    "collaborative": False, "owner": {"id": "private-account"}}
        def playlist_items(self, _pid):
            pytest.fail("human-confirmed pre-listening plan must not read restricted items")
        def my_playlists(self): pytest.fail("exact human input must not scan library")
        def search(self, *_): pytest.fail("exact human input must not search alternatives")

    rec = RecordingPipeline(cfg, archive, None, sp=Source(), log=lambda *_: None)
    result = rec.reference_playlist(c, rec.reference_preference(c))
    assert result["human_confirmed_prelistening"] is True
    assert not c.path("playlist.json").exists()
    plan = json.loads(c.path("listening-plan.json").read_text())
    assert plan == {
        "schema": "listening-plan-v1", "source": "selected_by_you",
        "confirmation_record": CONFIRMATION["record_id"],
        "preference_fingerprint": rec.reference_preference(c)["preference_fingerprint"],
        "playlist_id": EXPLICIT_ID, "url": f"https://open.spotify.com/playlist/{EXPLICIT_ID}",
        "name": "久石讓 in 武道館", "repertoire_confirmed_by_you": True,
        "order_confirmed_by_you": True, "order_matches_25th_budokan": True,
        "recording_is_budokan_live": False, "recording_versions_may_differ": True,
        "official_programme": "not_announced", "api_verified": False,
        "items_readback": "not_requested_for_prelistening",
    }
    assert "owner" not in plan and "tracks" not in plan and "track_count" not in plan
    diagnostic = json.loads(c.path("reference-discovery.json").read_text())
    assert diagnostic["status"] == "user_confirmed_plan_saved"
    assert diagnostic["items_readback"] == "not_requested_for_prelistening"
    assert "owner" not in json.dumps(diagnostic)


@pytest.mark.parametrize("metadata", [
    {"id": EXPLICIT_ID, "name": "x", "public": False, "collaborative": False},
    {"id": EXPLICIT_ID, "name": "x", "public": True, "collaborative": True},
    {"id": "other", "name": "x", "public": True, "collaborative": False},
])
def test_human_plan_rejects_nonpublic_or_mismatched_metadata_without_item_read(env, metadata):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID],
                                                       "user_confirmation": CONFIRMATION}}
    class Source:
        def playlist(self, _pid): return metadata
        def playlist_items(self, _pid): pytest.fail("blocked metadata must not read items")
    rec = RecordingPipeline(cfg, archive, None, sp=Source(), log=lambda *_: None)
    with pytest.raises(ReferencePlaylistBlocked):
        rec.reference_playlist(c, rec.reference_preference(c))
    assert not c.path("listening-plan.json").exists()


def test_human_confirmation_must_bind_to_exact_explicit_playlist(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID],
                                                       "user_confirmation": {**CONFIRMATION, "playlist_id": "1" * 22}}}
    rec = RecordingPipeline(cfg, archive, None, sp=object(), log=lambda *_: None)
    with pytest.raises(ValueError, match="reference_preference_invalid"):
        rec.reference_preference(c)


def test_same_confirmed_plan_does_not_retry_spotify_or_other_stages(env, monkeypatch):
    cfg, archive, c = _reference_partial(env)
    pref = {**PREFERENCE, "playlist_ids": [EXPLICIT_ID], "user_confirmation": CONFIRMATION}
    cfg.raw["listening_references"] = {HISAISHI_URL: pref}
    rec = RecordingPipeline(cfg, archive, None, sp=object(), log=lambda *_: None)
    normalized = rec.reference_preference(c)
    write_json(c.path("listening-plan.json"), {
        "source": "selected_by_you", "official_programme": "not_announced",
        "preference_fingerprint": normalized["preference_fingerprint"],
        "confirmation_record": CONFIRMATION["record_id"], "playlist_id": EXPLICIT_ID,
        "url": f"https://open.spotify.com/playlist/{EXPLICIT_ID}", "name": "久石讓 in 武道館",
        "repertoire_confirmed_by_you": True, "order_confirmed_by_you": True,
        "order_matches_25th_budokan": True, "recording_is_budokan_live": False,
        "recording_versions_may_differ": True, "api_verified": False,
        "items_readback": "not_requested_for_prelistening",
    })
    policy = f"{REFERENCE_PREFERENCE_POLICY}:{normalized['preference_fingerprint']}"
    review = c.status["partial_reviews"]["spotify"]
    review.update(state="programme_pending", policy=policy, reassessed_policies=[policy])
    c.save_status(c.status)
    runner = pipeline.Pipeline(cfg, log=lambda *_: None)
    _quiet_process(monkeypatch, runner)
    monkeypatch.setattr(runner.rec, "reference_playlist", lambda *_: pytest.fail("same plan must not retry Spotify"))
    monkeypatch.setattr(runner, "_stage", lambda *_: pytest.fail("confirmed plan must not run another stage"))
    runner.process(c, push=False)
    assert c.status["partial_reviews"]["spotify"]["state"] == "programme_pending"


@pytest.mark.parametrize("error", [SpotifyError("unauthorized", status=401), SpotifyError("missing", status=404)])
def test_human_plan_metadata_access_errors_do_not_publish_plan(env, error):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID],
                                                       "user_confirmation": CONFIRMATION}}
    class Source:
        def playlist(self, _pid): raise error
        def playlist_items(self, _pid): pytest.fail("metadata failure must not read items")
    rec = RecordingPipeline(cfg, archive, None, sp=Source(), log=lambda *_: None)
    with pytest.raises(ReferencePlaylistBlocked):
        rec.reference_playlist(c, rec.reference_preference(c))
    assert not c.path("listening-plan.json").exists()


def test_human_plan_rate_limit_propagates_without_publishing(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID],
                                                       "user_confirmation": CONFIRMATION}}
    class Source:
        def playlist(self, _pid): raise SpotifyRateLimited(None)
        def playlist_items(self, _pid): pytest.fail("rate limit must not read items")
    rec = RecordingPipeline(cfg, archive, None, sp=Source(), log=lambda *_: None)
    with pytest.raises(SpotifyRateLimited):
        rec.reference_playlist(c, rec.reference_preference(c))
    assert not c.path("listening-plan.json").exists()
    diagnostic = json.loads(c.path("reference-discovery.json").read_text())
    assert diagnostic["status"] == "deferred"
    assert diagnostic["human_confirmation_record"] == CONFIRMATION["record_id"]
    assert diagnostic["items_readback"] == "not_requested_for_prelistening"
    assert "url" not in json.dumps(diagnostic)


def test_human_confirmation_rejects_false_contract_flags(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = dict(c.data); data.update(url=HISAISHI_URL, program=[]); write_json(c.path("concert.json"), data)
    cfg.raw["listening_references"] = {HISAISHI_URL: {**PREFERENCE, "playlist_ids": [EXPLICIT_ID],
                                                       "user_confirmation": {**CONFIRMATION, "order_confirmed": False}}}
    rec = RecordingPipeline(cfg, archive, None, sp=object(), log=lambda *_: None)
    with pytest.raises(ValueError, match="reference_preference_invalid"):
        rec.reference_preference(c)


def test_corrupt_confirmed_plan_does_not_clear_default_stage_plan(env, monkeypatch):
    cfg, archive, c = _reference_partial(env)
    pref = {**PREFERENCE, "playlist_ids": [EXPLICIT_ID], "user_confirmation": CONFIRMATION}
    cfg.raw["listening_references"] = {HISAISHI_URL: pref}
    normalized = RecordingPipeline(cfg, archive, None, sp=object(), log=lambda *_: None).reference_preference(c)
    write_json(c.path("listening-plan.json"), {"source": "selected_by_you", "official_programme": "not_announced",
                                                "preference_fingerprint": normalized["preference_fingerprint"]})
    runner = pipeline.Pipeline(cfg, log=lambda *_: None)
    _quiet_process(monkeypatch, runner)
    calls = []
    monkeypatch.setattr(runner.rec, "reference_playlist", lambda *_: {"reference_only": True})
    monkeypatch.setattr(runner, "_stage", lambda _c, name: calls.append(name) or "partial")
    runner.process(c, push=False)
    assert calls == ["spotify"]
