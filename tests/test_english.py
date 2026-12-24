import copy
import json
from pathlib import Path

import pytest

from concert_master import english, site


def record(source, texts):
    raw = english.packet('concert', {'research.md': source})['files']['research.md']
    for block, text in zip(raw['blocks'], texts):
        block['text'] = text
    return raw


def test_translation_rejects_dropped_blocks_stale_source_and_altered_evidence():
    source = '## 作品\n\n- **曲目 1 · 约 3:45** 旋律。[1]\n\n[1] [来源](https://example.com/score)'
    raw = record(source, ['## The work', '- **Track 1 · approx. 3:45** A melody.[1]', '[1] [Source](https://example.com/score)'])
    assert english.validate(source, raw) == []
    assert english.validate(source + ' New material', raw)
    dropped = copy.deepcopy(raw)
    dropped['blocks'].pop()
    assert english.validate(source, dropped)
    for before, after in [('3:45', '3:46'), ('[1]', '[2]')]:
        changed = copy.deepcopy(raw)
        changed['blocks'][1]['text'] = changed['blocks'][1]['text'].replace(before, after)
        assert english.validate(source, changed)
    changed = copy.deepcopy(raw)
    changed['blocks'][2]['text'] = '[1] [Source](https://example.com/other)'
    assert english.validate(source, changed)


def test_only_public_documents_are_returned_and_stale_editions_fall_back(tmp_path):
    source = '## 原文\n\n一段正文。'
    path = tmp_path / 'content/en/a.json'
    path.parent.mkdir(parents=True)
    raw = record(source, ['## Original', 'A complete paragraph.'])
    path.write_text(json.dumps({'files': {'research.md': raw, 'discussion/private.md': raw}}))
    payload = english.edition(tmp_path, 'a', {'research.md': source, 'discussion/private.md': 'PRIVATE'})
    assert payload['complete'] is True
    assert set(payload['files']) == {'research.md'}
    assert 'PRIVATE' not in json.dumps(payload)
    stale = english.edition(tmp_path, 'a', {'research.md': source + '\n\nMore'})
    assert stale['files'] == {} and not stale['complete']


def test_november_fifth_has_all_original_blocks_citations_links_and_timestamps():
    root = Path(__file__).parents[1]
    ident = '2026-11-05-pictures-at-an-exhibition-2'
    folder = root / 'concerts/2026' / ident
    files = {name: (folder / name).read_text() for name in english.PUBLIC_FILES}
    payload = english.edition(root, ident, files)
    assert payload['complete'] is True
    assert set(payload['files']) == set(files)
    for name, source in files.items():
        assert len(english.blocks(source)) == len(english.blocks(payload['files'][name]))
        assert english._tokens(source) == english._tokens(payload['files'][name])
    assert 'approx. 3:45' in payload['files']['listening-guide.md']
    assert 'Selina Ott' in payload['files']['research.md']


def test_public_article_translations_invalidate_when_source_changes(tmp_path):
    source = '已发表文章'
    p = tmp_path / 'content/en/fields.json'
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({english.digest(source): {'text': 'Published writing'}}))
    idx = {'articles': [{'id': 'a', 'title': source}], 'concerts': []}
    translated, gaps = english.localized_index(tmp_path, idx)
    assert not gaps and translated['articles'][0]['title_en'] == 'Published writing'
    assert 'title_en' not in idx['articles'][0]
    idx['articles'][0]['title'] += '已变更'
    assert english.localized_index(tmp_path, idx)[1] == ['a:title']


def test_playlist_gap_labels_translate_without_changing_missing_work_state(tmp_path):
    source = 'Forest（森林），交响诗'
    path = tmp_path / 'content/en/fields.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({english.digest(source): {'text': 'Forest, symphonic poem'}}))
    original = {'concerts': [{'id': 'a', 'playlist': {'verified': True, 'missing_works': [source]}}]}
    localized, gaps = english.localized_index(tmp_path, original)
    playlist = localized['concerts'][0]['playlist']
    assert not gaps
    assert playlist['missing_works'] == [source] and playlist['verified'] is True
    assert playlist['missing_works_en'] == ['Forest, symphonic poem']
    assert 'missing_works_en' not in original['concerts'][0]['playlist']
    original['concerts'][0]['playlist']['missing_works'] = ['新增缺曲']
    assert english.localized_index(tmp_path, original)[1] == ['a:playlist:0:work']


def test_release_gate_blocks_incomplete_english_without_running_deployment(tmp_path):
    (tmp_path / 'api').mkdir()
    (tmp_path / 'api/action.mjs').write_text('// existing protected handler')
    (tmp_path / 'index.html').write_text('<button data-language="en">English</button>')
    with pytest.raises(RuntimeError, match='coverage is missing'):
        site.validate_public_snapshot(tmp_path)
    (tmp_path / 'english-coverage.json').write_text('{"complete":false}')
    with pytest.raises(RuntimeError, match='incomplete'):
        site.validate_public_snapshot(tmp_path)
    (tmp_path / 'english-coverage.json').write_text('{"complete":true}')
    site.validate_public_snapshot(tmp_path)


def test_native_bilingual_metadata_missing_english_is_reported():
    assert english.metadata_gaps({'title':'English title', 'program_items':[{'composer':'A','work':'B'}]}, {'tagline_zh':'简介'}) == ['tagline']
    assert english.metadata_gaps({}, {'people':[{'bio_zh':'生平','bio_en':'Biography'}]}) == []


def test_edit_queue_preserves_work_when_regenerated(tmp_path):
    import subprocess
    import sys
    root = tmp_path / 'project'
    ident = '2026-11-05-example'
    path = root / 'concerts/2026' / ident
    path.mkdir(parents=True)
    (path / 'concert.json').write_text('{}')
    (path / 'research.md').write_text('## 作品\n\n原文。')
    out = tmp_path / 'queue'
    script = Path(__file__).parents[1] / 'ops/english-content.py'
    command = [sys.executable, str(script), 'queue', '--root', str(root), '--out', str(out)]
    subprocess.run(command, check=True, capture_output=True)
    packet_path = out / f'{ident}.json'
    raw = json.loads(packet_path.read_text())
    raw['files']['research.md']['blocks'][0]['text'] = '## The work'
    packet_path.write_text(json.dumps(raw))
    (path / 'research.md').write_text('## 作品\n\n原文有更新。')
    subprocess.run(command, check=True, capture_output=True)
    refreshed = json.loads(packet_path.read_text())
    assert refreshed['files']['research.md']['blocks'][0]['text'] == '## The work'
    assert refreshed['files']['research.md']['blocks'][1]['text'] == ''


def test_english_biography_refinements_do_not_change_original_bilingual_metadata(tmp_path):
    source = '在维也纳与苏黎世学习，参加大师班。'
    path = tmp_path / 'content/en/fields.json'
    path.parent.mkdir(parents=True)
    text = 'Studied in Vienna and Zurich and attended masterclasses.'
    path.write_text(json.dumps({english.digest(source): {'text': text}}))
    meta = {'people': [{'name': 'Musician', 'bio_zh': source, 'bio_en': 'Studied in Europe.'}]}
    payload = english.edition(tmp_path, 'a', {}, meta)
    assert payload['meta']['people'][0]['bio_en'] == text
    assert meta['people'][0]['bio_en'] == 'Studied in Europe.'
    meta['people'][0]['bio_zh'] += '新资料。'
    assert english.edition(tmp_path, 'a', {}, meta)['meta']['people'][0]['bio_en'] == 'Studied in Europe.'


def test_new_edit_queue_recovers_unchanged_blocks_from_published_edition(tmp_path):
    import subprocess
    import sys
    ident = '2026-11-05-example'
    folder = tmp_path / 'concerts/2026' / ident
    folder.mkdir(parents=True)
    (folder / 'concert.json').write_text('{}')
    source = '## 作品\n\n原文。'
    translated = record(source, ['## The work', 'Original paragraph.'])
    editions = tmp_path / 'content/en'
    editions.mkdir(parents=True)
    (editions / f'{ident}.json').write_text(json.dumps({'files': {'research.md': translated}}))
    (folder / 'research.md').write_text(source + '\n\n新增段落。')
    queue = tmp_path / 'queue'
    subprocess.run([sys.executable, str(Path(__file__).parents[1] / 'ops/english-content.py'),
                    'queue', '--root', str(tmp_path), '--out', str(queue)], check=True, capture_output=True)
    pending = json.loads((queue / f'{ident}.json').read_text())['files']['research.md']['blocks']
    assert [b['text'] for b in pending] == ['## The work', 'Original paragraph.', '']


def test_field_queue_is_public_scoped_and_import_rejects_stale_or_private_sources(tmp_path):
    import subprocess
    import sys
    ident = '2026-11-05-example'
    folder = tmp_path / 'concerts/2026' / ident
    folder.mkdir(parents=True)
    (folder / 'meta.json').write_text(json.dumps({'people': [{'bio_zh': '公开生平', 'bio_en': 'Public biography'}],
                                                 'private_notes': '私人材料'}))
    index = {'concerts': [{'id': ident}], 'articles': [{'title': '公开文章', 'excerpt': '公开摘要'}]}
    (tmp_path / 'concerts/index.json').write_text(json.dumps(index))
    packet = english.field_packet(tmp_path)
    assert {row['source'] for row in packet.values()} == {'公开生平', '公开文章', '公开摘要'}
    target = tmp_path / 'packet.json'
    target.write_text(json.dumps({english.digest('公开文章'): {'source': '公开文章', 'text': 'Published article'}}))
    command = [sys.executable, str(Path(__file__).parents[1] / 'ops/english-content.py'),
               'import-fields', '--root', str(tmp_path), '--packet', str(target)]
    subprocess.run(command, check=True, capture_output=True)
    assert english.localized_index(tmp_path, index)[0]['articles'][0]['title_en'] == 'Published article'
    index['articles'][0]['title'] = '改写后的标题'
    (tmp_path / 'concerts/index.json').write_text(json.dumps(index))
    assert subprocess.run(command, capture_output=True).returncode != 0
    target.write_text(json.dumps({english.digest('私人材料'): {'source': '私人材料', 'text': 'Private'}}))
    assert subprocess.run(command, capture_output=True).returncode != 0
