from concert_master import partial_review
from test_core import env


def waiting(c, stage):
    c.set_stage(stage, 'partial')
    assert partial_review.begin(c, stage)
    c.set_stage(stage, 'partial')


def test_policy_correction_reopens_only_once_and_preserves_review_history(env):
    c = env[1].concerts()[0]
    waiting(c, 'recordings'); waiting(c, 'spotify')
    c.set_stage('research', 'done')
    before = c.status['partial_reviews']['recordings'].copy()
    assert partial_review.reassess_for_policy(c, ['recordings','spotify'], 'identity-v1')
    assert c.status['partial_reviews']['recordings']['state'] == 'pending'
    assert c.status['partial_reviews']['recordings']['history'][0] == before
    assert c.stage('research')['state'] == 'done'
    for name in ['recordings','spotify']:
        assert partial_review.begin(c,name); c.set_stage(name,'partial')
    assert not partial_review.reassess_for_policy(c, ['recordings','spotify'], 'identity-v1')
    assert c.status['partial_reviews']['recordings']['state'] == 'awaiting_human'


def test_policy_reassessment_preserves_completed_and_human_closed_stages(env):
    c = env[1].concerts()[0]
    c.set_stage('recordings', 'done')
    waiting(c,'spotify'); partial_review.close(c,'spotify','你确认当前目录无资源')
    before = c.status
    assert not partial_review.reassess_for_policy(c,['recordings','spotify'],'identity-v1')
    assert c.status == before


def test_pipeline_reassesses_old_matcher_gap_without_repeating_successful_stages(env, monkeypatch):
    from concert_master import pipeline
    from concert_master.archive import write_json
    cfg, archive, _ = env; c=archive.concerts()[0]
    waiting(c,'recordings'); waiting(c,'spotify')
    for stage in ['research','guide','issue']: c.set_stage(stage,'done')
    write_json(c.path('recordings.json'), {'criteria':pipeline.CRITERIA_VERSION,'works':[{'spec':{'work':'unresolved'},'chosen':None}]})
    calls=[]
    monkeypatch.setattr(pipeline.Pipeline,'_stage',lambda self,c,name:calls.append(name) or 'done')
    monkeypatch.setattr(pipeline.gitsync,'sync',lambda *a,**k:'synced')
    p=pipeline.Pipeline(cfg,log=lambda *a:None)
    p.process(c,push=False)
    assert calls==['recordings','spotify']
    assert c.status['partial_reviews']['recordings']['state']=='resolved'
    assert len(c.status['partial_reviews']['recordings']['history'])==1
    p.process(c,push=False)
    assert calls==['recordings','spotify']
