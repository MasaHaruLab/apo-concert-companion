import json
import pytest
from concert_master import pipeline, partial_review
from test_core import env


def runner(env, monkeypatch, outcomes):
    cfg,a,m=env;c=a.concerts()[0];calls=[]
    def stage(self,c,name):
        calls.append(name);return outcomes.get(name,'done')
    monkeypatch.setattr(pipeline.Pipeline,'_stage',stage)
    monkeypatch.setattr(pipeline.gitsync,'sync',lambda *a,**kw:'synced')
    return pipeline.Pipeline(cfg,log=lambda *a:None),c,calls


def test_all_partial_stages_review_once_then_wait_for_human(env,monkeypatch):
    p,c,calls=runner(env,monkeypatch,{'recordings':'partial','spotify':'partial','research':'partial','guide':'partial'})
    p.process(c,push=False)
    for stage in ['recordings','spotify','research','guide']:
        assert calls.count(stage)==2
        assert c.status['partial_reviews'][stage]['state']=='awaiting_human'
        assert c.stage(stage)['state']=='partial'
    p.process(c,push=False)
    assert len(calls)==9  # four stages twice + issue once


def test_successful_review_resolves_without_redoing_completed_research(env,monkeypatch):
    p,c,calls=runner(env,monkeypatch,{})
    c.set_stage('recordings','partial');c.set_stage('research','done')
    p.process(c,push=False)
    assert calls.count('recordings')==1 and 'research' not in calls
    assert c.status['partial_reviews']['recordings']['state']=='resolved'


def test_human_closure_requires_explicit_confirmation_and_preserves_partial(env,monkeypatch):
    p,c,calls=runner(env,monkeypatch,{'recordings':'partial'})
    p.process(c,push=False)
    with pytest.raises(ValueError):partial_review.close(c,'recordings','')
    partial_review.close(c,'recordings','你明确确认此录音当前无Spotify资源')
    p.process(c,push=False)
    assert calls.count('recordings')==2
    assert c.stage('recordings')['state']=='partial'
    assert c.status['partial_reviews']['recordings']['state']=='closed_by_human'


def test_new_material_reopens_closed_review_via_invalidation(env,monkeypatch):
    p,c,calls=runner(env,monkeypatch,{'recordings':'partial'})
    p.process(c,push=False);partial_review.close(c,'recordings','你确认资源缺口')
    c.invalidate('recordings');p.process(c,push=False)
    assert calls.count('recordings')==4
    assert c.status['partial_reviews']['recordings']['state']=='awaiting_human'


def test_human_confirmation_never_enters_public_export(env,monkeypatch):
    p,c,calls=runner(env,monkeypatch,{'recordings':'partial'})
    p.process(c,push=False);partial_review.close(c,'recordings','PRIVATE_CONFIRMATION_SENTINEL')
    from concert_master.indexer import _summary
    import json
    exported=_summary(c)
    assert exported['partial_reviews']['recordings']['state']=='closed_by_human'
    assert 'PRIVATE_CONFIRMATION_SENTINEL' not in json.dumps(exported)


def test_missing_recheck_is_witness_bound_resumable_and_preserves_human_closure(env):
    _, archive, _ = env
    c = archive.concerts()[0]
    c.set_stage('recordings', 'partial')
    partial_review.begin(c, 'recordings')
    c.set_stage('recordings', 'partial')
    assert c.status['partial_reviews']['recordings']['state'] == 'awaiting_human'
    assert partial_review.start_missing_recheck(c, 'request-1234', 'a' * 64, 'programme-a', ['Work'])
    assert partial_review.reopen_for_missing_recheck(c, ['recordings'], 'request-1234') == ['recordings']
    assert c.status['partial_reviews']['recordings']['history'][0]['state'] == 'awaiting_human'
    partial_review.record_missing_recheck_work(c, 'Work', state='completed', reason='no_catalogue_match_this_recheck')
    partial_review.complete_missing_recheck(c)
    assert not partial_review.start_missing_recheck(c, 'request-1234', 'a' * 64, 'programme-a', ['Work'])
    with pytest.raises(RuntimeError):
        partial_review.start_missing_recheck(c, 'request-1234', 'b' * 64, 'programme-a', ['Work'])
    c.status['partial_reviews']['recordings']['state'] = 'closed_by_human'; c.save_status(c.status)
    assert partial_review.reopen_for_missing_recheck(c, ['recordings'], 'other-request') == []


def test_missing_recheck_private_discovery_never_enters_public_summary(env):
    from concert_master.archive import write_json
    from concert_master.indexer import _summary
    _, archive, _ = env; c = archive.concerts()[0]
    write_json(c.path('playlist.json'), {'name':'fixture', 'url':'https://open.spotify.com/playlist/x',
                                         'verified':True, 'missing_works':['Work']})
    partial_review.start_missing_recheck(c, 'request-1234', 'a' * 64, 'programme-a', ['Work'])
    partial_review.record_missing_recheck_work(c, 'Work', state='completed',
        discovery=[{'query':'PRIVATE_QUERY_SENTINEL', 'ids':['PRIVATE_CANDIDATE_SENTINEL']}])
    partial_review.complete_missing_recheck(c)
    exported = _summary(c)
    text = json.dumps(exported)
    assert 'PRIVATE_QUERY_SENTINEL' not in text and 'PRIVATE_CANDIDATE_SENTINEL' not in text and 'a' * 64 not in text
    assert exported['playlist']['missing_works_rechecked_indexes'] == [0]


def test_missing_recheck_catalogue_query_removes_only_explanatory_title_tail():
    from concert_master.recordings import _catalogue_title
    assert _catalogue_title('Forest — Tone Poem (1936)') == 'Forest'
    assert _catalogue_title('Jeux (complete ballet)') == 'Jeux'


def test_completed_missing_recheck_retries_publication_without_catalogue_or_llm(env, monkeypatch):
    import hashlib
    from concert_master.archive import write_json
    from concert_master.recordings import SELECTION_POLICY
    cfg, archive, _ = env; c = archive.concerts()[0]
    write_json(c.path('recordings.json'), {'works':[{'spec':{'work':'Work', 'selection_policy':SELECTION_POLICY}, 'chosen':None}]})
    c.set_stage('recordings', 'partial'); partial_review.begin(c, 'recordings'); c.set_stage('recordings', 'partial')
    c.set_stage('spotify', 'partial'); partial_review.begin(c, 'spotify'); c.set_stage('spotify', 'partial')
    fingerprint = hashlib.sha256(json.dumps(c.data.get('program') or [], sort_keys=True).encode()).hexdigest()
    partial_review.start_missing_recheck(c, 'request-1234', 'a' * 64, fingerprint, ['Work'])
    partial_review.complete_missing_recheck(c)
    p = pipeline.Pipeline(cfg, log=lambda *a: None); synced=[]
    monkeypatch.setattr(p.rec, 'prepare_missing_recheck', lambda *a: (_ for _ in ()).throw(AssertionError('catalogue called')))
    monkeypatch.setattr(p, '_stage', lambda *a: (_ for _ in ()).throw(AssertionError('stage/LLM called')))
    monkeypatch.setattr(p, 'refresh_english', lambda *a: (_ for _ in ()).throw(AssertionError('english model called')))
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: synced.append(1) or 'synced')
    ran = p.process(c, push=False, missing_recheck={'request_id':'request-1234', 'confirmation_source_hash':'a' * 64})
    assert ran['missing_recheck'] == 'publication_retry' and synced


def test_missing_recheck_skips_human_closed_recordings_without_catalogue(env, monkeypatch):
    from concert_master.archive import write_json
    cfg, archive, _ = env; c = archive.concerts()[0]
    write_json(c.path('recordings.json'), {'works':[{'spec':{'work':'Work'}, 'chosen':None}]})
    c.set_stage('recordings', 'partial'); partial_review.begin(c, 'recordings'); c.set_stage('recordings', 'partial')
    partial_review.close(c, 'recordings', 'confirmed')
    p = pipeline.Pipeline(cfg, log=lambda *a: None)
    monkeypatch.setattr(p.rec, 'prepare_missing_recheck', lambda *a: (_ for _ in ()).throw(AssertionError('catalogue called')))
    monkeypatch.setattr(p, 'refresh_english', lambda *a: (_ for _ in ()).throw(AssertionError('english model called')))
    monkeypatch.setattr(pipeline, 'archive_previous_selection', lambda *a: None)
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: 'synced')
    assert p.process(c, push=False, missing_recheck={'request_id':'request-1234', 'confirmation_source_hash':'a' * 64})['missing_recheck'] == 'publication_retry'


def test_missing_recheck_prepare_429_defers_without_public_review_mark(env, monkeypatch):
    import time
    from concert_master.archive import write_json
    from concert_master.spotify import SpotifyRateLimited
    from concert_master.indexer import _summary
    from concert_master.recordings import SELECTION_POLICY
    cfg, archive, _ = env; c = archive.concerts()[0]
    write_json(c.path('recordings.json'), {'works':[{'spec':{'work':'Work', 'selection_policy':SELECTION_POLICY}, 'chosen':None}]})
    write_json(c.path('playlist.json'), {'name':'fixture', 'url':'https://open.spotify.com/playlist/x', 'verified':True, 'missing_works':['Work']})
    for name in ('recordings','spotify'):
        c.set_stage(name, 'partial'); partial_review.begin(c, name); c.set_stage(name, 'partial')
    assert c.status['partial_reviews']['recordings']['state'] == 'awaiting_human'
    p = pipeline.Pipeline(cfg, log=lambda *a: None)
    monkeypatch.setattr(pipeline, 'archive_previous_selection', lambda *a: None)
    monkeypatch.setattr(p.rec, 'prepare_missing_recheck', lambda *a: (_ for _ in ()).throw(SpotifyRateLimited(time.time()+60)))
    with pytest.raises(SpotifyRateLimited):
        p.process(c, push=False, missing_recheck={'request_id':'request-1234', 'confirmation_source_hash':'a' * 64})
    assert c.status['missing_recheck']['state'] == 'deferred'
    assert c.status['partial_reviews']['recordings']['state'] == 'pending'
    assert _summary(c)['playlist'].get('missing_works_rechecked_indexes') != [0]
    resumed=[]
    monkeypatch.setattr(p.rec, 'prepare_missing_recheck', lambda *a: resumed.append('prepare') or ['Work'])
    monkeypatch.setattr(p.rec, 'match', lambda concert: {'works':[{'spec':{'work':'Work','selection_policy':SELECTION_POLICY}, 'chosen':{'status':'pass'}}]})
    monkeypatch.setattr(p.rec, 'build_playlist', lambda *a: resumed.append('playlist') or {'verified':True,'missing_works':[]})
    monkeypatch.setattr(pipeline, 'write_guide', lambda *a: None)
    monkeypatch.setattr(p, 'refresh_english', lambda *a: {})
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: 'synced')
    p.process(c, push=False, missing_recheck={'request_id':'request-1234', 'confirmation_source_hash':'a' * 64})
    assert resumed == ['prepare','playlist']


def test_missing_recheck_real_pipeline_calls_prepare_match_and_playlist_readback(env, monkeypatch):
    from concert_master.archive import write_json
    from concert_master.recordings import SELECTION_POLICY
    cfg, archive, _ = env; c = archive.concerts()[0]; calls=[]
    write_json(c.path('recordings.json'), {'works':[{'spec':{'work':'Work', 'selection_policy':SELECTION_POLICY}, 'chosen':None}]})
    write_json(c.path('playlist.json'), {'id':'existing-playlist', 'tracks':[]})
    for name in ('recordings','spotify'):
        c.set_stage(name, 'partial'); partial_review.begin(c, name); c.set_stage(name, 'partial')
    c.set_stage('research', 'done'); c.set_stage('guide', 'done')
    p = pipeline.Pipeline(cfg, log=lambda *a: None)
    monkeypatch.setattr(pipeline, 'archive_previous_selection', lambda *a: None)
    monkeypatch.setattr(p.rec, 'prepare_missing_recheck', lambda *a: calls.append('prepare') or ['Work'])
    def match(concert):
        calls.append('match'); data={'works':[{'spec':{'work':'Work','selection_policy':SELECTION_POLICY}, 'chosen':{'status':'pass'}}]}
        write_json(concert.path('recordings.json'), data); return data
    monkeypatch.setattr(p.rec, 'match', match)
    def build(concert):
        assert json.loads(concert.path('playlist.json').read_text())['id'] == 'existing-playlist'
        calls.append('playlist')
        write_json(concert.path('playlist.json'), {'id':'existing-playlist', 'verified':True,
                                                   'tracks':['spotify:track:selected'], 'missing_works':[]})
        return json.loads(concert.path('playlist.json').read_text())
    monkeypatch.setattr(p.rec, 'build_playlist', build)
    monkeypatch.setattr(pipeline, 'write_guide', lambda *a: calls.append('guide'))
    monkeypatch.setattr(p, 'refresh_english', lambda *a: {})
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: 'synced')
    p.process(c, push=False, missing_recheck={'request_id':'request-1234', 'confirmation_source_hash':'a' * 64})
    assert calls[:3] == ['prepare','match','playlist'] and 'guide' in calls
    assert json.loads(c.path('playlist.json').read_text())['tracks'] == ['spotify:track:selected']
    assert (write_json and c.stage('spotify')['state'] == 'done')


def test_unannounced_programme_recheck_refreshes_official_source_once(env,monkeypatch):
    p,c,calls=runner(env,monkeypatch,{'recordings':'partial','research':'partial','guide':'partial'})
    data=c.data;data['program']=[];c.save_data(data)
    source=[]
    monkeypatch.setattr(pipeline.Monitor,'run',lambda self,*args,**kw: source.append(kw) or {'errors':[]})
    p.process(c,push=False);p.process(c,push=False)
    assert len(source)==1 and source[0]['only_url']==c.data['url'] and source[0]['force'] is True


def test_native_human_close_refreshes_batch_waiting_notice_before_publish(env,monkeypatch):
    from types import SimpleNamespace
    from concert_master import cli,site,season
    p,c,calls=runner(env,monkeypatch,{'recordings':'partial'})
    p.process(c,push=False)
    cfg=env[0]
    rec={'state':'partial','results':{c.id:{n:c.stage(n)['state'] for n in pipeline.ORDER}},
         'review_requests':[{'id':c.id,'stage':'recordings','state':'awaiting_human'}]}
    season._save(cfg,rec);published=[]
    monkeypatch.setattr(site,'deploy',lambda cfg:published.append(season.last(cfg)))
    cli.cmd_partial_review(cfg,SimpleNamespace(review_action='close',concert=c.id,stage='recordings',confirmation='你已手动核验无资源'),lambda *a:None)
    assert published[0]['review_requests']==[]
    assert published[0]['state']=='closed_with_gaps'


def test_programme_pending_is_nonterminal_and_reopens_only_for_new_policy(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    c.set_stage('spotify', 'partial')
    assert partial_review.programme_pending(c, 'spotify', 'reference:a', 'decl-record')
    item = c.status['partial_reviews']['spotify']
    assert item['state'] == 'programme_pending'
    assert item['reason'] == 'programme_pending'
    assert item['reassessed_policies'] == ['reference:a']
    assert partial_review.begin(c, 'spotify') is False
    assert partial_review.is_terminal(c, 'spotify') is False
    assert partial_review.reassess_for_policy(c, ['spotify'], 'reference:a') is False
    assert partial_review.reassess_for_policy(c, ['spotify'], 'reference:b') is True
    assert c.status['partial_reviews']['spotify']['state'] == 'pending'
