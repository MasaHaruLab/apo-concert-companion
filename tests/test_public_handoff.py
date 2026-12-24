import datetime as dt
import json
from types import SimpleNamespace

from concert_master import public_handoff
from concert_master.collections import build_bundle
from test_core import env

OWNER = "第二乐章一开始我就坐直了。从我的座位能看见定音鼓手在数拍子。"
CHAT = "听起来那段安静对你很重要，可以再说说定音鼓进来的那一刻。"


def _material(env):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    d = c.path("discussion"); d.mkdir(parents=True, exist_ok=True)
    (d / "2026-10-16-现场听感.md").write_text(
        f"# 现场听感\n\n## 消息 1 · 用户原文\n\n{OWNER}\n\n## 消息 2 · ChatGPT 原文\n\n{CHAT}\n")
    (d / "2026-10-14-入口.md").write_text(
        "# 入口\n\n入口之后未附用户亲手输入的自然聊天。\n\n## 消息 1 · 用户原文\n\n【网站自动入口，仅用于资料导航】\n")
    c.path("research.md").write_text("# research\n")
    bundle, manifest = build_bundle(cfg, archive, [c.id])
    return cfg, archive, c, bundle, manifest


def _configure(cfg, tmp_path):
    cfg.raw["writing"] = {"write_command": "~/bin/article-writer write --handoff {handoff} --date {date}",
                          "publish_command": "article-writer publish {article}", "recap_dir": str(tmp_path / "每日复盘")}


def _good(c):
    names = "、".join(w.get("composer_zh") or w["composer"] for w in c.data["program"])
    return f"# 一场音乐会\n\n那晚的曲目是{names}。我坐在侧面，看得见定音鼓。\n"


def test_handoff_carries_the_brief_the_whole_programme_and_every_source(env, tmp_path):
    cfg, archive, c, bundle, manifest = _material(env)
    _configure(cfg, tmp_path)
    recaps = tmp_path / "每日复盘"; recaps.mkdir()
    next_day = c.date + dt.timedelta(days=1)
    (recaps / f"{next_day.isoformat()} 复盘.md").write_text("# 复盘\n")
    text = public_handoff.write(cfg, archive, bundle, manifest, today=dt.date(2026, 10, 21)).read_text()
    assert "## 写作要求（音乐会文章）" in text and "只写中文" in text
    assert "原词原句" not in text
    programme = text.split("## 完整曲目", 1)[1].split("## 你的听感", 1)[0]
    assert all((w.get("composer_zh") or w["composer"]) in programme for w in c.data["program"])
    feel = text.split("## 你的听感", 1)[1].split("## 当天与第二天的复盘", 1)[0]
    assert OWNER in feel and CHAT not in feel and "网站自动入口" not in feel
    assert f"{next_day.isoformat()} 复盘.md" in text and f"（{c.date.isoformat()} 没有复盘）" in text
    assert "研究资料：" in text and "discussion-writing.md" in text
    assert "Clara Schumann（克拉拉·舒曼）" in text and "半角阿拉伯数字" in text and "## 文风参照" not in text
    bach = tmp_path / "巴赫无伴奏.md"; bach.write_text("# 巴赫\n")
    cfg.raw["writing"]["exemplars"] = [str(bach), str(tmp_path / "missing.md")]
    text = public_handoff.write(cfg, archive, bundle, manifest, today=dt.date(2026, 10, 21)).read_text()
    style = text.split("## 文风参照", 1)[1].split("## 完整曲目", 1)[0]
    assert str(bach) in style and "（找不到：" in style
    style_dir = tmp_path / "_文风"; (style_dir / "改稿记录").mkdir(parents=True)
    (style_dir / "范文 · 贝四（发表版）.md").write_text("# 贝四\n"); (style_dir / "改稿记录" / "贝四.md").write_text("# 改\n")
    (style_dir / "文风增补草案（音乐文章）.md").write_text("# 草案\n")
    (style_dir / "社媒").mkdir(); (style_dir / "社媒" / "帖子.md").write_text("# 帖子\n")
    cfg.raw["writing"]["exemplars"] = [str(style_dir)]
    text = public_handoff.write(cfg, archive, bundle, manifest, today=dt.date(2026, 10, 21)).read_text()
    assert "范文 · 贝四（发表版）.md" in text and "改稿记录/贝四.md" not in text  # raw records are folded into the rules
    assert "草案" not in text.split("## 完整曲目")[0] and "帖子.md" not in text


def test_full_width_digits_are_sent_back():
    assert any("全角数字" in p for p in public_handoff.article_problems("# 贝四\n\n写于１８０５—１８０６年。\n", []))
    assert public_handoff.article_problems("# 贝四\n\n写于 1805—1806 年。\n", []) == []


class Runner:
    """Stands in for the writer command: `write …` then `publish ARTICLE`."""
    def __init__(self, articles, published=None, code=0):
        self.articles, self.calls, self.code = list(articles), [], code
        self.published = published if published is not None else {"state": "sent_to_draft_box", "media_id": "m1", "readback": True}

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if "write" in argv:
            path = self.articles.pop(0)
            return SimpleNamespace(returncode=0, stdout=json.dumps({"state": "written", "article": str(path)}) + "\n", stderr="")
        out = {**self.published, "article": argv[-1]}
        return SimpleNamespace(returncode=self.code, stdout="log\n" + json.dumps(out, ensure_ascii=False) + "\n", stderr="")


def _article(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_a_checked_article_is_published_and_unchanged_material_is_not_resent(env, tmp_path):
    cfg, archive, c, bundle, manifest = _material(env)
    _configure(cfg, tmp_path)
    good = _article(tmp_path, "a.md", _good(c))
    runner = Runner([good])
    result = public_handoff.run(cfg, archive, bundle, manifest, runner=runner)
    assert result["state"] == "sent_to_draft_box" and result["media_id"] == "m1"
    write, publish = runner.calls
    assert write[0].endswith("/bin/article-writer") and "~" not in write[0]
    assert write[1:4] == ["write", "--handoff", str(public_handoff.Path(bundle) / "public-handoff.md")]
    assert write[4:] == ["--date", c.date.isoformat()] and publish[1:] == ["publish", str(good)]
    again = public_handoff.run(cfg, archive, bundle, manifest, runner=Runner([]))
    assert again["state"] == "already_sent" and again["media_id"] == "m1"


def test_the_owner_requirements_get_one_rewrite_with_the_problems_named(env, tmp_path):
    cfg, archive, c, bundle, manifest = _material(env)
    _configure(cfg, tmp_path)
    chatty = _article(tmp_path, "a.md", "# 贝四\n\n我去问了 ChatGPT，它说很好！！The orchestra played with remarkable warmth and a clear sense of line.\n")
    good = _article(tmp_path, "a v2.md", _good(c))
    runner = Runner([chatty, good])
    assert public_handoff.run(cfg, archive, bundle, manifest, runner=runner)["state"] == "sent_to_draft_box"
    assert len(runner.calls) == 3 and runner.calls[-1][-1] == str(good)
    handoff = (public_handoff.Path(bundle) / "public-handoff.md").read_text()
    feedback = handoff.split("## 上一稿的问题", 1)[1]
    assert "整句英文" in feedback and "感叹号有 2 个" in feedback
    assert all((w.get("composer_zh") or w["composer"]) in feedback for w in c.data["program"])
    # Still wrong after the rewrite: stop before publishing and say why.
    cfg2, archive2, c2, bundle2, manifest2 = cfg, archive, c, bundle, manifest
    (public_handoff.Path(bundle2) / "drafts" / public_handoff.RECEIPT).unlink()
    runner = Runner([chatty, chatty])
    result = public_handoff.run(cfg2, archive2, bundle2, manifest2, runner=runner)
    assert result["state"] == "failed" and result["stage"] == "article_check" and "整句英文" in result["reason"]
    assert not any("publish" in call for call in runner.calls)


def test_unconfirmed_delivery_is_a_failure(env, tmp_path):
    cfg, archive, c, bundle, manifest = _material(env)
    _configure(cfg, tmp_path)
    good = _article(tmp_path, "a.md", _good(c))
    unread = Runner([good], published={"state": "sent_to_draft_box", "media_id": "x", "readback": False})
    assert public_handoff.run(cfg, archive, bundle, manifest, runner=unread)["state"] == "failed"
    stopped = Runner([good], published={"state": "failed", "stage": "cover", "reason": "cover dispatch refused"}, code=1)
    result = public_handoff.run(cfg, archive, bundle, manifest, runner=stopped)
    assert result == {**result, "state": "failed", "stage": "cover", "reason": "cover dispatch refused", "article": str(good)}
    cfg.raw["writing"] = {}
    assert public_handoff.run(cfg, archive, bundle, manifest)["state"] == "blocked"


def test_an_article_stopped_at_the_cover_is_published_not_rewritten(env, tmp_path):
    cfg, archive, c, bundle, manifest = _material(env)
    _configure(cfg, tmp_path)
    good = _article(tmp_path, "a.md", _good(c))
    public_handoff.run(cfg, archive, bundle, manifest,
                       runner=Runner([good], published={"state": "failed", "stage": "cover", "reason": "refused"}, code=1))
    runner = Runner([])
    assert public_handoff.run(cfg, archive, bundle, manifest, runner=runner)["state"] == "sent_to_draft_box"
    assert len(runner.calls) == 1 and runner.calls[0][1:] == ["publish", str(good)]
    # A push that may have happened is never retried as a publish of its own.
    receipt = public_handoff.Path(bundle) / "drafts" / public_handoff.RECEIPT
    receipt.write_text(json.dumps({**json.loads(receipt.read_text()), "state": "failed", "stage": "push"}))
    runner = Runner([good])
    public_handoff.run(cfg, archive, bundle, manifest, runner=runner)
    assert "write" in runner.calls[0]


def test_website_collection_publishes_sent_or_fails_visibly(env, monkeypatch, capsys):
    import pytest
    from concert_master import cli, gitsync
    cfg, archive, c, _, _ = _material(env)
    published = []
    monkeypatch.setattr(gitsync, "pull", lambda cfg: "up to date")
    monkeypatch.setattr(cli, "_publish_article_progress", lambda cfg, archive, ids, request_id, state, *_: published.append(state))
    monkeypatch.setenv("CM_COLLECTION_REQUEST_ID", "12345678-1234-4234-9234-123456789abc")
    args = SimpleNamespace(concerts=[c.id], name=None, draft=True)
    monkeypatch.setattr(public_handoff, "run", lambda *a, **k: {"state": "sent_to_draft_box", "article": "/vault/a.md"})
    cli._cmd_collection_locked(cfg, args, lambda *_: None)
    assert published == ["sent_to_draft_box"] and '"sent_to_draft_box"' in capsys.readouterr().out
    monkeypatch.setattr(public_handoff, "run", lambda *a, **k: {"state": "failed", "reason": "exit 1"})
    with pytest.raises(SystemExit):
        cli._cmd_collection_locked(cfg, args, lambda *_: None)
    assert published[-1] == "failed"
