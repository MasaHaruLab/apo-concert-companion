import json

import pytest

from concert_master import english, english_primary, research
from concert_master.archive import Concert, write_json


def _concert(tmp_path):
    folder = tmp_path / "concerts/2027/2027-01-01-example"
    folder.mkdir(parents=True)
    concert = Concert(folder)
    concert.save_data({
        "title": "Example concert",
        "performances": [{"date": "2027-01-01"}],
    })
    write_json(concert.path("recordings.json"), {"works": [{
        "order": 1,
        "spec": {"composer": "Example", "work": "Example work"},
        "chosen": {
            "recording": "Example performers",
            "album": {"name": "Example album", "release_date": "2001"},
            "tracks": [{"name": "Example movement", "duration_ms": 200000}],
            "sources": [],
        },
        "attempts": [],
        "candidates": [],
    }]})
    return concert


def _translation(text):
    return {"blocks": [
        {"id": str(index), "text": block + " 中文"}
        for index, block in enumerate(english.blocks(text), 1)
    ]}


def _save_pair(concert, name, text):
    result = english_primary.write_pair(concert, name, text, type("Translator", (), {
        "ask": lambda self, *_args, **_kwargs: _translation(text),
    })())
    assert result["state"] == "done"


def _snapshot(concert):
    cache = concert.dir.parents[2] / "content/en" / f"{concert.id}.json"
    return {
        "guide_en": concert.path("listening-guide.en.md").read_bytes(),
        "guide_zh": concert.path("listening-guide.md").read_bytes(),
        "selection_en": concert.path("selection.en.md").read_bytes(),
        "selection_zh": concert.path("selection.md").read_bytes(),
        "cache": cache.read_bytes(),
    }


class _GuideLLM:
    def __init__(self, guide, repair):
        self.guide, self.repair = guide, repair
        self.calls = []

    def ask(self, _prompt, **kwargs):
        kind = kwargs["kind"]
        self.calls.append(kind)
        if kind == "listening_guide":
            return self.guide
        if kind == "listening_guide_english_repair":
            return self.repair
        raise AssertionError(f"unexpected model call: {kind}")


_BAD_REPAIRS = [
    "## 1. Example — Example work\n- **Track 1 · 0:00** 仍有中文 https://example.test/source [1] 12\n",
    "## 1. Example — Example work\n- **Track 1 · 0:00** English https://wrong.test/source [1] 12\n",
    "## 1. Example — Example work\n- **Track 1 · 0:01** English https://example.test/source [1] 12\n",
    "## 1. Example — Example work\n- **Track 1 · 0:00** English https://example.test/source [2] 12\n",
    "## 1. Example — Example work\n- **Track 1 · 0:00** English https://example.test/source [1] 13\n",
    "## 1. Example — Example work\nEnglish https://example.test/source [1] 12\n",
]


@pytest.mark.parametrize("bad_repair", _BAD_REPAIRS)
def test_bad_guide_repair_never_mutates_existing_pairs_or_cache(tmp_path, bad_repair):
    concert = _concert(tmp_path)
    _save_pair(concert, "listening-guide.md", "## Old guide\n\n- **Track 1 · 0:00** old https://old.test/guide [9]\n")
    _save_pair(concert, "selection.md", "Old selection https://old.test/selection [8]\n")
    before = _snapshot(concert)
    draft = "## 1. Example — Example work\n- **Track 1 · 0:00** 中文 https://example.test/source [1] 12\n"
    llm = _GuideLLM(draft, bad_repair)

    with pytest.raises(ValueError, match="English corrective pass"):
        research.write_guide(concert, llm)

    assert llm.calls == ["listening_guide", "listening_guide_english_repair"]
    assert _snapshot(concert) == before


class _SuccessfulGuideLLM:
    def __init__(self, guide, selection):
        self.guide, self.selection = guide, selection
        self.calls = []

    def ask(self, _prompt, **kwargs):
        kind = kwargs["kind"]
        self.calls.append(kind)
        if kind == "listening_guide":
            return self.guide
        if kind == "selection_note":
            return self.selection
        if kind == "english_primary_to_chinese":
            source = json.loads(_prompt.split("\n\n", 1)[1])
            return {"blocks": [{"id": row["id"], "text": row["source"] + " 中文"} for row in source]}
        raise AssertionError(f"unexpected model call: {kind}")


def test_english_guide_and_selection_do_not_request_corrective_pass(tmp_path):
    concert = _concert(tmp_path)
    guide = "## 1. Example — Example work\n- **Track 1 · 0:00** English https://example.test/source [1] 12\n"
    selection = "English selection https://example.test/selection [2] 15\n"
    llm = _SuccessfulGuideLLM(guide, selection)

    result = research.write_guide(concert, llm)

    assert result["guide"]["state"] == result["selection"]["state"] == "done"
    assert not [kind for kind in llm.calls if kind.endswith("_english_repair")]
    assert concert.path("listening-guide.en.md").read_text() == guide
    assert concert.path("selection.en.md").read_text() == selection


class _SelectionFailureLLM:
    def __init__(self, guide):
        self.guide = guide
        self.calls = []

    def ask(self, _prompt, **kwargs):
        kind = kwargs["kind"]
        self.calls.append(kind)
        if kind == "listening_guide":
            return self.guide
        if kind == "english_primary_to_chinese":
            source = json.loads(_prompt.split("\n\n", 1)[1])
            return {"blocks": [{"id": row["id"], "text": row["source"] + " 中文"} for row in source]}
        if kind == "selection_note":
            return "中文 selection https://example.test/selection [2] 15\n"
        if kind == "selection_note_english_repair":
            return "仍有中文 selection https://example.test/selection [2] 15\n"
        raise AssertionError(f"unexpected model call: {kind}")


def test_selection_failure_preserves_its_old_pair_after_guide_commits(tmp_path):
    concert = _concert(tmp_path)
    _save_pair(concert, "selection.md", "Old selection https://old.test/selection [8]\n")
    selection_before = {
        "en": concert.path("selection.en.md").read_bytes(),
        "zh": concert.path("selection.md").read_bytes(),
    }
    cache = concert.dir.parents[2] / "content/en" / f"{concert.id}.json"
    selection_record_before = json.loads(cache.read_text())["files"]["selection.md"]
    guide = "## 1. Example — Example work\n- **Track 1 · 0:00** English https://example.test/source [1] 12\n"
    llm = _SelectionFailureLLM(guide)

    with pytest.raises(ValueError, match="English corrective pass"):
        research.write_guide(concert, llm)

    assert concert.path("listening-guide.en.md").read_text() == guide
    assert concert.path("selection.en.md").read_bytes() == selection_before["en"]
    assert concert.path("selection.md").read_bytes() == selection_before["zh"]
    files = json.loads(cache.read_text())["files"]
    assert files["selection.md"] == selection_record_before
    assert files["listening-guide.md"]["en_sha256"] == english.digest(guide)
