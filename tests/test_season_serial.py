import json
import pytest
from concert_master import season, pipeline, site
from concert_master.recordings import _surnames, _performer_keys, RecordingPipeline
from test_core import env, FACTS


def seed_two(env):
    cfg, archive, monitor = env
    for day in ('2027-02-12', '2027-02-18'):
        facts = json.loads(json.dumps(FACTS))
        facts['url'] = f'https://aucklandphil.nz/concert/{day}/'
        facts['title'] = day
        facts['performances'][0]['date'] = day
        monitor.upsert(facts['url'], facts, day, None)
    return cfg, archive, [c for c in archive.concerts() if c.date.year == 2027]


def test_missing_recheck_subset_continues_after_first_guide_failure(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    # Add exactly one more target; season.run itself remains responsible for
    # serial callbacks/publication between the three isolated concerts.
    facts = json.loads(json.dumps(FACTS)); facts['url'] = 'https://aucklandphil.nz/concert/2027-02-25/'
    facts['title'] = 'third'; facts['performances'][0]['date'] = '2027-02-25'
    env[2].upsert(facts['url'], facts, 'third', None)
    cs = [c for c in archive.concerts() if c.date.year == 2027]
    seen=[]
    def process(self, concert, *args, **kwargs):
        seen.append(concert.id)
        for name in pipeline.ORDER: concert.set_stage(name, 'done')
        if concert.id == cs[0].id: concert.set_stage('guide', 'failed', error='English gate')
        return {'guide':'failed: English gate'} if concert.id == cs[0].id else {}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    monkeypatch.setattr(site, 'deploy', lambda cfg: 'deployed')
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **kw: 'synced')
    rec = season.run(cfg, lambda *a: None, deploy=True, concert_ids=[c.id for c in cs],
                     missing_recheck_request_id='request-1234', missing_recheck_confirmation_source_hash='a'*64)
    assert seen == [c.id for c in cs]
    assert rec['results'][cs[0].id]['guide'] == 'failed'


def test_structured_performer_and_work_search():
    cand = {'conductor': {'name': 'Giordano Bellincampi'}, 'soloists': [{'name': 'Vilde Frang', 'instrument': 'violin'}]}
    assert _surnames(cand) == ['bellincampi', 'frang']
    assert _performer_keys(cand)['Vilde Frang'] == ['frang']
    class Search:
        def search(self, q, kind):
            assert isinstance(q, str) and 'Concerto' in q
            return {}
    obj = RecordingPipeline.__new__(RecordingPipeline)
    obj._sp = Search()
    assert obj._search_albums({'composer': {'name': 'Korngold'}, 'work': {'title': 'Violin Concerto'}}, cand) == {}


def test_resume_skips_success_and_publishes_before_next(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    first = cs[0]
    first.set_stage('research', 'done')
    first.path('research.md').write_text('already researched')
    first.set_stage('recordings', 'partial')
    first.set_stage('spotify', 'partial')
    (cfg.local_dir / 'season-check.json').write_text(json.dumps({'state': 'running', 'started_at': 'old-start'}))
    events = []
    def stage(self, c, name):
        events.append(('stage', c.id, name))
        return 'partial' if c.id == first.id and name in ('recordings', 'spotify') else 'done'
    monkeypatch.setattr(pipeline.Pipeline, '_stage', stage)
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: 'pushed')
    monkeypatch.setattr(site, 'deploy', lambda cfg: events.append(('publish', season.last(cfg)['current_concert'])) or 'deployed')
    rec = season.run(cfg, lambda *a: None, deploy=True)
    assert first.path('research.md').read_text() == 'already researched'
    assert ('stage', first.id, 'research') not in events
    assert ('stage', first.id, 'recordings') in events
    pub = events.index(('publish', first.id))
    nxt = next(i for i, e in enumerate(events) if e[:2] == ('stage', cs[1].id))
    assert pub < nxt
    assert len(rec['published_concerts']) == 2
    assert rec['state'] == 'partial'  # preserved missing recordings cannot be called complete
    assert rec['previous_started_at'] == 'old-start'


def test_publish_failure_preserves_preparation_and_continues_next(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    seen = []
    def process(self, c, *args, **kwargs):
        seen.append(c.id)
        for name in pipeline.ORDER:
            c.set_stage(name, "done")
        return {}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    def fail(cfg):
        raise RuntimeError('provider private detail')
    monkeypatch.setattr(site, 'deploy', fail)
    rec = season.run(cfg, lambda *a: None, deploy=True, concert_ids=[c.id for c in cs])
    assert seen == [c.id for c in cs]
    assert rec['state'] == 'publication_blocked' and rec['preparation_state'] == 'done'
    assert rec['finished_at'] and not rec['published_concerts']
    assert set(rec['publication_errors']) == {c.id for c in cs}
    assert 'private' not in str(rec)
    assert season.public(rec)['publication_errors'] == rec['publication_errors']


def test_later_successful_snapshot_clears_previous_publish_failures(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    def process(self, c, *args, **kwargs):
        for name in pipeline.ORDER: c.set_stage(name, 'done')
        return {}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    calls = []
    def deploy(cfg):
        calls.append(1)
        if len(calls) == 1: raise RuntimeError('English reading is incomplete')
        return 'deployed'
    monkeypatch.setattr(site, 'deploy', deploy)
    rec = season.run(cfg, lambda *a: None, deploy=True, concert_ids=[c.id for c in cs])
    assert rec['state'] == 'done' and not rec['publication_errors']
    assert {row['id'] for row in rec['published_concerts']} == {c.id for c in cs}


def test_failed_stage_does_not_publish_or_start_next(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    (cfg.local_dir / 'season-check.json').write_text(json.dumps({'state': 'running'}))
    seen = []; publications = []
    def stage(self, c, name):
        seen.append((c.id, name))
        if name == 'issue':
            raise RuntimeError('authentication rejected')
        return 'done'
    monkeypatch.setattr(pipeline.Pipeline, '_stage', stage)
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: 'pushed')
    monkeypatch.setattr(site, 'deploy', lambda cfg: publications.append('unexpected'))
    with pytest.raises(RuntimeError, match='preparation incomplete'):
        season.run(cfg, lambda *a: None, deploy=True)
    assert not publications
    assert all(cid == cs[0].id for cid, _ in seen)
    assert season.last(cfg)['state'] == 'failed'


def test_matching_retries_only_unresolved_work_and_keeps_passes(env, monkeypatch):
    from concert_master.recordings import CRITERIA_VERSION
    cfg, archive, _ = env
    c = archive.concerts()[0]
    kept = {'status': 'pass', 'track_ids': ['keep-existing']}
    candidate = {'conductor': {'name': 'Sakari Oramo'}, 'soloists': []}
    rec = {'criteria': CRITERIA_VERSION, 'researched_at': '2026-10-14T00:00:00+00:00', 'works': [
        {'spec': {'composer': 'Beethoven', 'work': 'Piano Concerto'}, 'chosen': kept},
        {'spec': {'composer': 'Bartok', 'work': 'Wooden Prince'}, 'candidates': [candidate]}]}
    c.path('recordings.json').write_text(json.dumps(rec))
    obj = RecordingPipeline(cfg, archive, None, log=lambda *a: None); obj.retry_now = True
    tried = []
    def match(spec, cand, **kwargs):
        tried.append(spec['work'])
        return {'status': 'pass', 'selection': {'track_ids': ['new-match']}}
    monkeypatch.setattr(obj, '_try_candidate', match)
    monkeypatch.setattr(obj, 'research', lambda c: pytest.fail('existing research must not be redone'))
    out = obj.match(c)
    assert out['works'][0]['chosen'] == kept
    assert tried == ['Wooden Prince']
    assert out['works'][1]['chosen']['status'] == 'pass'


def test_explicit_year_resume_survives_an_empty_successful_check(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    (cfg.local_dir / 'season-check.json').write_text(json.dumps({'state': 'done', 'new_concerts': []}))
    seen = []
    def process(self, c, *args, **kwargs):
        seen.append(c.id)
        for name in pipeline.ORDER:
            c.set_stage(name, 'done')
        return {}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    monkeypatch.setattr(pipeline.Monitor, 'run', lambda *a, **k: pytest.fail('resume must not rediscover'))
    rec = season.run(cfg, lambda *a: None, resume_year=2027)
    assert seen == [c.id for c in cs]
    assert rec['state'] == 'done'


def test_publish_existing_ready_content_before_expensive_missing_content(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    for name in pipeline.ORDER[:4]:
        cs[1].set_stage(name, 'done')
    events = []
    def process(self, c, *args, **kwargs):
        events.append(('process', c.id))
        for name in pipeline.ORDER:
            c.set_stage(name, 'done')
        return {}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    monkeypatch.setattr(site, 'deploy', lambda cfg: events.append(('publish', season.last(cfg)['current_concert'])) or 'deployed')
    season.run(cfg, lambda *a: None, resume_year=2027, deploy=True)
    assert events[:3] == [('process', cs[1].id), ('publish', cs[1].id), ('process', cs[0].id)]


def test_runner_update_preserves_dirty_outputs_with_rebase_config(tmp_path):
    import subprocess, shlex
    from pathlib import Path
    def git(where, *args):
        return subprocess.run(['git', '-C', str(where), *args], check=True, capture_output=True, text=True)
    remote = tmp_path / 'remote.git'; subprocess.run(['git', 'init', '--bare', str(remote)], check=True, capture_output=True)
    runner = tmp_path / 'runner'; runner.mkdir()
    git(runner, 'init', '-b', 'main'); git(runner, 'config', 'user.email', 'test@example.invalid'); git(runner, 'config', 'user.name', 'Test')
    (runner / 'output.txt').write_text('saved output')
    git(runner, 'add', 'output.txt'); git(runner, 'commit', '-m', 'seed'); git(runner, 'remote', 'add', 'origin', str(remote)); git(runner, 'push', 'origin', 'main')
    peer = tmp_path / 'peer'; subprocess.run(['git', 'clone', '-b', 'main', str(remote), str(peer)], check=True, capture_output=True)
    git(peer, 'config', 'user.email', 'test@example.invalid'); git(peer, 'config', 'user.name', 'Test')
    (peer / 'fix.txt').write_text('workflow fix'); git(peer, 'add', 'fix.txt'); git(peer, 'commit', '-m', 'fix'); git(peer, 'push', 'origin', 'main')
    git(runner, 'config', 'pull.rebase', 'true'); (runner / 'output.txt').write_text('unsynced output preserved')
    workflow = (Path(__file__).resolve().parents[1] / 'examples/github-workflows/season-check.yml').read_text()
    line = next(l.strip() for l in workflow.splitlines() if l.strip().startswith('git pull '))
    command = shlex.split(line.replace('"$CM_GIT_REMOTE"', 'origin').replace('"${GITHUB_REF_NAME}"', 'main'))
    subprocess.run(command, cwd=runner, check=True, capture_output=True, text=True)
    assert (runner / 'fix.txt').read_text() == 'workflow fix'
    assert (runner / 'output.txt').read_text() == 'unsynced output preserved'


def test_unannounced_programme_never_creates_empty_spotify_playlist(env, monkeypatch):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    d = c.data; d['program'] = []; c.save_data(d)
    obj = pipeline.Pipeline(cfg, log=lambda *a: None)
    monkeypatch.setattr(obj.rec, 'build_playlist', lambda c: pytest.fail('no programme: must not create a playlist'))
    monkeypatch.setattr(obj.rec, 'match', lambda c: pytest.fail('must not invent programme research'))
    assert obj._stage(c, 'recordings') == 'partial'
    assert obj._stage(c, 'spotify') == 'skipped'
    assert obj._stage(c, 'research') == 'partial'
    assert obj._stage(c, 'guide') == 'partial'
    assert not c.path('playlist.json').exists()
    assert '尚未取得已确认的演出曲目' in c.path('listening-guide.md').read_text()


def test_explicit_subset_does_not_repeat_original_season(env, monkeypatch):
    cfg, archive, cs = seed_two(env); seen = []
    def process(self, c, *args, **kwargs):
        seen.append(c.id)
        for name in pipeline.ORDER: c.set_stage(name, 'done')
        return {}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    monkeypatch.setattr(pipeline.Monitor, 'run', lambda *a, **k: pytest.fail('no rediscovery in explicit subset'))
    season.run(cfg, lambda *a: None, resume_year=2027, concert_ids=[cs[1].id])
    assert seen == [cs[1].id]


def test_explicit_pending_event_refreshes_without_broadening_series(env, monkeypatch):
    import datetime as dt
    from concert_master.orchestra import Monitor
    cfg, archive, m = env
    facts = json.loads(json.dumps(FACTS)); facts['program'] = []; facts['series'] = 'Film with Orchestra'
    facts['url'] = 'https://aucklandphil.nz/concert/explicit-event/'; facts['performances'][0]['date'] = '2027-08-27'
    m.upsert(facts['url'], facts, 'pending', None)
    cfg.raw['orchestra']['explicit_urls'] = [facts['url']]
    m = Monitor(cfg, archive, None, log=lambda *a: None)
    monkeypatch.setattr(m, 'discover', lambda: [facts['url']])
    monkeypatch.setattr('concert_master.orchestra.http_get', lambda url: '<main>Film with Orchestra 2027</main>')
    monkeypatch.setattr(m, 'talks_excerpt', lambda: '')
    ready = json.loads(json.dumps(facts)); ready['program'] = FACTS['program']
    monkeypatch.setattr(m, 'extract', lambda *a: ready)
    monkeypatch.setattr(m, 'is_material_change', lambda *a: True)
    rep = m.run(dt.date(2026,10,15), new_only=True)
    assert rep['changed']
    assert archive.by_url(facts['url']).data['program']
    assert cfg.raw['orchestra']['series'] == ['Classic Series', 'The New Zealand Herald Premier Series']


def test_changed_programme_reaches_pipeline_processing(env, monkeypatch):
    cfg, archive, _ = env; c = archive.concerts()[0]; seen = []
    monkeypatch.setattr(pipeline.Monitor, 'run', lambda *a, **k: {'changed': [c.id], 'new': [], 'errors': []})
    monkeypatch.setattr(pipeline.Pipeline, 'process', lambda self, c, *a, **k: seen.append(c.id) or {})
    obj = pipeline.Pipeline(cfg, log=lambda *a: None)
    monkeypatch.setattr(obj, 'today', lambda: c.date)
    obj.run(new_only=True, jobs=1, on_processed=lambda *a: None)
    assert seen == [c.id]


def test_named_reference_playlist_is_read_back_without_creation(env):
    cfg, archive, _ = env; c = archive.concerts()[0]
    class SpotifyReadOnly:
        def my_playlists(self): return [{'id':'budokan-existing','name':'久石让 武道馆 2008'}]
        def search(self, query, kind): pytest.fail('existing library match must avoid unnecessary search')
        def playlist_items(self, pid):
            assert pid == 'budokan-existing'
            return [{'uri':'spotify:track:existing','is_playable':True}]
    rec = RecordingPipeline(cfg, archive, None, sp=SpotifyReadOnly())
    p = rec.reference_playlist(c, {'queries':['Joe Hisaishi Budokan'], 'name_terms':[['久石让','hisaishi'],['武道馆','budokan']]})
    assert p['id'] == 'budokan-existing' and p['reference_only'] and p['verified']


def test_reference_without_matching_playlist_does_not_fabricate(env):
    cfg, archive, _ = env; c = archive.concerts()[0]
    class Missing:
        def my_playlists(self): return []
        def search(self, *a): return {'playlists': {'items':[]}}
    rec = RecordingPipeline(cfg, archive, None, sp=Missing())
    with pytest.raises(RuntimeError, match='no empty or substitute playlist was created'):
        rec.reference_playlist(c, {'queries':['Joe Hisaishi Budokan'], 'name_terms':[['hisaishi'],['budokan']]})
    assert not c.path('playlist.json').exists()


def test_preferred_saturday_performance_is_not_replaced_by_friday(env):
    cfg, archive, m = env
    facts = json.loads(json.dumps(FACTS)); url = 'https://aucklandphil.nz/concert/star-wars-a-new-hope-in-concert-2/'
    facts['url'] = url
    friday = dict(facts['performances'][0], date='2027-09-17'); saturday = dict(friday, date='2027-09-18')
    facts['performances'] = [friday,saturday]
    cfg.raw['performance_preferences'] = {url:'2027-09-18'}
    m.upsert(url, facts, 'official-facts', None)
    c = archive.by_url(url)
    assert c.data['performances'] == [saturday]
    assert c.id.startswith('2027-09-18-')
    facts['performances'] = [friday]
    with pytest.raises(ValueError, match='not confirmed'):
        m.preferred_performance(url, facts)


def test_native_cli_exits_nonzero_for_publication_blocked(env, monkeypatch, capsys):
    from concert_master import cli
    from types import SimpleNamespace
    cfg, _, _ = env
    monkeypatch.setattr(season, 'run', lambda *a, **k: {'state': 'publication_blocked', 'preparation_state': 'done'})
    args = SimpleNamespace(trigger='test', deploy=True, resume_year=2027, concert_id=['test'])
    with pytest.raises(SystemExit) as error:
        cli.cmd_season_check(cfg, args, lambda *a: None)
    assert error.value.code == 2
    assert json.loads(capsys.readouterr().out)['state'] == 'publication_blocked'


def test_retained_english_pair_is_not_counted_as_current_publication(env, monkeypatch):
    cfg, archive, cs = seed_two(env)
    def process(self, c, *args, **kwargs):
        for name in pipeline.ORDER: c.set_stage(name, 'done')
        return {}
    class Receipt(str):
        publication = {'published_ids':[cs[1].id], 'retained_ids':[cs[0].id],
                       'blockers':{cs[0].id:{'reason':'english_pending','files':['listening-guide.md']}}}
    monkeypatch.setattr(pipeline.Pipeline, 'process', process)
    monkeypatch.setattr(site, 'deploy', lambda cfg: Receipt('deployed paired snapshot'))
    rec = season.run(cfg, lambda *a: None, deploy=True, concert_ids=[c.id for c in cs])
    assert rec['state'] == 'publication_blocked'
    assert rec['preparation_state'] == 'done'
    assert [row['id'] for row in rec['published_concerts']] == [cs[1].id]
    assert rec['publication_errors'][cs[0].id]['reason'] == 'english_pending'
