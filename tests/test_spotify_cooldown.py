import pytest
from concert_master import spotify
from test_core import env


def test_long_retry_after_is_never_truncated_or_retried_in_same_call(tmp_path,monkeypatch):
    calls=[]
    response=type('Response',(),{'status_code':429,'headers':{'Retry-After':'300'}})()
    monkeypatch.setattr(spotify.requests,'request',lambda *a,**kw:calls.append(1) or response)
    monkeypatch.setattr(spotify.time,'sleep',lambda *a:pytest.fail('must defer, not hammer or block'))
    obj=spotify.Spotify(cooldown_path=tmp_path/'cooldown.json');obj.token=lambda:'opaque-fixture'
    with pytest.raises(spotify.SpotifyRateLimited) as e:obj.req('GET','/albums/example/tracks')
    assert e.value.retry_after>=300 and len(calls)==1
    again=spotify.Spotify(cooldown_path=tmp_path/'cooldown.json');again.token=lambda:pytest.fail('cooldown must precede auth/network')
    with pytest.raises(spotify.SpotifyRateLimited):again.req('GET','/me')
    assert len(calls)==1


def test_expired_cooldown_allows_next_native_request(tmp_path,monkeypatch):
    import json
    p=tmp_path/'cooldown.json';p.write_text(json.dumps({'retry_at':1000}))
    monkeypatch.setattr(spotify.time,'time',lambda:1001)
    response=type('Response',(),{'status_code':200,'content':b'{}','json':lambda self:{'ok':True}})()
    monkeypatch.setattr(spotify.requests,'request',lambda *a,**kw:response)
    obj=spotify.Spotify(cooldown_path=p);obj.token=lambda:'opaque-fixture'
    assert obj.req('GET','/me')=={'ok':True}


def test_rate_limit_during_partial_review_does_not_consume_review(env,monkeypatch):
    import time
    from test_partial_review import runner
    from concert_master import pipeline
    p,c,calls=runner(env,monkeypatch,{})
    c.set_stage('recordings','partial')
    monkeypatch.setattr(pipeline.Pipeline,'_stage',lambda *a: (_ for _ in ()).throw(spotify.SpotifyRateLimited(time.time()+300)))
    with pytest.raises(spotify.SpotifyRateLimited):p.process(c,push=False)
    assert c.stage('recordings')['state']=='deferred'
    review=c.status['partial_reviews']['recordings']
    assert review['state']=='pending' and review['attempts']==0
    monkeypatch.setattr(pipeline.Pipeline,'_stage',lambda *a:'partial')
    p.process(c,stages=['recordings'],push=False)
    assert c.status['partial_reviews']['recordings']['state']=='awaiting_human'


def test_middle_work_rate_limit_preserves_prior_pass(env,monkeypatch):
    import time,json
    from concert_master.recordings import RecordingPipeline,CRITERIA_VERSION
    from concert_master.archive import write_json
    cfg,a,m=env;c=a.concerts()[0]
    works=[{'spec':{'composer':'A','work':'A'},'candidates':[{}]}, {'spec':{'composer':'B','work':'B'},'candidates':[{}]}]
    write_json(c.path('recordings.json'),{'criteria':CRITERIA_VERSION,'works':works})
    p=RecordingPipeline(cfg,a,None);p.retry_now=True
    selected={'status':'pass','selection':{'tracks':[{'uri':'spotify:track:kept'}]}}
    def match(spec,*args,**kw):
        if spec['work']=='B':raise spotify.SpotifyRateLimited(time.time()+300)
        return selected
    monkeypatch.setattr(p,'_try_candidate',match)
    with pytest.raises(spotify.SpotifyRateLimited):p.match(c)
    saved=json.loads(c.path('recordings.json').read_text())
    assert saved['works'][0]['chosen']['tracks'][0]['uri']=='spotify:track:kept'


def test_season_deferral_is_waiting_not_content_failure(env,monkeypatch):
    import time
    from concert_master import pipeline,season
    cfg,a,m=env;c=a.concerts()[0]
    monkeypatch.setattr(pipeline.Pipeline,'run',lambda *a,**kw: (_ for _ in ()).throw(spotify.SpotifyRateLimited(time.time()+300)))
    with pytest.raises(spotify.SpotifyRateLimited):season.run(cfg,lambda *a:None,deploy=False,concert_ids=[c.id])
    state=season.last(cfg)
    assert state['state']=='waiting' and 'retry_at' in state
    assert season.public(state)['retry_at']==state['retry_at']


def test_clients_share_one_request_lane_and_cooldown(tmp_path,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    calls=[];response=type('Response',(),{'status_code':429,'headers':{'Retry-After':'300'}})()
    monkeypatch.setattr(spotify.requests,'request',lambda *a,**kw:calls.append(1) or response)
    def request(i):
        obj=spotify.Spotify(cooldown_path=tmp_path/'shared.json');obj.token=lambda:'opaque-fixture'
        with pytest.raises(spotify.SpotifyRateLimited):obj.req('GET','/me')
    with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(request,range(4)))
    assert len(calls)==1


def test_cooling_season_does_not_start_generation(env,monkeypatch):
    import json,time
    from concert_master import season,pipeline
    cfg,a,m=env;c=a.concerts()[0]
    (cfg.local_dir/'spotify-cooldown.json').write_text(json.dumps({'retry_at':time.time()+300}))
    monkeypatch.setattr(pipeline.Pipeline,'__init__',lambda *a,**kw:pytest.fail('no generation during server cooldown'))
    with pytest.raises(spotify.SpotifyRateLimited):season.run(cfg,lambda *a:None,concert_ids=[c.id])
    assert season.last(cfg)['state']=='waiting'


def test_http_date_deadline_and_unknown_header_never_become_short_retry(tmp_path,monkeypatch):
    import json
    from email.utils import formatdate
    now=1000000
    monkeypatch.setattr(spotify.time,'time',lambda:now)
    response=type('Response',(),{'status_code':429,'headers':{'Retry-After':formatdate(now+3600,usegmt=True)}})()
    monkeypatch.setattr(spotify.requests,'request',lambda *a,**kw:response)
    p=tmp_path/'date.json';obj=spotify.Spotify(cooldown_path=p);obj.token=lambda:'opaque-fixture'
    with pytest.raises(spotify.SpotifyRateLimited):obj.req('GET','/me')
    assert json.loads(p.read_text())['retry_at']==now+3600
    response.headers={'Retry-After':'unreadable'}
    q=tmp_path/'unknown.json';obj=spotify.Spotify(cooldown_path=q);obj.token=lambda:'opaque-fixture'
    with pytest.raises(spotify.SpotifyRateLimited) as e:obj.req('GET','/me')
    assert e.value.retry_at is None and json.loads(q.read_text())['manual_review_required']


def test_waiting_resumes_only_previous_targets_without_full_monitor(env,monkeypatch):
    from concert_master import pipeline,season
    cfg,a,m=env;c=a.concerts()[0]
    season._save(cfg,{'state':'waiting','target_concerts':[c.id]})
    seen=[]
    monkeypatch.setattr(pipeline.Pipeline,'run',lambda self,**kw:seen.append(kw) or {})
    season.run(cfg,lambda *a:None,deploy=False)
    assert seen[0]['monitor'] is False and seen[0]['resume_ids']==[c.id]
