from concert_master.recordings import RecordingPipeline

SPEC={'composer':'Anna Clyne','work':'This Midnight Hour'}
CAND={'conductor':'Sakari Oramo','orchestra':'BBC Symphony Orchestra','soloists':[],
      'release_title':'Mythologies','spotify_queries':['Anna Clyne This Midnight Hour Oramo']}

class Catalog:
    def __init__(self):self.calls=[]
    def search(self,q,kind):
        self.calls.append((q,kind))
        if kind=='track':return {'tracks':{'items':[None,{'album':{'id':'found','name':'Mythologies'}},{'album':{'id':'found','name':'Mythologies'}}]}}
        return {}

def test_track_discovery_finds_work_inside_differently_named_album():
    obj=RecordingPipeline.__new__(RecordingPipeline);obj._sp=Catalog()
    assert obj._search_albums(SPEC,CAND)=={}
    found=obj._search_albums(SPEC,CAND,expand=True)
    assert list(found)==['found']
    assert any(kind=='track' and 'This Midnight Hour' in q for q,kind in obj.sp.calls)
    assert sum(kind=='track' for q,kind in obj.sp.calls)<=2

class NoMatch:
    def ask(self,*args,**kwargs):return {'match':None}

def test_failed_album_match_gets_one_bounded_expanded_search():
    obj=RecordingPipeline.__new__(RecordingPipeline);obj._sp=Catalog();obj.llm=NoMatch()
    obj.sp.album_tracks=lambda pid:[]
    result=obj._try_candidate(SPEC,CAND)
    assert result['status']=='reject'
    assert result['search_expanded'] is True
    assert sum(kind=='track' for q,kind in obj.sp.calls)==2
    assert 'not found among' in result['failures'][0]

def test_initial_match_success_does_not_expand_or_accept_unverified_fallback(monkeypatch):
    obj=RecordingPipeline.__new__(RecordingPipeline);obj._sp=Catalog()
    obj._search_albums=lambda *a,**kw: {'a':{'id':'a','name':'Mythologies','artists':[]}}
    obj.sp.album_tracks=lambda pid:[{'disc_number':1,'track_number':1,'uri':'spotify:track:t','duration_ms':760000,'name':'This Midnight Hour','artists':[]}]
    obj.llm=type('Model',(),{'ask':lambda self,*a,**kw:{'match':{'album_id':'a','tracks':[[1,1]],'coverage':[]}}})()
    monkeypatch.setattr('concert_master.recordings.check_selection',lambda *a: (['wrong performer'],[]))
    assert obj._try_candidate(SPEC,CAND)['status']=='reject'
    assert not obj.sp.calls

def test_expanded_result_still_passes_through_full_recording_validation(monkeypatch):
    obj=RecordingPipeline.__new__(RecordingPipeline);obj._sp=Catalog()
    obj.sp.album_tracks=lambda pid:[{'disc_number':1,'track_number':1,'uri':'spotify:track:t','duration_ms':760000,'name':'This Midnight Hour','artists':[]}]
    obj.llm=type('Model',(),{'ask':lambda self,*a,**kw:{'match':{'album_id':'found','tracks':[[1,1]],'coverage':[]}}})()
    checked=[]
    def validate(spec,cand,album,tracks,coverage):
        checked.append((spec,cand,album,tracks));return [],[]
    monkeypatch.setattr('concert_master.recordings.check_selection',validate)
    result=obj._try_candidate(SPEC,CAND)
    assert result['status']=='pass' and result['search_expanded'] is True
    assert checked[0][0] is SPEC and checked[0][1] is CAND
    assert result['selection']['tracks'][0]['name']=='This Midnight Hour'
