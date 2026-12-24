import json

import pytest

from concert_master.recordings import RecordingPipeline, ReferencePlaylistBlocked
from concert_master.spotify import Spotify, SpotifyError, SpotifyRateLimited
from test_core import env


PREFERENCE = {
    "queries": ["Joe Hisaishi Budokan"],
    "name_terms": [["久石让", "hisaishi"], ["武道馆", "budokan"]],
}


def test_http_errors_carry_status_without_leaking_auth(tmp_path, monkeypatch):
    response = type("Response", (), {"status_code": 403, "text": "private", "content": b"private", "headers": {}})()
    monkeypatch.setattr("concert_master.spotify.requests.request", lambda *a, **kw: response)
    client = Spotify(cooldown_path=tmp_path / "cooldown.json")
    client.token = lambda: "opaque-fixture"
    with pytest.raises(SpotifyError) as exc:
        client.req("GET", "/playlists/private/items")
    assert exc.value.status == 403
    assert "opaque-fixture" not in str(exc.value)


def test_reference_tries_next_distinct_candidate_after_forbidden_first(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]

    class Source:
        def my_playlists(self):
            return [
                {"id": "forbidden", "name": "Joe Hisaishi Budokan"},
                {"id": "usable", "name": "久石让 武道馆"},
            ]

        def search(self, *args):
            pytest.fail("a usable owned candidate must avoid search")

        def playlist_items(self, pid):
            if pid == "forbidden":
                raise SpotifyError("GET playlist items -> 403", status=403)
            assert pid == "usable"
            return [{"uri": "spotify:track:verified", "is_playable": True}]

    out = RecordingPipeline(cfg, archive, None, sp=Source()).reference_playlist(concert, PREFERENCE)
    assert out["id"] == "usable" and out["verified"] and out["reference_only"]
    audit = json.loads(concert.path("reference-discovery.json").read_text())
    assert audit["status"] == "verified"
    assert [row["id"] for row in audit["candidates"]] == ["forbidden", "usable"]
    assert audit["candidates"][0]["result"] == "access_forbidden"


def test_all_forbidden_candidates_are_permission_blocked_and_keep_existing_playlist(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    existing = {"id": "already-verified", "verified": True, "reference_only": True}
    concert.path("playlist.json").write_text(json.dumps(existing))

    class Source:
        def my_playlists(self):
            return [{"id": "one", "name": "Joe Hisaishi Budokan"}]

        def search(self, query, kind):
            return {"playlists": {"items": [{"id": "one", "name": "Joe Hisaishi Budokan"}, {"id": "two", "name": "久石让 武道馆"}]}}

        def playlist_items(self, pid):
            raise SpotifyError("GET playlist items -> 403", status=403)

    with pytest.raises(ReferencePlaylistBlocked) as exc:
        RecordingPipeline(cfg, archive, None, sp=Source()).reference_playlist(concert, PREFERENCE)
    assert exc.value.reason == "permission_blocked"
    assert json.loads(concert.path("playlist.json").read_text()) == existing
    audit = json.loads(concert.path("reference-discovery.json").read_text())
    assert audit["block_reason"] == "permission_blocked"
    assert [row["id"] for row in audit["candidates"]] == ["one", "two"]


def test_rate_limit_is_not_converted_to_reference_gap(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]

    class Source:
        def my_playlists(self):
            return [{"id": "one", "name": "Joe Hisaishi Budokan"}]

        def playlist_items(self, pid):
            raise SpotifyRateLimited(None)

    with pytest.raises(SpotifyRateLimited):
        RecordingPipeline(cfg, archive, None, sp=Source()).reference_playlist(concert, PREFERENCE)
    assert not concert.path("playlist.json").exists()


@pytest.mark.parametrize("status", [401, 500])
def test_auth_and_server_errors_are_not_reported_as_missing_reference(env, status):
    cfg, archive, _ = env
    concert = archive.concerts()[0]

    class Source:
        def my_playlists(self):
            return [{"id": "one", "name": "Joe Hisaishi Budokan"}]

        def search(self, *args):
            return {"playlists": {"items": []}}

        def playlist_items(self, pid):
            raise SpotifyError(f"GET playlist items -> {status}", status=status)

    with pytest.raises(ReferencePlaylistBlocked) as exc:
        RecordingPipeline(cfg, archive, None, sp=Source()).reference_playlist(concert, PREFERENCE)
    assert exc.value.reason == "access_error"
    audit = json.loads(concert.path("reference-discovery.json").read_text())
    assert audit["candidates"][0]["http_status"] == status


def test_reference_discovery_limits_queries_and_candidates(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    queries = [f"Joe Hisaishi Budokan {i}" for i in range(12)]
    calls = []

    class Source:
        def my_playlists(self):
            return []

        def search(self, query, kind):
            calls.append(query)
            return {"playlists": {"items": [{"id": f"{query}-a", "name": "Joe Hisaishi Budokan"}, {"id": f"{query}-b", "name": "Joe Hisaishi Budokan"}]}}

        def playlist_items(self, pid):
            return []

    with pytest.raises(ReferencePlaylistBlocked) as exc:
        RecordingPipeline(cfg, archive, None, sp=Source()).reference_playlist(concert, {**PREFERENCE, "queries": queries})
    audit = json.loads(concert.path("reference-discovery.json").read_text())
    assert exc.value.reason == "unplayable"
    assert len(calls) == audit["limits"]["query_limit"]
    assert len(audit["candidates"]) <= audit["limits"]["candidate_limit"]
    assert not concert.path("playlist.json").exists()


def test_reference_discovery_limits_library_candidates(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]

    class Source:
        def my_playlists(self):
            return [{"id": f"candidate-{n}", "name": "Joe Hisaishi Budokan"} for n in range(20)]

        def search(self, *args):
            pytest.fail("the library cap must stop discovery before search")

        def playlist_items(self, pid):
            return []

    with pytest.raises(ReferencePlaylistBlocked):
        RecordingPipeline(cfg, archive, None, sp=Source()).reference_playlist(concert, PREFERENCE)
    audit = json.loads(concert.path("reference-discovery.json").read_text())
    assert len(audit["candidates"]) == audit["limits"]["candidate_limit"]
