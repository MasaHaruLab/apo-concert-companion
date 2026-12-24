import copy

import pytest

from test_core import env
from concert_master import indexer, user_playlist
from concert_master.archive import read_json, write_json


def test_user_playlist_is_idempotent_and_public_without_changing_music(env):
    _, archive, _ = env
    c = archive.concerts()[0]
    c.set_stage("spotify", "skipped")
    others = {k: v for k, v in c.status["stages"].items() if k != "spotify"}
    original = copy.deepcopy(c.data)
    pid = "5HvXOIGIUCmP7uicDCWvKf"
    link = f"{c.id}={pid}"
    assert user_playlist.associate(archive, [link]) == [c.id]
    saved = read_json(c.path("user-linked-playlist.json"))
    assert saved["verified"] is False and saved["items_readback"] == "not_requested"
    status = copy.deepcopy(c.status)
    assert status["stages"]["spotify"]["state"] == "done"  # the owner made this playlist
    assert {k: v for k, v in status["stages"].items() if k != "spotify"} == others
    user_playlist.associate(archive, [link])
    assert read_json(c.path("user-linked-playlist.json")) == saved
    assert c.status == status and c.data == original and not c.path("playlist.json").exists()
    public = indexer._summary(c, archive)
    assert public["playlist"] is None
    assert public["user_linked_playlist"] == {"url": f"https://open.spotify.com/playlist/{pid}", "source": "user_provided", "verified": False}


def test_conflict_or_invalid_batch_does_not_write(env):
    _, archive, _ = env
    c = archive.concerts()[0]
    write_json(c.path("playlist.json"), {"id": "x" * 22})
    with pytest.raises(ValueError, match="conflicts"):
        user_playlist.associate(archive, [f"{c.id}={'y' * 22}"])
    assert not c.path("user-linked-playlist.json").exists()
    write_json(c.path("playlist.json"), {"url": "https://open.spotify.com/playlist/" + "x" * 22})
    with pytest.raises(ValueError, match="conflicts"):
        user_playlist.associate(archive, [f"{c.id}={'y' * 22}"])
    with pytest.raises(ValueError):
        user_playlist.associate(archive, [f"{c.id}=bad"])
