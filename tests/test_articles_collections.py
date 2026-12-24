import datetime as dt
import json
from pathlib import Path

from concert_master.archive import Archive
from concert_master.articles import for_concert, public_index, save
from concert_master.collections import build_bundle, select
from concert_master.config import Config


def _archive(tmp_path):
    cfg = Config(raw={}, root=tmp_path)
    archive = Archive(cfg)
    concerts = []
    for day, title in ((dt.date(2026, 2, 12), "Gavrylyuk & Rach 3"),
                       (dt.date(2026, 2, 19), "Best of Brahms"),
                       (dt.date(2026, 2, 26), "Mendelssohn & Dvorak")):
        concert = archive.create(day, title)
        concert.save_data({"title": title, "performances": [{"date": day.isoformat()}]})
        concert.path("research.md").write_text(f"# {title} research\n")
        concert.path("discussion").mkdir()
        concert.path("discussion", "2026-02-27-review.md").write_text(
            "# discussion\n\n## 消息 1 · 用户原文\n\n我的感受\n\n## 消息 2 · ChatGPT 原文\n\n回复\n"
        )
        concerts.append(concert)
    return cfg, archive, concerts


def test_published_article_can_link_three_concerts_and_project_to_each(tmp_path):
    _, archive, concerts = _archive(tmp_path)
    record = save(archive, {
        "id": "apo-2026-opening-three",
        "title": "APO 2026 年开年三场交响乐观后感",
        "url": "https://mp.weixin.qq.com/s/example",
        "excerpt": "从深海到大地。",
        "published_at": "2026-02-27",
        "concert_ids": [c.id for c in concerts],
        "kind": "season-roundup",
    })
    assert record["concert_ids"] == [c.id for c in concerts]
    cards = public_index(archive)
    assert all(cards[c.id] == [record] for c in concerts)
    assert json.loads((archive.root / "articles" / "apo-2026-opening-three.json").read_text())["url"] == record["url"]


def test_legacy_single_concert_link_remains_visible_without_duplicate(tmp_path):
    _, archive, concerts = _archive(tmp_path)
    concert = concerts[0]
    data = concert.data
    data["article_url"] = "https://mp.weixin.qq.com/s/same"
    concert.save_data(data)
    save(archive, {
        "id": "new-record", "title": "Published record", "url": "https://mp.weixin.qq.com/s/same",
        "concert_ids": [concert.id],
    })
    cards = for_concert(archive, concert)
    assert len(cards) == 1 and cards[0]["id"] == "new-record"


def test_collection_bundle_keeps_each_concert_discussion_separate(tmp_path):
    cfg, archive, concerts = _archive(tmp_path)
    bundle, manifest = build_bundle(cfg, archive, [concerts[2].id, concerts[0].id], name="opening-roundup")
    root = Path(bundle)
    assert [c["id"] for c in manifest["concerts"]] == [concerts[2].id, concerts[0].id]
    assert (root / "sources" / "concerts" / concerts[2].id / "discussion-full.md").exists()
    assert (root / "sources" / "concerts" / concerts[0].id / "discussion" / "2026-02-27-review.md").exists()
    compendium = (root / "sources" / "collection-discussion.md").read_text()
    assert "不代表三场之间发生过同一段对话" in compendium
    assert f"source: concerts/{concerts[2].id}/discussion-full.md" in compendium
    assert manifest["continuation"]["mode"] == "human_in_the_loop"


def test_rebuilding_collection_replaces_sources_but_preserves_continuation_and_drafts(tmp_path):
    cfg, archive, concerts = _archive(tmp_path)
    bundle, _ = build_bundle(cfg, archive, [concerts[0].id], name="opening-roundup")
    root = Path(bundle)
    continuation = root / "continuation" / "chat.md"
    receipt = root / "drafts" / "first-draft.json"
    continuation.write_text("继续聊这个版本\n")
    receipt.write_text('{"article_path": "/tmp/first.md"}\n')

    build_bundle(cfg, archive, [concerts[1].id], name="opening-roundup")

    assert continuation.read_text() == "继续聊这个版本\n"
    assert receipt.exists()
    assert (root / "sources" / "concerts" / concerts[1].id).exists()
    assert not (root / "sources" / "concerts" / concerts[0].id).exists()
    assert not (root / ".sources-new").exists()
    assert not (root / ".sources-old").exists()


def test_collection_selection_deduplicates_without_silently_reordering(tmp_path):
    _, archive, concerts = _archive(tmp_path)
    selected = select(archive, [concerts[1].id, concerts[1].id, concerts[0].id])
    assert [c.id for c in selected] == [concerts[1].id, concerts[0].id]


def test_writing_view_excludes_declared_navigation_and_acceptance_sources(tmp_path):
    cfg, archive, concerts = _archive(tmp_path)
    c = concerts[0]
    (c.path('discussion') / 'test-acceptance.md').write_text(
        '# 验收\n\n归档说明：本文件所有消息均为系统验收材料。\n\n## 消息 1 · 用户原文\n\n不能当听感\n')
    (c.path('discussion') / 'test-navigation.md').write_text(
        '# 导航\n\n归档说明：入口之后未附用户亲手输入的自然聊天。\n\n## 消息 1 · 用户原文\n\n导航指令\n')
    bundle, manifest = build_bundle(cfg, archive, [c.id])
    root = Path(bundle) / 'sources' / 'concerts' / c.id
    full = (root / 'discussion-full.md').read_text()
    writing = (root / 'discussion-writing.md').read_text()
    assert '不能当听感' in full and '导航指令' in full
    assert '不能当听感' not in writing and '导航指令' not in writing
    assert '我的感受' in writing
    assert {x['reason'] for x in manifest['concerts'][0]['writing_exclusions']} == {'system_acceptance', 'navigation_only'}
