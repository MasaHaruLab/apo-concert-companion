import json

from concert_master import english, english_primary
from concert_master.archive import Concert


class FakeLLM:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def ask(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return self.response


def concert(tmp_path):
    folder = tmp_path / "concerts/2027/2027-01-01-example"
    folder.mkdir(parents=True)
    (folder / "concert.json").write_text("{}")
    return Concert(folder)


def translated_blocks():
    return {"blocks": [
        {"id": "1", "text": "## 标题"},
        {"id": "2", "text": "中文段落 https://example.com 3:45 [1]"},
    ]}


def test_english_primary_writes_paired_chinese_and_source_bound_cache(tmp_path):
    c = concert(tmp_path)
    en = "## Heading\n\nEnglish paragraph https://example.com 3:45 [1]\n"
    result = english_primary.write_pair(c, "research.md", en, FakeLLM(translated_blocks()))
    assert result["state"] == "done"
    assert c.path("research.en.md").read_text() == en
    chinese = c.path("research.md").read_text()
    assert "中文段落" in chinese
    packet = json.loads((tmp_path / "content/en" / f"{c.id}.json").read_text())["files"]["research.md"]
    assert packet["canonical_language"] == "en"
    assert packet["origin"] == "authored_from_english_sources"
    assert packet["en_sha256"] == english.digest(en)
    assert not english.validate(chinese, packet)


def test_translation_failure_keeps_english_primary_and_never_changes_old_chinese_or_cache(tmp_path):
    c = concert(tmp_path)
    c.path("research.md").write_text("旧中文\n")
    cache = tmp_path / "content/en" / f"{c.id}.json"
    cache.parent.mkdir(parents=True)
    cache.write_text('{"files":{"selection.md":{"keep":true}}}')
    result = english_primary.write_pair(c, "research.md", "## Heading\n\nEnglish paragraph\n", FakeLLM({"blocks": []}))
    assert result["state"] == "blocked"
    assert c.path("research.en.md").exists()
    assert c.path("research.md").read_text() == "旧中文\n"
    assert json.loads(cache.read_text()) == {"files": {"selection.md": {"keep": True}}}


def test_cache_merge_preserves_other_english_files(tmp_path):
    c = concert(tmp_path)
    target = tmp_path / "content/en" / f"{c.id}.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"files": {"selection.md": {"existing": True}}}))
    result = english_primary.write_pair(c, "research.md", "## Heading\n\nEnglish paragraph https://example.com 3:45 [1]\n", FakeLLM(translated_blocks()))
    assert result["state"] == "done"
    files = json.loads(target.read_text())["files"]
    assert files["selection.md"] == {"existing": True}
    assert files["research.md"]["canonical_language"] == "en"


def test_adopting_legacy_pair_marks_its_true_origin_without_rewriting_chinese(tmp_path):
    c = concert(tmp_path)
    chinese = "## 标题\n\n中文段落 https://example.com 3:45 [1]\n"
    c.path("research.md").write_text(chinese)
    en = "## Heading\n\nEnglish paragraph https://example.com 3:45 [1]\n"
    result = english_primary.adopt_legacy_pair(c, "research.md", en)
    assert result["state"] == "done"
    assert c.path("research.md").read_text() == chinese
    packet = json.loads((tmp_path / "content/en" / f"{c.id}.json").read_text())["files"]["research.md"]
    assert packet["origin"] == "legacy_zh_translation"
    assert c.path("research.en.md").read_text() == en


def test_reordered_translation_blocks_are_rejected_without_changing_chinese(tmp_path):
    c = concert(tmp_path)
    c.path("research.md").write_text("旧中文\n")
    result = english_primary.write_pair(c, "research.md", "## Heading\n\nEnglish paragraph\n", FakeLLM({"blocks": [
        {"id": "2", "text": "## 标题"}, {"id": "1", "text": "中文段落"},
    ]}))
    assert result["state"] == "blocked"
    assert c.path("research.md").read_text() == "旧中文\n"


def test_changed_english_primary_during_translation_does_not_overwrite_chinese_or_cache(tmp_path):
    c = concert(tmp_path)
    c.path("research.md").write_text("旧中文\n")
    en_path = c.path("research.en.md")
    class ChangesPrimary(FakeLLM):
        def ask(self, prompt, **kwargs):
            en_path.write_text("## Changed\n\nNew English\n")
            return translated_blocks()
    result = english_primary.write_pair(c, "research.md", "## Heading\n\nEnglish paragraph https://example.com 3:45 [1]\n", ChangesPrimary(None))
    assert result["state"] == "blocked"
    assert c.path("research.md").read_text() == "旧中文\n"
    assert not (tmp_path / "content/en" / f"{c.id}.json").exists()


def test_research_primary_saves_english_canonical_metadata_and_translated_ui_fields(tmp_path):
    from concert_master import research
    c = concert(tmp_path)
    c.save_data({"title": "Example", "performances": [{"date": "2027-01-01"}], "program": [], "artists": []})
    research_response = '''## 1. Composer — Work

### The composer

English prose.

## Sources

1. Source — https://example.com

```json
{"tagline_en":"A bright evening.","tagline_zh":"一个明亮的夜晚。","people":[{"name":"Artist","bio_en":"An English biography.","bio_zh":"一段中文生平。"}]}
```'''
    chinese_response = {"blocks": [
        {"id": str(i), "text": text.replace("Composer", "作曲家").replace("Work", "作品").replace("The composer", "作曲家").replace("English prose.", "中文正文。").replace("Sources", "来源").replace("Source", "来源")}
        for i, text in enumerate(english.blocks(research_response.split("```json")[0].strip()), 1)
    ]}
    class Writer:
        def __init__(self): self.calls = 0
        def ask(self, prompt, **kwargs):
            self.calls += 1
            return research_response if self.calls == 1 else chinese_response
    result = research.write_research(c, Writer())
    assert result["research"]["state"] == "done"
    assert c.path("research.en.md").exists()
    meta = json.loads(c.path("meta.json").read_text())
    assert meta["canonical_language"] == "en"
    assert meta["tagline_en"] == "A bright evening."
    assert meta["tagline_zh"] == "一个明亮的夜晚。"


def test_interleaved_legacy_adoption_allows_only_one_cache_winner(tmp_path, monkeypatch):
    import threading
    c = concert(tmp_path)
    c.path("research.md").write_text("## 标题\n\n中文段落 https://example.com 3:45 [1]\n")
    barrier = threading.Barrier(2)
    original = english_primary._cache_record
    def pause_before_commit(*args, **kwargs):
        barrier.wait(timeout=2)
        return original(*args, **kwargs)
    monkeypatch.setattr(english_primary, "_cache_record", pause_before_commit)
    results = []
    def adopt(text):
        results.append(english_primary.adopt_legacy_pair(c, "research.md", text))
    first = threading.Thread(target=adopt, args=("## Heading\n\nFirst English https://example.com 3:45 [1]\n",))
    second = threading.Thread(target=adopt, args=("## Heading\n\nSecond English https://example.com 3:45 [1]\n",))
    first.start(); second.start(); first.join(); second.join()
    assert sorted(row["state"] for row in results) == ["blocked", "done"]
    assert {row["reason"] for row in results if row["state"] == "blocked"} == {"english_cache_changed_during_pair_commit"}


def test_explicit_absent_witnesses_allow_only_one_concurrent_legacy_adoption(tmp_path, monkeypatch):
    import threading
    c = concert(tmp_path)
    c.path("research.md").write_text("## 标题\n\n中文段落 https://example.com 3:45 [1]\n")
    barrier = threading.Barrier(2)
    original = english_primary._cache_record
    def pause_before_commit(*args, **kwargs):
        barrier.wait(timeout=2)
        return original(*args, **kwargs)
    monkeypatch.setattr(english_primary, "_cache_record", pause_before_commit)
    results = []
    def adopt(text):
        results.append(english_primary.adopt_legacy_pair(
            c, "research.md", text, expected_cache_sha=None, expected_primary_sha=None,
            expected_chinese_sha=english.target_fingerprint(c.path("research.md"))))
    first = threading.Thread(target=adopt, args=("## Heading\n\nFirst English https://example.com 3:45 [1]\n",))
    second = threading.Thread(target=adopt, args=("## Heading\n\nSecond English https://example.com 3:45 [1]\n",))
    first.start(); second.start(); first.join(); second.join()
    assert sorted(row["state"] for row in results) == ["blocked", "done"]
    assert {row["reason"] for row in results if row["state"] == "blocked"} <= {
        "english_cache_changed_during_pair_commit", "english_primary_changed_during_pair_commit",
    }


def test_maintenance_cannot_restore_stale_primary_read_before_a_new_writer(tmp_path):
    c = concert(tmp_path)
    c.path("research.md").write_text("旧中文\n")
    en_path = c.path("research.en.md")
    old = "## Heading\n\nOld English\n"
    new = "## Heading\n\nNew English\n"
    en_path.write_text(new)
    result = english_primary.write_pair(c, "research.md", old, FakeLLM(translated_blocks()),
                                        expected_primary_sha=english.digest(old))
    assert result["state"] == "blocked"
    assert result["reason"] == "english_primary_changed_before_translation"
    assert en_path.read_text() == new
    assert c.path("research.md").read_text() == "旧中文\n"
    assert not (tmp_path / "content/en" / f"{c.id}.json").exists()
