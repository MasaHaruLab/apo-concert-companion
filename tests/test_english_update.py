import json
import threading

from concert_master.archive import Concert
from concert_master import english_update


class FakeLLM:
    def __init__(self, responses): self.responses, self.calls = list(responses), []
    def ask(self, prompt, **kwargs): self.calls.append((prompt, kwargs)); return self.responses.pop(0)


def concert(tmp_path, source="## 标题\n\n段落 https://example.com 3:45 [1]"):
    folder = tmp_path / "concerts/2027/2027-02-12-example"; folder.mkdir(parents=True)
    (folder / "concert.json").write_text("{}"); (folder / "research.md").write_text(source)
    return Concert(folder)


def good(): return {"blocks": [{"id": "research.md:0", "text": "## Heading"}, {"id": "research.md:1", "text": "Paragraph https://example.com 3:45 [1]"}]}


def test_unchanged_document_needs_zero_calls(tmp_path):
    c = concert(tmp_path); assert not english_update.refresh_concert(c, FakeLLM([good()]))["blocked"]
    llm = FakeLLM([]); assert english_update.refresh_concert(c, llm)["unchanged"] is True; assert llm.calls == []


def test_stale_document_fingerprint_is_rebuilt_without_model_call(tmp_path):
    c = concert(tmp_path); english_update.refresh_concert(c, FakeLLM([good()]))
    path = tmp_path / "content/en" / f"{c.id}.json"; cached = json.loads(path.read_text())
    cached["files"]["research.md"]["source_sha256"] = "stale"; path.write_text(json.dumps(cached))
    result = english_update.refresh_concert(c, FakeLLM([]))
    assert result["packet_refreshed"] is True and result["calls"] == 0
    assert json.loads(path.read_text())["files"]["research.md"]["source_sha256"] != "stale"


def test_english_primary_mismatch_cannot_publish_a_stale_cached_edition(tmp_path):
    c = concert(tmp_path); english_update.refresh_concert(c, FakeLLM([good()]))
    c.path("research.en.md").write_text("## Heading\n\nNew canonical English https://example.com 3:45 [1]")
    source = c.path("research.md").read_text()
    edition = english_update.english.edition(tmp_path, c.id, {"research.md": source})
    assert edition["files"] == {}
    assert "English primary does not match cached edition" in edition["missing"]["research.md"]


def test_canonical_english_meta_is_not_overwritten_by_a_legacy_field_cache(tmp_path):
    chinese = "旧中文简介"
    fields = tmp_path / "content/en/fields.json"; fields.parent.mkdir(parents=True)
    fields.write_text(json.dumps({english_update.english.digest(chinese): {"text": "Stale field cache"}}))
    meta = {"canonical_language": "en", "tagline_zh": chinese, "tagline_en": "English primary tagline",
            "people": [{"bio_zh": "旧中文生平", "bio_en": "English primary biography"}]}
    rendered = english_update.english.metadata_edition(tmp_path, meta)
    assert rendered["tagline_en"] == "English primary tagline"
    assert rendered["people"][0]["bio_en"] == "English primary biography"
    folder = tmp_path / "concerts/2027/2027-02-12-example"; folder.mkdir(parents=True)
    (folder / "meta.json").write_text(json.dumps(meta))
    (tmp_path / "concerts/index.json").write_text(json.dumps({"concerts": [{"id": "2027-02-12-example"}]}))
    assert english_update.english.field_packet(tmp_path) == {}


def test_legacy_adoption_rejects_a_newer_cache_entry_without_overwriting_it(tmp_path):
    c = concert(tmp_path)
    path = tmp_path / "content/en" / f"{c.id}.json"
    class Changing(FakeLLM):
        def ask(self, prompt, **kwargs):
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text('{"files":{"newer":{}}}')
            return super().ask(prompt, **kwargs)
    result = english_update.refresh_concert(c, Changing([good()]))
    assert result["blocked"] == [{"scope": "documents", "name": "research.md",
                                   "reason": "english_cache_changed_during_pair_commit"}]
    assert json.loads(path.read_text()) == {"files": {"newer": {}}}
    assert not c.path("research.en.md").exists()


def test_snapshot_witness_rejects_an_import_between_cache_read_and_legacy_adoption(tmp_path, monkeypatch):
    c = concert(tmp_path)
    source = c.path("research.md").read_text()
    record = english_update.english.packet(c.id, {"research.md": source})["files"]["research.md"]
    for block, text in zip(record["blocks"], ["## Heading", "Paragraph https://example.com 3:45 [1]"]):
        block["text"] = text
    path = tmp_path / "content/en" / f"{c.id}.json"; path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"files": {"research.md": record}}))
    original = english_update._target_snapshot

    def interposed(target):
        cached, witness = original(target)
        target.write_text('{"files":{"imported-after-read":{}}}')
        return cached, witness

    monkeypatch.setattr(english_update, "_target_snapshot", interposed)
    result = english_update.refresh_concert(c, FakeLLM([]))
    assert result["blocked"] == [{"scope": "documents", "name": "research.md",
                                   "reason": "english_cache_changed_during_pair_commit"}]
    assert json.loads(path.read_text()) == {"files": {"imported-after-read": {}}}
    assert not c.path("research.en.md").exists()


def test_shared_target_lock_allows_only_one_interleaved_refresh_writer(tmp_path):
    c = concert(tmp_path)
    path = tmp_path / "content/en" / f"{c.id}.json"
    barrier = threading.Barrier(2)
    results = []

    class Waiting(FakeLLM):
        def ask(self, prompt, **kwargs):
            barrier.wait(timeout=5)  # Both refreshes must snapshot the same absent cache.
            return super().ask(prompt, **kwargs)

    def refresh(text):
        results.append(english_update.refresh_concert(c, Waiting([{
            "blocks": [{"id": "research.md:0", "text": "## Heading"},
                       {"id": "research.md:1", "text": text}],
        }])))

    first = threading.Thread(target=refresh, args=("First https://example.com 3:45 [1]",))
    second = threading.Thread(target=refresh, args=("Second https://example.com 3:45 [1]",))
    first.start(); second.start(); first.join(timeout=10); second.join(timeout=10)
    assert not first.is_alive() and not second.is_alive()
    assert sum(not result["blocked"] for result in results) == 1
    assert sum(result["blocked"] == [{"scope": "documents", "name": "research.md",
                                        "reason": "english_cache_changed_during_pair_commit"}]
               for result in results) == 1
    # The losing writer did not overwrite the valid archive produced by the winner.
    saved = json.loads(path.read_text())
    assert saved["files"]["research.md"]["blocks"][1]["text"] in {
        "First https://example.com 3:45 [1]", "Second https://example.com 3:45 [1]"}


def test_shared_locked_import_merges_distinct_updates(tmp_path):
    root = tmp_path
    target = root / "content/en/fields.json"
    barrier = threading.Barrier(2)
    results = []

    def writer(key, text):
        barrier.wait(timeout=5)
        results.append(english_update.english.update_json_locked(
            root, target, lambda current: {**current, key: {"text": text}}))

    first = threading.Thread(target=writer, args=("one", "One"))
    second = threading.Thread(target=writer, args=("two", "Two"))
    first.start(); second.start(); first.join(timeout=10); second.join(timeout=10)
    assert not first.is_alive() and not second.is_alive()
    assert json.loads(target.read_text()) == {"one": {"text": "One"}, "two": {"text": "Two"}}


def test_existing_english_primary_updates_chinese_forward_without_reverse_translation(tmp_path):
    c = concert(tmp_path); english_update.refresh_concert(c, FakeLLM([good()]))
    c.path("research.md").write_text("## 标题\n\n更新 https://example.com 3:45 [1]")
    llm = FakeLLM([{"blocks": [{"id": "1", "text": "## 标题"},
                                 {"id": "2", "text": "更新 https://example.com 3:45 [1]"}]}])
    assert english_update.refresh_concert(c, llm)["updated"] == ["research.md"]
    assert llm.calls[0][1]["kind"] == "english_primary_to_chinese"
    assert "Translate these public English" in llm.calls[0][0]
    saved = json.loads((tmp_path / "content/en" / f"{c.id}.json").read_text())
    assert saved["files"]["research.md"]["blocks"][0]["text"] == "## Heading"
    assert c.path("research.en.md").read_text().startswith("## Heading")


def test_invalid_forward_chinese_output_keeps_existing_english_and_archive(tmp_path):
    c = concert(tmp_path); english_update.refresh_concert(c, FakeLLM([good()]))
    old = (tmp_path / "content/en" / f"{c.id}.json").read_text()
    primary = c.path("research.en.md").read_text()
    c.path("research.md").write_text("## 新标题\n\n更新 https://example.com 3:45 [1]")
    result = english_update.refresh_concert(c, FakeLLM([{"blocks": []}]))
    assert result["blocked"] and result["calls"] == 0
    assert (tmp_path / "content/en" / f"{c.id}.json").read_text() == old
    assert c.path("research.en.md").read_text() == primary


def test_rejects_chinese_or_changed_url_or_time(tmp_path):
    c = concert(tmp_path); bad = {"blocks": [{"id": "research.md:0", "text": "## 标题"}, {"id": "research.md:1", "text": "Paragraph https://other.example 3:46 [1]"}]}
    assert english_update.refresh_concert(c, FakeLLM([bad, bad]))["blocked"]


def test_concurrent_source_change_refuses_write(tmp_path):
    c = concert(tmp_path)
    class Changing(FakeLLM):
        def ask(self, prompt, **kwargs): c.path("research.md").write_text("## 新来源"); return super().ask(prompt, **kwargs)
    assert english_update.refresh_concert(c, Changing([good()]))["blocked"] == [{"scope": "documents", "reason": "source_changed_during_refresh"}]


def test_fields_are_public_scoped_and_bounded(tmp_path):
    (tmp_path / "concerts").mkdir(); (tmp_path / "concerts/index.json").write_text(json.dumps({"articles": [{"id": "a", "title": "公开文章"}], "concerts": []}))
    class Cfg: root = tmp_path
    result = english_update.refresh_fields(Cfg(), FakeLLM([{"fields": []}, {"fields": []}]), limit=1)
    assert result["blocked"] and result["calls"] == 2


def test_fields_over_limit_returns_remaining_instead_of_done(tmp_path):
    (tmp_path / "concerts").mkdir(); (tmp_path / "concerts/index.json").write_text(json.dumps({"articles": [{"id": "a", "title": "甲"}, {"id": "b", "title": "乙"}], "concerts": []}))
    class Cfg: root = tmp_path
    first = english_update.english.digest("甲")
    result = english_update.refresh_fields(Cfg(), FakeLLM([{"fields": [{"sha256": first, "text": "A"}]}]), limit=1)
    assert result["updated"] == [first] and result["remaining"] == [english_update.english.digest("乙")]
    assert result["blocked"][0]["reason"] == "limit_reached"


def test_fields_write_valid_public_translation_and_never_prompt_private_metadata(tmp_path):
    folder = tmp_path / "concerts/2027/2027-02-12-example"; folder.mkdir(parents=True)
    (tmp_path / "concerts/index.json").write_text(json.dumps({"articles": [{"id": "a", "title": "公开文章"}], "concerts": [{"id": "2027-02-12-example"}]}))
    (folder / "meta.json").write_text(json.dumps({"private_notes": "绝不能出现", "people": [{"bio_zh": "公开生平"}]}))
    class Cfg: root = tmp_path
    packet = english_update.english.field_packet(tmp_path)
    response = {"fields": [{"sha256": key, "text": "Public article" if source == "公开文章" else "Public biography"} for key, row in packet.items() for source in [row["source"]]]}
    llm = FakeLLM([response])
    assert not english_update.refresh_fields(Cfg(), llm)["blocked"]
    assert "绝不能出现" not in llm.calls[0][0]
    assert json.loads((tmp_path / "content/en/fields.json").read_text())


def test_field_source_change_during_refresh_refuses_import(tmp_path):
    (tmp_path / "concerts").mkdir(); index = tmp_path / "concerts/index.json"
    index.write_text(json.dumps({"articles": [{"id": "a", "title": "公开文章"}], "concerts": []}))
    class Cfg: root = tmp_path
    key = english_update.english.digest("公开文章")
    class Changing(FakeLLM):
        def ask(self, prompt, **kwargs):
            index.write_text(json.dumps({"articles": [{"id": "a", "title": "已变更"}], "concerts": []}))
            return super().ask(prompt, **kwargs)
    result = english_update.refresh_fields(Cfg(), Changing([{"fields": [{"sha256": key, "text": "Published article"}]}]))
    assert result["blocked"] == [{"scope": "fields", "reason": "source_changed_during_refresh"}]
