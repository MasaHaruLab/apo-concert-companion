import datetime as dt
import json
from types import SimpleNamespace

from concert_master import cli
from concert_master.archive import Archive
from concert_master.config import Config
from concert_master.writing_lifecycle import inventory


def test_inventory_does_not_infer_discussion_depth_or_timing():
    data = inventory(files={'research.md': 'research.md'},
        discussion={'sources': [{'path': 'discussion/2026-02-20-post.md'}]}, exclusions=[])
    assert data['research']['state'] == 'available'
    assert data['pre_concert_discussion']['state'] == 'timing_unknown'
    assert data['post_concert_discussion']['state'] == 'timing_unknown'
    assert data['discussion_depth'] == 'not_assessed'


def test_guide_alone_does_not_count_as_research():
    state = inventory(files={'listening-guide.md': 'listening-guide.md'}, discussion={'sources': []}, exclusions=[])
    assert state['research']['state'] == 'missing'
    assert state['research']['programme_coverage'] == 'not_assessed'
    assert state['guide']['state'] == 'available'


def test_research_supplement_preserves_existing_and_only_runs_once(tmp_path, monkeypatch):
    from concert_master import research
    cfg = Config(raw={}, root=tmp_path)
    concert = Archive(cfg).create(dt.date(2026, 2, 12), 'sample')
    concert.save_data({'title': 'sample', 'performances': [{'date': '2026-02-12'}], 'program': [], 'artists': []})
    concert.path('research.en.md').write_text('ORIGINAL RESEARCH')
    concert.path('meta.json').write_text('{"original": true}')
    calls = []
    class FakeLLM:
        def ask(self, *args, **kwargs):
            calls.append(kwargs['kind'])
            return 'Supplement [1].\n\n## Sources\n1. Evidence — https://example.org\n'
    def pair(c, name, body, llm):
        c.path(name.replace('.md', '.en.md')).write_text(body)
        c.path(name).write_text('TRANSLATED')
        return {'state':'done'}
    monkeypatch.setattr(research, 'write_pair', pair)
    assert research.supplement_for_article(concert, FakeLLM(), ['work context'])
    assert not research.supplement_for_article(concert, FakeLLM(), ['worded differently'])
    assert calls == ['article_research_supplement']
    disc = concert.path('discussion')
    disc.mkdir()
    (disc / 'new.md').write_text('A new, real discussion.')
    assert research.supplement_for_article(concert, FakeLLM(), ['newly exposed gap'])
    assert calls == ['article_research_supplement', 'article_research_supplement']
    assert concert.path('research.en.md').read_text() == 'ORIGINAL RESEARCH'
    assert json.loads(concert.path('meta.json').read_text()) == {'original': True}
    assert json.loads(concert.path('article-research-receipt.json').read_text())['sources']


def test_collection_refuses_to_write_while_daily_lock_is_held(tmp_path, monkeypatch):
    import fcntl
    import pytest
    cfg = Config(raw={'writing': {'command': 'writer', 'cover_command': 'cover'}}, root=tmp_path)
    cfg.local_dir.mkdir(parents=True, exist_ok=True)
    called = []
    monkeypatch.setattr(cli, '_cmd_collection_locked', lambda *a: called.append(True))
    with (cfg.local_dir / 'daily.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match='another concert preparation'):
            cli.cmd_collection(cfg, SimpleNamespace(concerts=['unused'], name=None, draft=True), None)
    assert called == []


def test_explicit_shared_discussion_is_included_and_changes_fingerprint(tmp_path):
    from concert_master import discussions
    from concert_master.writing_lifecycle import fingerprint
    from concert_master.collections import build_bundle
    cfg = Config(raw={}, root=tmp_path)
    archive = Archive(cfg)
    a = archive.create(dt.date(2026, 2, 12), 'first')
    b = archive.create(dt.date(2026, 2, 19), 'second')
    for c in (a, b):
        c.save_data({'title':c.id, 'performances':[{'date': c.id[:10]}], 'program':[], 'artists':[]})
    a.path('discussion').mkdir()
    shared = a.path('discussion', 'shared.md')
    shared.write_text(f'# 对话\n关联场次：{a.id}；{b.id}\n\n## 消息 1 · 用户原文\n\n真实共同讨论\n')
    assert [s.path for s in discussions.sources(b, include_linked=True)] == [shared]
    before = fingerprint(b)
    bundle, _ = build_bundle(cfg, archive, [a.id, b.id])
    from pathlib import Path
    text = '\n'.join(p.read_text() for p in Path(bundle).glob('sources/concerts/*/discussion-writing.md'))
    assert text.count('真实共同讨论') == 1
    shared.write_text(shared.read_text() + '\n后续材料\n')
    assert fingerprint(b) != before
    shared.write_text(f'# 对话\n\n## 消息 1 · 用户原文\n\n提到 {b.id} 但没有关联声明\n')
    assert discussions.sources(b, include_linked=True) == []


