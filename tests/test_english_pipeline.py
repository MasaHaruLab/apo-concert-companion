from concert_master import pipeline, english_update
from test_core import env
REAL_REFRESH = pipeline.Pipeline.refresh_english


def ready(env):
    cfg, archive, _ = env
    (cfg.root / 'content/en').mkdir(parents=True)
    c = archive.concerts()[0]
    for stage in pipeline.ORDER: c.set_stage(stage, 'done')
    return cfg, c


def test_english_refresh_is_automatic_without_repeating_successful_stages(env, monkeypatch):
    monkeypatch.setattr(pipeline.Pipeline, 'refresh_english', REAL_REFRESH)
    cfg, c = ready(env); seen = []
    monkeypatch.setattr(english_update, 'refresh_concert', lambda c, llm: seen.append(c.id) or {'updated':['listening-guide.md'], 'blocked':[]})
    monkeypatch.setattr(english_update, 'refresh_fields', lambda cfg, llm: {'updated':[], 'blocked':[]})
    monkeypatch.setattr(pipeline.Pipeline, '_stage', lambda *a: __import__('pytest').fail('completed music stages must stay untouched'))
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: 'synced')
    result = pipeline.Pipeline(cfg, log=lambda *a: None).process(c)
    assert seen == [c.id]
    assert c.stage('english')['state'] == 'done'
    assert result['english'] == 'done'


def test_english_validation_blocker_keeps_music_results_and_syncs(env, monkeypatch):
    monkeypatch.setattr(pipeline.Pipeline, 'refresh_english', REAL_REFRESH)
    cfg, c = ready(env); sync = []
    monkeypatch.setattr(english_update, 'refresh_concert', lambda c, llm: {'blocked':[{'scope':'guide', 'reason':'invalid_translation'}]})
    monkeypatch.setattr(english_update, 'refresh_fields', lambda cfg, llm: {'blocked':[]})
    monkeypatch.setattr(pipeline.gitsync, 'sync', lambda *a, **k: sync.append(True) or 'synced')
    result = pipeline.Pipeline(cfg, log=lambda *a: None).process(c)
    assert c.stage('english')['state'] == 'failed'
    assert all(c.stage(n)['state'] == 'done' for n in pipeline.ORDER)
    assert sync and result['english'] == 'blocked'
    assert 'english' not in c.status.get('partial_reviews', {})


def test_missing_english_directory_bootstraps_automatic_refresh(env, monkeypatch):
    cfg, archive, _ = env; c=archive.concerts()[0]
    monkeypatch.setattr(pipeline.Pipeline, 'refresh_english', REAL_REFRESH)
    assert not (cfg.root / 'content/en').exists()
    seen=[]
    monkeypatch.setattr(english_update,'refresh_concert',lambda c,llm:seen.append(c.id) or {'blocked':[]})
    monkeypatch.setattr(english_update,'refresh_fields',lambda cfg,llm:{'blocked':[]})
    result=pipeline.Pipeline(cfg,log=lambda *a:None).refresh_english(c)
    assert seen==[c.id] and result=={'english':'done'}
