import pytest
from concert_master import pipeline
from concert_master.archive import write_json
from concert_master.recordings import ReferencePlaylistBlocked
from test_core import env


@pytest.mark.parametrize('reason', ['permission_blocked', 'unresolved'])
def test_unreadable_reference_is_partial_without_stopping_music_pipeline(env, monkeypatch, reason):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    data = c.data; data['program'] = []; write_json(c.path('concert.json'), data)
    cfg.raw['listening_references'] = {c.data['url']: {'name': 'requested'}}
    runner = pipeline.Pipeline(cfg, log=lambda *a: None)
    def denied(*args): raise ReferencePlaylistBlocked(reason, {})
    monkeypatch.setattr(runner.rec, 'reference_playlist', denied)
    assert runner._stage(c, 'spotify') == 'partial'
    assert not c.path('playlist.json').exists()


def test_reference_auth_or_service_failure_remains_technical(env, monkeypatch):
    cfg, archive, _ = env
    c = archive.concerts()[0]; data = c.data; data['program'] = []; write_json(c.path('concert.json'), data)
    cfg.raw['listening_references'] = {c.data['url']: {'name': 'requested'}}
    runner = pipeline.Pipeline(cfg, log=lambda *a: None)
    def denied(*args): raise ReferencePlaylistBlocked('access_error', {})
    monkeypatch.setattr(runner.rec, 'reference_playlist', denied)
    with pytest.raises(ReferencePlaylistBlocked): runner._stage(c, 'spotify')
