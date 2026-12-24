import datetime as dt
import json

import pytest

from concert_master.archive import Archive, write_json
from concert_master.config import Config
from concert_master.recordings import CRITERIA_VERSION, RecordingPipeline
from concert_master.spotify import SpotifyError


TARGET = "2027-09-18-star-wars-a-new-hope-in-concert-2"
ALBUM = "55gMu4AvAKCbCaGv3GIXgy"


def concert_env(tmp_path, *, override=True):
    spotify = {"create_playlists_from": "2027-01-01", "name_template": "", "seq_base": {"2027": 0}}
    if override:
        spotify["album_overrides"] = {TARGET: {"album_id": ALBUM, "expected_track_count": 16,
                                                 "purpose": "prelisten_album"}}
    cfg = Config(raw={"timezone": "Pacific/Auckland", "spotify": spotify, "orchestra": {}, "github": {}, "site": {},
                      "reminders": {"channels": []}}, root=tmp_path)
    archive = Archive(cfg)
    concert = archive.create(dt.date(2027, 9, 18), "star-wars-a-new-hope-in-concert-2")
    assert concert.id == TARGET
    concert.save_data({"title": "Star Wars: A New Hope in Concert", "url": "https://example.test/star-wars",
                       "performances": [{"date": "2027-09-18"}],
                       "program": [{"order": 1, "composer": "John Williams", "work": "Star Wars: A New Hope", "version": "as_listed"}]})
    old = {"status": "insufficient", "recording": "unverified old choice"}
    write_json(concert.path("recordings.json"), {"criteria": CRITERIA_VERSION, "researched_at": "2026-01-01T00:00:00+00:00",
        "works": [{"order": 1, "spec": {"composer": "John Williams", "work": "Star Wars: A New Hope"},
                   "candidates": [], "leads": [], "attempts": [old], "chosen": None}]})
    concert.save_status({"stages": {"recordings": {"state": "partial"}, "spotify": {"state": "partial"}, "guide": {"state": "done"}},
                         "notifications": {}, "partial_reviews": {
                             "recordings": {"state": "awaiting_human", "attempts": 1},
                             "spotify": {"state": "awaiting_human", "attempts": 1},
                         }})
    return cfg, archive, concert


class AlbumSpotify:
    def __init__(self, *, bad_readback=False, album_total=16):
        self.calls, self.bad_readback, self.replaced = [], bad_readback, []
        self.album_total = album_total
        self.items = [{"uri": f"spotify:track:{n}", "name": f"Cue {n}", "disc_number": 1, "track_number": n,
                       "duration_ms": 60_000 + n, "artists": [{"name": "John Williams"}]}
                      for n in range(1, 17)]

    def album(self, album_id):
        self.calls.append(("album", album_id))
        return {"id": album_id, "name": "Star Wars: A New Hope (Original Soundtrack)", "release_date": "1977-01-01",
                "artists": [{"name": "John Williams"}], "total_tracks": self.album_total,
                "external_urls": {"spotify": "https://spotify.test/album"}}

    def album_tracks(self, album_id):
        self.calls.append(("album_tracks", album_id))
        return list(self.items)

    def update_details(self, playlist_id, name, desc):
        self.calls.append(("update", playlist_id))

    def replace_items(self, playlist_id, uris):
        self.replaced = list(uris)
        self.calls.append(("replace", playlist_id))

    def playlist_items(self, playlist_id):
        if self.bad_readback:
            return [dict(self.items[0], uri="spotify:track:wrong")]
        return list(self.items)


def test_exact_album_override_reads_all_tracks_preserves_history_and_is_idempotent(tmp_path):
    cfg, archive, concert = concert_env(tmp_path)
    sp = AlbumSpotify()
    rec = RecordingPipeline(cfg, archive, None, sp=sp, log=lambda *_: None)
    out = rec.match(concert)
    chosen = out["works"][0]["chosen"]
    assert chosen["selection_source"] == "user_specified_album"
    assert chosen["purpose"] == "prelisten_album" and chosen["programme_equivalence"] == "unconfirmed"
    assert out["album_override"]["program_hash"]
    assert [track["track"] for track in chosen["tracks"]] == list(range(1, 17))
    assert out["selection_history"][0]["previous"]["attempts"][0]["status"] == "insufficient"
    assert sp.calls == [("album", ALBUM), ("album_tracks", ALBUM)]
    assert rec.match(concert) == out
    assert sp.calls == [("album", ALBUM), ("album_tracks", ALBUM)]

    other = archive.create(dt.date(2027, 9, 19), "different-concert")
    other.save_data({"title": "Other", "url": "https://example.test/other", "performances": [{"date": "2027-09-19"}], "program": []})
    assert rec.album_override(other) is None


def test_override_reuses_existing_playlist_and_readback_failure_keeps_prior_receipt(tmp_path):
    cfg, archive, concert = concert_env(tmp_path)
    sp = AlbumSpotify()
    rec = RecordingPipeline(cfg, archive, None, sp=sp, log=lambda *_: None)
    rec.match(concert)
    previous = {"id": "7asQzKYyob83gq6Jwcu0wH", "name": "old", "seq": 1, "verified": True, "missing_works": []}
    write_json(concert.path("playlist.json"), previous)
    playlist = rec.build_playlist(concert)
    assert playlist["id"] == previous["id"] and playlist["verified"] and len(sp.replaced) == 16

    sp.bad_readback = True
    prior_bytes = concert.path("playlist.json").read_bytes()
    with pytest.raises(RuntimeError, match="album_override_playlist_readback_failed"):
        rec.build_playlist(concert)
    assert concert.path("playlist.json").read_bytes() == prior_bytes
    assert json.loads(concert.path("playlist-readback-diagnostic.json").read_text())["state"] == "blocked"


def test_override_403_is_an_access_error_and_keeps_existing_recording(tmp_path):
    cfg, archive, concert = concert_env(tmp_path)
    before = concert.path("recordings.json").read_bytes()

    class Denied:
        def album(self, _album_id):
            raise SpotifyError("forbidden", status=403)

    with pytest.raises(RuntimeError, match="album_override_access_error: http_403"):
        RecordingPipeline(cfg, archive, None, sp=Denied(), log=lambda *_: None).match(concert)
    assert concert.path("recordings.json").read_bytes() == before


def test_override_reopens_awaiting_human_once_and_preserves_research_and_english(tmp_path, monkeypatch):
    from concert_master import gitsync, pipeline
    cfg, archive, concert = concert_env(tmp_path)
    concert.path("research.en.md").write_text("existing English research")
    concert.path("content/en/cache.json").parent.mkdir(parents=True)
    concert.path("content/en/cache.json").write_text('{"existing":"cache"}')
    sp = AlbumSpotify()
    obj = pipeline.Pipeline(cfg, log=lambda *_: None)
    obj.rec._sp = sp
    write_json(concert.path("playlist.json"), {"id": "7asQzKYyob83gq6Jwcu0wH", "name": "existing", "seq": 1,
                                                "verified": True, "missing_works": []})
    monkeypatch.setattr(obj, "refresh_english", lambda _concert: {"english": "done"})
    monkeypatch.setattr(gitsync, "sync", lambda *args, **kwargs: "synced")
    result = obj.process(concert, stages=["recordings", "spotify"], push=False)
    assert result["recordings"] == "done" and result["spotify"] == "done"
    reviews = concert.status["partial_reviews"]
    assert reviews["recordings"]["state"] == reviews["spotify"]["state"] == "resolved"
    assert all(item["reassessed_policies"] for item in reviews.values())
    assert concert.path("research.en.md").read_text() == "existing English research"
    assert concert.path("content/en/cache.json").read_text() == '{"existing":"cache"}'
    calls = list(sp.calls)
    obj.process(concert, stages=["recordings", "spotify"], push=False)
    assert sp.calls == calls


def test_override_guide_input_keeps_live_programme_distinct(tmp_path, monkeypatch):
    from concert_master import research
    cfg, archive, concert = concert_env(tmp_path)
    rec = RecordingPipeline(cfg, archive, None, sp=AlbumSpotify(), log=lambda *_: None)
    rec.match(concert)
    prompts = []
    class GuideLLM:
        def ask(self, prompt, **kwargs):
            prompts.append((prompt, kwargs["kind"]))
            return "Plain English guide text"
    monkeypatch.setattr(research, "write_pair", lambda concert, name, text, llm: {"english": name + ".en.md"})
    research.write_guide(concert, GuideLLM())
    guide, selection = (prompt for prompt, kind in prompts if kind == "listening_guide"), (prompt for prompt, kind in prompts if kind == "selection_note")
    assert "Human-selected pre-listening album" in next(guide)
    assert '"programme_equivalence": "unconfirmed"' in next(selection)


def test_override_programme_change_blocks_without_reusing_old_work(tmp_path):
    cfg, _archive, concert = concert_env(tmp_path)
    sp = AlbumSpotify()
    rec = RecordingPipeline(cfg, None, None, sp=sp, log=lambda *_: None)
    first = rec.match(concert)
    before = concert.path("recordings.json").read_bytes()
    concert.save_data({**concert.data, "program": [
        {"order": 1, "composer": "John Williams", "work": "Star Wars: A New Hope (revised listing)", "version": "as_listed"}
    ]})
    with pytest.raises(RuntimeError, match="album_override_programme_material_changed"):
        rec.match(concert)
    assert concert.path("recordings.json").read_bytes() == before
    assert sp.calls == [("album", ALBUM), ("album_tracks", ALBUM)]
    assert first["works"][0]["spec"]["work"] == "Star Wars: A New Hope"


def test_override_requires_exactly_one_current_programme_work(tmp_path):
    cfg, _archive, concert = concert_env(tmp_path)
    concert.save_data({**concert.data, "program": [
        {"order": 1, "composer": "John Williams", "work": "A", "version": "as_listed"},
        {"order": 2, "composer": "John Williams", "work": "B", "version": "as_listed"},
    ]})
    before = concert.path("recordings.json").read_bytes()
    with pytest.raises(RuntimeError, match="album_override_programme_not_single_work"):
        RecordingPipeline(cfg, None, None, sp=AlbumSpotify(), log=lambda *_: None).match(concert)
    assert concert.path("recordings.json").read_bytes() == before


@pytest.mark.parametrize(("mutate", "error"), [
    (lambda sp: setattr(sp, "album_total", 15), "album_override_total_track_count_mismatch"),
    (lambda sp: sp.items.__setitem__(0, {**sp.items[0], "duration_ms": True}), "album_override_track_metadata_incomplete"),
    (lambda sp: sp.items.__setitem__(0, {**sp.items[0], "uri": "not-a-spotify-track"}), "album_override_track_metadata_incomplete"),
    (lambda sp: sp.items.__setitem__(0, None), "album_override_track_metadata_incomplete"),
    (lambda sp: sp.items.__setitem__(1, {**sp.items[1], "artists": []}), "album_override_track_metadata_incomplete"),
    (lambda sp: sp.items.__setitem__(1, {**sp.items[1], "track_number": 1}), "album_override_track_order_invalid"),
    (lambda sp: setattr(sp, "items", list(reversed(sp.items))), "album_override_track_order_invalid"),
])
def test_override_rejects_invalid_album_metadata_without_overwrite(tmp_path, mutate, error):
    cfg, _archive, concert = concert_env(tmp_path)
    before = concert.path("recordings.json").read_bytes()
    sp = AlbumSpotify()
    mutate(sp)
    with pytest.raises(RuntimeError, match=error):
        RecordingPipeline(cfg, None, None, sp=sp, log=lambda *_: None).match(concert)
    assert concert.path("recordings.json").read_bytes() == before


def test_regular_selection_change_keeps_original_invalidation(tmp_path, monkeypatch):
    from concert_master import pipeline
    cfg, _archive, concert = concert_env(tmp_path, override=False)
    original = json.loads(concert.path("recordings.json").read_text())
    original["works"][0]["chosen"] = {"status": "pass", "recording": "old"}
    write_json(concert.path("recordings.json"), original)
    changed = json.loads(json.dumps(original))
    changed["works"][0]["chosen"] = {"status": "pass", "recording": "new"}
    obj = pipeline.Pipeline(cfg, log=lambda *_: None)
    monkeypatch.setattr(obj.rec, "match", lambda _concert: changed)
    calls = []
    monkeypatch.setattr(concert, "invalidate", lambda *names: calls.append(names))
    assert obj._stage(concert, "recordings") == "done"
    assert calls == [("spotify", "guide")]


def test_override_does_not_reopen_closed_by_human(tmp_path, monkeypatch):
    from concert_master import pipeline
    cfg, _archive, concert = concert_env(tmp_path)
    status = concert.status
    for name in ("recordings", "spotify"):
        status["partial_reviews"][name]["state"] = "closed_by_human"
    concert.save_status(status)
    obj = pipeline.Pipeline(cfg, log=lambda *_: None)
    with pytest.raises(RuntimeError, match="album_override_closed_by_human"):
        obj.process(concert, stages=["recordings"], push=False)
    assert concert.stage("recordings")["state"] == "partial"
    assert concert.status["partial_reviews"]["recordings"]["state"] == "closed_by_human"
