import pytest

from concert_master.research import _english_only


class LLM:
    def __init__(self, reply): self.reply = reply; self.calls = 0
    def ask(self, *args, **kwargs): self.calls += 1; return self.reply


def test_cjk_guide_gets_one_structurally_identical_english_repair():
    raw = "## Work\n- **Track 1 · 3:20** 中文 https://example.test/a [1]\n"
    llm = LLM("## Work\n- **Track 1 · 3:20** English https://example.test/a [1]\n")
    out = _english_only(raw, llm, "guide")
    assert "English" in out
    assert llm.calls == 1


def test_english_primary_does_not_request_a_corrective_call():
    llm = LLM("unexpected")
    raw = "## Work\n- **Track 1 · 3:20** English https://example.test/a [1]\n"
    assert _english_only(raw, llm, "guide") == raw
    assert llm.calls == 0


def test_repair_rejects_changed_anchor_or_remaining_cjk():
    raw = "## Work\n- **Track 1 · 3:20** 中文 https://example.test/a [1]\n"
    with pytest.raises(ValueError):
        _english_only(raw, LLM("## Work\n- **Track 1 · 3:21** English https://example.test/a [1]\n"), "guide")
    with pytest.raises(ValueError):
        _english_only(raw, LLM("## Work\n- **Track 1 · 3:20** 㐀 https://example.test/a [1]\n"), "guide")
