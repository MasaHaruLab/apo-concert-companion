import copy
import pytest
from concert_master import pipeline, partial_review
from concert_master.archive import write_json, read_json, now_iso
from concert_master.recordings import CRITERIA_VERSION, SELECTION_POLICY
from concert_master.spotify import SpotifyRateLimited
from test_core import env
REQUEST={'request_id':'request-native-spy','confirmation_source_hash':'a'*64}

def setup(env, monkeypatch):
    cfg,a,_=env;c=a.concerts()[0]
    cfg.raw['spotify']['create_playlists_from']='2020-01-01';cfg.raw['spotify']['demo_concerts']=[]
    tracks=[{'uri':'spotify:track:'+str(i)*22,'name':'Track '+str(i),'duration_ms':60000,'artists':['Artist']} for i in (1,2)]
    works=[]
    for i,row in enumerate(c.data['program']):
        works.append({'order':row['order'],'spec':{'composer':row['composer'],'work':row['work'],'selection_policy':SELECTION_POLICY},'policy_research':{'policy':SELECTION_POLICY},'chosen':{'status':'pass','tracks':[tracks[0]]} if i==0 else None,'candidates':[{'conductor':'Conductor','orchestra':'Orchestra','label':'Label'}],'attempts':[]})
    write_json(c.path('recordings.json'),{'criteria':CRITERIA_VERSION,'researched_at':now_iso(),'works':works})
    write_json(c.path('playlist.json'),{'id':'p'*22,'seq':1,'criteria':CRITERIA_VERSION,'track_count':1,'verified':True,'missing_works':[works[1]['spec']['work']]})
    for stage in ['research','guide','issue']:c.set_stage(stage,'done')
    for stage in ['recordings','spotify']:
        c.set_stage(stage,'partial');partial_review.begin(c,stage);c.set_stage(stage,'partial')
    calls={'search':0,'refresh':0,'match':0,'replace':0,'readback':0,'sync':0,'guide':0}
    class SP:
        uris=[];limited=False
        def search(self,q,kind):
            calls['search']+=1
            if self.limited:
                self.limited=False
                raise SpotifyRateLimited(1)
            return {kind+'s':{'items':[{'id':'catalogue'}]}}
        def update_details(self,pid,*args):assert pid=='p'*22
        def replace_items(self,pid,uris):
            assert pid=='p'*22
            calls['replace']+=1;self.uris=uris
        def playlist_items(self,pid):
            assert pid=='p'*22
            calls['readback']+=1
            return [dict(t,artists=[{'name':'Artist'}]) for t in tracks if t['uri'] in self.uris]
    sp=SP();p=pipeline.Pipeline(cfg,log=lambda *x:None);p.rec._sp=sp
    def refresh(c,w):calls['refresh']+=1;return copy.deepcopy(w)
    def match(*args,**kwargs):
        calls['match']+=1
        return {'status':'pass','selection':{'tracks':[tracks[1]],'album':{'id':'album'}}}
    monkeypatch.setattr(p.rec,'_refresh_unresolved_work_for_policy',refresh)
    monkeypatch.setattr(p.rec,'_try_candidate',match)
    monkeypatch.setattr(pipeline,'write_guide',lambda *x:calls.__setitem__('guide',calls['guide']+1))
    monkeypatch.setattr(pipeline.gitsync,'sync',lambda *x,**kw:calls.__setitem__('sync',calls['sync']+1) or 'synced')
    return p,c,calls,sp,works

def test_actual_pipeline_match_build_readback_and_replay(env,monkeypatch):
    p,c,calls,sp,old=setup(env,monkeypatch)
    p.process(c,push=False,missing_recheck=REQUEST)
    assert calls['search']==2 and calls['refresh']==1 and calls['match']==1
    assert calls['replace']==1 and calls['readback']==1 and calls['guide']==1
    pl=read_json(c.path('playlist.json'))
    assert pl['missing_works']==[] and pl['id']=='p'*22 and pl['verified'] and pl['track_count']==2
    assert sp.uris==[old[0]['chosen']['tracks'][0]['uri'],'spotify:track:'+'2'*22]
    assert read_json(c.path('recordings.json'))['works'][0]['chosen']==old[0]['chosen']
    assert c.status['missing_recheck']['state']=='completed'
    before=copy.deepcopy(calls);p.process(c,push=False,missing_recheck=REQUEST)
    assert all(calls[k]==v for k,v in before.items() if k!='sync')
    assert calls['sync']==before['sync']+1

def test_prepare_429_then_same_request_resumes(env,monkeypatch):
    p,c,calls,sp,_=setup(env,monkeypatch);sp.limited=True
    with pytest.raises(SpotifyRateLimited):p.process(c,push=False,missing_recheck=REQUEST)
    assert c.status['missing_recheck']['state']=='deferred'
    assert calls['replace']==0 and calls['match']==0
    p.process(c,push=False,missing_recheck=REQUEST)
    assert calls['match']==1 and calls['replace']==1 and c.status['missing_recheck']['state']=='completed'

def test_three_target_season_continues_after_first_guide_failure(env,monkeypatch):
    from test_core import FACTS
    from concert_master import season, site
    from concert_master.recordings import RecordingPipeline
    cfg,archive,monitor=env;ids=[]
    for date in ['2027-07-01','2027-09-09','2027-11-11']:
        facts=copy.deepcopy(FACTS);facts['url']='https://aucklandphil.nz/concert/'+date+'/';facts['title']=date;facts['performances'][0]['date']=date
        monitor.upsert(facts['url'],facts,date,None)
        c=next(c for c in archive.concerts() if c.date.isoformat()==date);ids.append(c.id)
        for name in pipeline.ORDER:c.set_stage(name,'done')
        for name in ['recordings','spotify']:
            c.set_stage(name,'partial');partial_review.begin(c,name);c.set_stage(name,'partial')
        write_json(c.path('recordings.json'),{'criteria':CRITERIA_VERSION,'researched_at':now_iso(),'works':[{'order':1,'spec':{'composer':'Beethoven','work':'Piano Concerto No.4','selection_policy':SELECTION_POLICY},'policy_research':{'policy':SELECTION_POLICY},'chosen':None,'attempts':[]}]})
    seen=[]
    def prepare(self,c,request):
        partial_review.record_missing_recheck_work(c,'Piano Concerto No.4',state='discovered',discovery=[])
    def stage(self,c,name):
        seen.append((c.id,name))
        if name=='recordings':c.set_stage('guide','stale');return 'partial'
        if name=='guide' and c.id==ids[0]:raise ValueError('simulated guide failure')
        return 'partial' if name=='spotify' else 'done'
    monkeypatch.setattr(RecordingPipeline,'prepare_missing_recheck',prepare)
    monkeypatch.setattr(pipeline.Pipeline,'_stage',stage)
    monkeypatch.setattr(pipeline.gitsync,'sync',lambda *a,**kw:'synced')
    monkeypatch.setattr(site,'deploy',lambda *a,**kw:'deployed')
    result=season.run(cfg,lambda *x:None,deploy=True,concert_ids=ids,missing_recheck_request_id=REQUEST['request_id'],missing_recheck_confirmation_source_hash=REQUEST['confirmation_source_hash'])
    assert [cid for cid,name in seen if name=='recordings']==ids
    assert result['target_concerts']==ids and set(result['results'])==set(ids)
    assert result['results'][ids[0]]['guide']=='failed'
    assert all(result['results'][cid]['guide']=='done' for cid in ids[1:])
