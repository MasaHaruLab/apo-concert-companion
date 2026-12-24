import copy
import json
import shutil
from types import SimpleNamespace

import pytest

from concert_master import english, indexer, site
from test_core import FACTS, env


def _public_docs(concert, suffix=""):
    values = {
        "research.md": "## 作品\n\n公开研究" + suffix,
        "listening-guide.md": "## 聆听\n\n公开聆听建议" + suffix,
        "selection.md": "## 选版\n\n公开选版依据" + suffix,
    }
    for name, value in values.items():
        concert.path(name).write_text(value)
    return values


def _english_packet(root, concert, docs):
    records = english.packet(concert.id, docs)
    for name, record in records["files"].items():
        for block in record["blocks"]:
            block["text"] = {
                "## 作品": "## The work",
                "公开研究": "Public research",
                "## 聆听": "## Listening",
                "公开聆听建议": "Public listening notes",
                "## 选版": "## Recording choice",
                "公开选版依据": "Public recording rationale",
            }.get(block["source"], "Public updated material")
    path = root / "content" / "en" / f"{concert.id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, ensure_ascii=False))


def _second_concert(cfg, monitor):
    facts = copy.deepcopy(FACTS)
    facts["url"] = "https://aucklandphil.nz/concert/second-public-pair/"
    facts["title"] = "Second public pair"
    facts["performances"][0]["date"] = "2026-10-16"
    monitor.upsert(facts["url"], facts, "h2", None)
    return next(c for c in monitor.archive.concerts() if c.data["url"] == facts["url"])


def _baseline(cfg, archive, concert, docs, tmp_path):
    _english_packet(cfg.root, concert, docs)
    indexer.build(archive)
    prepared = tmp_path / "prepared-baseline"
    site.export(cfg, prepared)
    cache = cfg.local_dir / "published-site"
    shutil.copytree(prepared, cache)
    return cache


def test_export_retains_verified_previous_pair_and_allows_current_pair(env, tmp_path):
    cfg, archive, monitor = env
    old = archive.concerts()[0]
    old_docs = _public_docs(old)
    _baseline(cfg, archive, old, old_docs, tmp_path)

    fresh = _second_concert(cfg, monitor)
    fresh_docs = _public_docs(fresh, "更新")
    _english_packet(cfg.root, fresh, fresh_docs)
    old.path("listening-guide.md").write_text("## 聆听\n\n已更新，英文失效")
    indexer.build(archive)

    out = tmp_path / "candidate"
    result = site.export(cfg, out)
    publication = result["publication"]
    assert publication["retained_ids"] == [old.id]
    assert publication["published_ids"] == [fresh.id]
    assert publication["blockers"][old.id]["retained_previous"] is True
    assert publication["blockers"][old.id]["files"] == ["listening-guide.md"]
    rows = {row["id"]: row for row in json.loads((out / "english-coverage.json").read_text())["concerts"]}
    assert rows[old.id]["status"] == "retained_previous"
    assert rows[fresh.id]["status"] == "ready_current"
    old_detail = json.loads((out / "concerts" / f"{old.id}.json").read_text())
    old_baseline = json.loads((cfg.local_dir / "published-site" / "concerts" / f"{old.id}.json").read_text())
    assert old_detail == old_baseline
    index_rows = {row["id"]: row for row in json.loads((out / "concerts" / "index.json").read_text())["concerts"]}
    assert index_rows[old.id] == old_detail["concert"]
    assert index_rows[fresh.id] == json.loads((out / "concerts" / f"{fresh.id}.json").read_text())["concert"]
    site.validate_public_snapshot(out)


def test_missing_baseline_keeps_english_gate_closed(env, tmp_path):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    docs = _public_docs(concert)
    _english_packet(cfg.root, concert, docs)
    concert.path("research.md").write_text("## 作品\n\n更新使英文失效")
    indexer.build(archive)
    out = tmp_path / "candidate"
    result = site.export(cfg, out)
    assert result["publication"]["published_ids"] == []
    assert result["publication"]["retained_ids"] == []
    assert result["publication"]["blockers"][concert.id]["reason"] == "english_pending"
    with pytest.raises(site.PublicationBlocked, match="incomplete"):
        site.validate_public_snapshot(out)


def test_damaged_baseline_pair_is_rejected(env, tmp_path):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    docs = _public_docs(concert)
    cache = _baseline(cfg, archive, concert, docs, tmp_path)
    detail = cache / "concerts" / f"{concert.id}.json"
    damaged = json.loads(detail.read_text())
    damaged["english"]["files"]["research.md"] = "## 中文标题\n\nBad retained prose"
    detail.write_text(json.dumps(damaged, ensure_ascii=False))
    concert.path("research.md").write_text("## 作品\n\n更新使英文失效")
    indexer.build(archive)
    out = tmp_path / "candidate"
    result = site.export(cfg, out)
    assert concert.path("research.md").read_text().endswith("英文失效")
    assert result["publication"]["blockers"][concert.id]["reason"] == "english_pending"
    with pytest.raises(site.PublicationBlocked):
        site.validate_public_snapshot(out)


def test_baseline_without_matching_index_row_is_rejected(env, tmp_path):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    docs = _public_docs(concert)
    cache = _baseline(cfg, archive, concert, docs, tmp_path)
    (cache / "concerts" / "index.json").write_text('{"concerts": []}')
    concert.path("research.md").write_text("## 作品\n\n更新使英文失效")
    indexer.build(archive)
    out = tmp_path / "candidate"
    result = site.export(cfg, out)
    assert result["publication"]["retained_ids"] == []
    assert result["publication"]["blockers"][concert.id]["reason"] == "english_pending"


def test_cache_changes_only_after_successful_upload(env, tmp_path, monkeypatch):
    cfg, archive, _ = env
    cfg.raw["site"] = {"deploy_command": "approved-uploader"}
    cache = cfg.local_dir / "published-site"
    cache.mkdir(parents=True)
    (cache / "sentinel").write_text("adopted")
    concert = archive.concerts()[0]
    docs = _public_docs(concert)
    _english_packet(cfg.root, concert, docs)
    concert.path("research.md").write_text("## 作品\n\n更新使英文失效")
    indexer.build(archive)
    monkeypatch.setattr(site.subprocess, "run", lambda *a, **k: pytest.fail("blocked candidate cannot upload"))
    with pytest.raises(site.PublicationBlocked):
        site.deploy(cfg)
    assert (cache / "sentinel").read_text() == "adopted"


def test_successful_upload_then_updates_cache_with_publication_receipt(env, monkeypatch):
    cfg, archive, _ = env
    cfg.raw["site"] = {"deploy_command": "approved-uploader"}
    concert = archive.concerts()[0]
    docs = _public_docs(concert)
    _english_packet(cfg.root, concert, docs)
    indexer.build(archive)
    seen = []
    monkeypatch.setattr(site.subprocess, "run", lambda *a, **k: seen.append(k["cwd"]) or SimpleNamespace(returncode=0))
    receipt = site.deploy(cfg)
    assert isinstance(receipt, str)
    assert receipt.publication["published_ids"] == [concert.id]
    assert seen
    assert (cfg.local_dir / "published-site" / "concerts" / f"{concert.id}.json").exists()
