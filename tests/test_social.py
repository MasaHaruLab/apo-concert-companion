"""X / LinkedIn posts after the owner publishes a concert article on WeChat."""
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from concert_master import social
from concert_master.archive import write_json
from concert_master.config import Config, load_config
from test_core import env  # noqa: F401

NOW = dt.datetime(2026, 11, 2, 9, 10, tzinfo=dt.timezone.utc)
EN = "https://your-site.example/?lang=en#/c/2026-10-15-beethoven"
WECHAT = "https://mp.weixin.qq.com/s/abcDEF"
POSTS = {
    "x_en": f"The timpani in the slow movement was the evening for me. {EN}",
    "x_zh": f"那晚我坐在侧面，正好看见慢乐章里的定音鼓。{EN}",
    "li_en": f"I sat beside the timpani.\nWhat I saw changed how I hear the slow movement.\n\n...\n\nResearch, listening guide and playlist: {EN}\nFull article (Chinese): {WECHAT}",
    "li_zh": f"那晚我坐在定音鼓旁边。\n看到的东西改变了我听慢乐章的方式。\n\n公众号原文：{WECHAT}\n英文页（研究、聆听指南、歌单）：{EN}",
}


def make(tmp_path, **social_cfg):
    raw = json.loads(json.dumps(load_config().raw))
    raw["social"] = {**raw["social"], "enabled": True, "writer_command": "~/bin/post-writer write {article} --en-page {en_page} --wechat-url {wechat_url} --preview {preview}",
                     "learn_command": "", "voice_command": "", **social_cfg}
    cfg = Config(raw=raw, root=tmp_path)
    bundle = cfg.local_dir / "collections" / "2026-10-15-beethoven"
    write_json(bundle / "manifest.json", {"concerts": [{"id": "2026-10-15-beethoven", "date": "2026-10-15",
                                                        "title": "Beethoven's Piano Concerto No. 4"}]})
    article = tmp_path / "articles/2026-10-15 定音鼓的位置.md"
    write_json(bundle / "drafts/public-receipt.json", {"state": "sent_to_draft_box", "title": "定音鼓的位置",
                                                        "article": str(article), "media_id": "m1", "readback": True,
                                                        "at": "2026-10-30T08:00:00+00:00"})
    return cfg, bundle, article


@pytest.fixture(autouse=True)
def links(monkeypatch):
    """WeChat links the owner pasted into the concert discussions; the page title matches."""
    pasted = [WECHAT]
    monkeypatch.setattr(social, "discussion_links", lambda cfg, manifest, since: list(pasted))
    monkeypatch.setattr(social, "page_title", lambda url, client=None: "定音鼓的位置")
    return pasted


class FakeWriter:
    """Stands in for ~/bin/post-writer write."""
    def __init__(self, article):
        self.calls, self.article = [], article

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0].endswith("keep-published"):
            published = self.article.parent / "_文风" / "范文 · 定音鼓的位置（发表版）.md"
            published.parent.mkdir(parents=True, exist_ok=True)
            published.write_text("# 定音鼓的位置\n\n发表版正文\n")
            out = {"published": str(published), "lessons": str(published.parent / "改稿记录" / self.article.name)}
            return SimpleNamespace(returncode=0, stdout=json.dumps(out, ensure_ascii=False) + "\n", stderr="")
        preview = self.article.parent / "社媒" / f"{self.article.stem}.md"
        preview.parent.mkdir(parents=True, exist_ok=True)
        preview.write_text("\n".join(f"## {social.LABELS[k]}（…）\n\n{v}\n" for k, v in POSTS.items()))
        out = {"posts": POSTS, "preview": str(preview)}
        return SimpleNamespace(returncode=0, stdout="log\n" + json.dumps(out, ensure_ascii=False) + "\n", stderr="")


class Platform:
    def __init__(self, fail=None):
        self.posts, self.fail = [], fail

    def __call__(self, key, text, link, title):
        if self.fail:
            raise self.fail
        self.posts.append((key, link, title))
        return {"id": f"id-{key}", "url": f"https://example/{key}", "readback": True}


def test_x_counts_links_as_23_and_chinese_as_two():
    assert social.x_length("abc https://example.com/very/long/path?x=1") == 4 + 23
    assert social.x_length("中文，") == 6
    assert social.problems(POSTS, EN, WECHAT) == []
    assert "x_zh 不能放公众号链接" in social.problems({**POSTS, "x_zh": POSTS["x_zh"] + WECHAT}, EN, WECHAT)
    assert any("超过" in p for p in social.problems({**POSTS, "x_zh": "长" * 130 + EN}, EN, WECHAT))


def test_oauth1_signature_matches_an_independent_calculation():
    keys = {"X_API_KEY": "example-key", "X_API_SECRET": "example-secret",
            "X_ACCESS_TOKEN": "example-user", "X_ACCESS_TOKEN_SECRET": "example-user-secret"}
    header = social.oauth1_header("post", "https://api.twitter.com/1.1/statuses/update.json", keys,
                                  {"include_entities": "true", "status": "Hello Ladies + Gentlemen, a signed OAuth request!"},
                                  nonce="example-nonce", timestamp="1318622958")
    expected = "4CoqmDw4%2F%2BtOCgnJIjicdivTjoc%3D"
    assert f'oauth_signature="{expected}"' in header


def test_published_article_gets_posts_for_review_and_nothing_goes_out_unapproved(tmp_path, links):
    cfg, bundle, article = make(tmp_path)
    x, li = Platform(), Platform()
    links.clear()
    waiting = social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)
    assert waiting["state"] == "waiting_for_publish"
    links.append(WECHAT)
    brain = FakeWriter(article)
    rec = social.advance(cfg, bundle, brain, {"x": x, "li": li}, NOW)
    assert rec["state"] == "ready_for_review" and rec["wechat_url"] == WECHAT and not x.posts and not li.posts
    writer = brain.calls[-1]
    assert writer[0].endswith("/bin/post-writer") and writer[1:3] == ["write", str(article)]
    assert writer[writer.index("--en-page") + 1] == EN
    # A rescan does not write again or post.
    assert social.advance(cfg, bundle, brain, {"x": x, "li": li}, NOW)["state"] == "ready_for_review"
    assert len(brain.calls) == 1 and not x.posts


def test_approval_uses_vault_edits_and_posts_english_then_chinese_once(tmp_path):
    cfg, bundle, article = make(tmp_path)
    x, li = Platform(), Platform()
    rec = social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)
    preview = Path(rec["preview"])
    preview.write_text(preview.read_text().replace("was the evening for me", "was the whole evening"))
    rec = social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW, approve=True)
    assert rec["state"] == "posted" and "whole evening" in rec["posts"]["x_en"]
    assert [p[0] for p in x.posts] == ["x_en", "x_zh"] and [p[0] for p in li.posts] == ["li_en", "li_zh"]
    assert {p[1] for p in x.posts} == {EN}
    assert li.posts[0][1:] == (EN, "Beethoven's Piano Concerto No. 4 · research, listening guide and playlist")
    assert li.posts[1][1:] == (WECHAT, "定音鼓的位置")
    assert social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)["state"] == "posted"
    assert len(x.posts) == 2 and len(li.posts) == 2


def test_missing_credentials_hold_one_platform_and_the_other_still_posts(tmp_path, monkeypatch):
    cfg, bundle, article = make(tmp_path, auto_post=True)
    for key in social.X_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(social, "LI_TOKEN", tmp_path / "no-token.json")
    li = Platform()
    ready = social.posters(cfg, NOW)
    assert isinstance(ready["x"], str) and isinstance(ready["li"], str)
    rec = social.advance(cfg, bundle, FakeWriter(article), {"x": ready["x"], "li": li}, NOW)
    assert rec["state"] == "waiting_for_credentials" and "X_API_KEY" in rec["waiting"]["x"]
    assert [p[0] for p in li.posts] == ["li_en", "li_zh"]
    x = Platform()
    assert social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)["state"] == "posted"
    assert len(li.posts) == 2 and [p[0] for p in x.posts] == ["x_en", "x_zh"]


def test_an_unknown_outcome_is_never_resent_until_settled(tmp_path):
    cfg, bundle, article = make(tmp_path, auto_post=True)
    li = Platform()
    rec = social.advance(cfg, bundle, FakeWriter(article), {"x": Platform(fail=TimeoutError("read timeout")), "li": li}, NOW)
    assert rec["state"] == "needs_attention" and rec["sent"]["x_en"]["state"] == "unknown" and "x_zh" not in rec["sent"]
    x = Platform()
    assert social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)["state"] == "needs_attention" and not x.posts
    social.mark(cfg, bundle.name, "x_en", "https://x.com/i/web/status/1")
    assert social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)["state"] == "posted"
    assert [p[0] for p in x.posts] == ["x_zh"]


def test_a_rejected_post_is_tried_again_on_the_next_scan(tmp_path):
    cfg, bundle, article = make(tmp_path, auto_post=True)
    li = Platform()
    rec = social.advance(cfg, bundle, FakeWriter(article), {"x": Platform(fail=social.PostRejected("X 402")), "li": li}, NOW)
    assert rec["state"] == "will_retry" and rec["sent"]["x_en"]["state"] == "rejected"
    x = Platform()
    assert social.advance(cfg, bundle, FakeWriter(article), {"x": x, "li": li}, NOW)["state"] == "posted"


def test_an_article_never_published_stops_being_checked(tmp_path, links):
    cfg, bundle, article = make(tmp_path, watch_days=30)
    links.clear()
    brain = FakeWriter(article)
    later = NOW + dt.timedelta(days=40)
    assert social.advance(cfg, bundle, brain, {}, later)["state"] == "not_published"
    assert social.advance(cfg, bundle, brain, {}, later)["state"] == "not_published" and brain.calls == []


def test_scan_is_off_until_enabled(tmp_path):
    cfg, bundle, article = make(tmp_path, enabled=False)
    assert social.scan(cfg, FakeWriter(article)) == {"state": "disabled"}


class Response:
    def __init__(self, code, body=None, headers=None):
        self.status_code, self._body, self.headers, self.text = code, body or {}, headers or {}, json.dumps(body or {})

    def json(self):
        return self._body


def test_x_poster_signs_posts_and_reads_back():
    calls = []
    class Client:
        def post(self, url, **kw):
            calls.append(("POST", url, kw)); return Response(201, {"data": {"id": "1850"}})
        def get(self, url, **kw):
            calls.append(("GET", url, kw)); return Response(200, {"data": {"id": "1850"}})
    keys = dict.fromkeys(social.X_KEYS, "k")
    out = social.x_poster(keys, Client())("x_en", "hello", EN, "t")
    assert out == {"id": "1850", "url": "https://x.com/i/web/status/1850", "readback": True}
    assert calls[0][2]["json"] == {"text": "hello"} and calls[0][2]["headers"]["Authorization"].startswith("OAuth ")
    assert calls[1][1] == "https://api.x.com/2/tweets/1850"
    class Refused(Client):
        def post(self, url, **kw):
            return Response(403, {"detail": "forbidden"})
    with pytest.raises(social.PostRejected):
        social.x_poster(keys, Refused())("x_en", "hello", EN, "t")


def test_linkedin_poster_escapes_little_text_and_attaches_the_link():
    sent = {}
    class Client:
        def post(self, url, **kw):
            sent.update(url=url, **kw); return Response(201, headers={"x-restli-id": "urn:li:share:7"})
    token = {"access_token": "t", "person_urn": "urn:li:person:abc"}
    out = social.li_poster(token, "202609", Client())("li_en", "Beethoven (No. 4) #live", EN, "Title")
    assert out["url"] == "https://www.linkedin.com/feed/update/urn:li:share:7/" and out["readback"] is False
    assert sent["json"]["commentary"] == r"Beethoven \(No. 4\) \#live"
    assert sent["json"]["content"]["article"] == {"source": EN, "title": "Title"}
    assert sent["headers"]["LinkedIn-Version"] == "202609" and sent["json"]["author"] == "urn:li:person:abc"


def test_an_expired_linkedin_token_waits_for_consent(tmp_path, monkeypatch):
    cfg, *_ = make(tmp_path)
    token = tmp_path / "li.json"
    token.write_text(json.dumps({"access_token": "t", "person_urn": "u", "expires_at": "2026-11-01T00:00:00+00:00"}))
    monkeypatch.setattr(social, "LI_TOKEN", token)
    assert "过期" in social.posters(cfg, NOW)["li"]
    assert callable(social.posters(cfg, NOW - dt.timedelta(days=5))["li"])


def test_a_discussion_link_must_be_the_article_but_the_owner_may_retitle_it(tmp_path, monkeypatch, links):
    monkeypatch.setattr(social, "page_title", lambda url, client=None: "另一篇")
    assert social.link_problem(WECHAT, "定音鼓的位置") == "链接里的文章是《另一篇》，不是《定音鼓的位置》"
    assert social.link_problem("https://example.com/s/x", "定音鼓的位置") == "不是公众号文章链接"
    cfg, bundle, article = make(tmp_path)
    # A link found in a discussion whose page is another article is not taken.
    assert social.advance(cfg, bundle, FakeWriter(article), {}, NOW)["state"] == "waiting_for_publish"
    with pytest.raises(SystemExit, match="不是公众号文章链接"):
        social.published(cfg, bundle.name, "https://example.com/s/x")
    # The owner's own link stands even when they changed the title before publishing.
    monkeypatch.setattr(social, "page_title", lambda url, client=None: "定音鼓，换个角度")
    rec = social.published(cfg, bundle.name, WECHAT, runner=FakeWriter(article), ready={})
    assert rec["state"] == "ready_for_review" and rec["wechat_url"] == WECHAT and rec["published_title"] == "定音鼓，换个角度"


def test_publishing_records_what_the_owner_changed_and_posts_follow_the_published_text(tmp_path):
    cfg, bundle, article = make(tmp_path, learn_command="~/bin/keep-published {article} --url {wechat_url}")
    brain = FakeWriter(article)
    rec = social.advance(cfg, bundle, brain, {}, NOW)
    learn, writer = brain.calls
    assert learn[0].endswith("/bin/keep-published") and learn[1:] == [str(article), "--url", WECHAT]
    assert rec["learned"]["published"].endswith("范文 · 定音鼓的位置（发表版）.md")
    assert writer[2] == rec["learned"]["published"]  # posts are written from what was published
    assert writer[writer.index("--preview") + 1] == str(article.parent / "社媒" / f"{article.stem}.md")
    social.advance(cfg, bundle, brain, {}, NOW)
    assert len(brain.calls) == 2  # learned once


def test_learning_is_retried_and_a_proposal_reaches_the_owner_calendar(tmp_path, monkeypatch):
    from concert_master import notify
    cfg, bundle, article = make(tmp_path, learn_command="~/bin/keep-published {article} --url {wechat_url}")
    class Flaky(FakeWriter):
        failures = 1
        def __call__(self, argv, **kwargs):
            if argv[0].endswith("keep-published"):
                self.calls.append(argv)
                if Flaky.failures:
                    Flaky.failures -= 1
                    return SimpleNamespace(returncode=1, stdout='{"error": "writer failed"}\n', stderr="")
                out = {"published": str(article), "lessons": "l.md", "voice": "committed", "proposal": "/vault/草案.md", "archived": []}
                return SimpleNamespace(returncode=0, stdout=json.dumps(out) + "\n", stderr="")
            return super().__call__(argv, **kwargs)
    events = []
    monkeypatch.setattr(notify, "calendar_create", lambda cal, item: events.append(item) or "uid")
    brain = Flaky(article)
    assert social.advance(cfg, bundle, brain, {}, NOW)["learned"]["attempts"] == 1
    rec = social.advance(cfg, bundle, brain, {}, NOW)
    assert rec["learned"]["proposal"] == "/vault/草案.md" and rec["learned"]["reminder"] == "2026-11-03 09:00"
    assert events[0]["title"] == "文风修改草案等你决定" and "决定：采纳" in events[0]["body"]


def test_every_scan_applies_the_owner_decision_on_a_proposal(tmp_path):
    cfg, bundle, article = make(tmp_path, voice_command="~/bin/apply-style")
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[0].endswith("apply-style"):
            return SimpleNamespace(returncode=0, stdout='{"state": "applied"}\n', stderr="")
        return FakeWriter(article)(argv, **kwargs)
    out = social.scan(cfg, runner, {}, NOW)
    assert out["voice"] == {"state": "applied"} and calls[-1][0].endswith("/bin/apply-style")


def test_the_receipt_follows_the_latest_draft_until_the_owner_publishes(tmp_path, links):
    # The record once kept the first draft and the edit record compared the wrong article.
    cfg, bundle, article = make(tmp_path)
    links.clear()
    assert social.advance(cfg, bundle, FakeWriter(article), {}, NOW)["article"] == str(article)
    third = article.parent / "2026-10-15 第三稿.md"
    receipt = bundle / "drafts/public-receipt.json"
    write_json(receipt, {**json.loads(receipt.read_text()), "article": str(third), "title": "第三稿"})
    rec = social.advance(cfg, bundle, FakeWriter(article), {}, NOW)
    assert rec["article"] == str(third) and rec["title"] == "第三稿"
    rec = social.published(cfg, bundle.name, WECHAT, runner=FakeWriter(third), ready={})
    assert rec["article"] == str(third) and rec["preview"] == str(third.parent / "社媒" / f"{third.stem}.md")


def test_links_come_from_the_owner_in_discussions_dated_after_the_draft(env, monkeypatch):
    monkeypatch.undo()  # the real discussion reader
    cfg, archive, _ = env
    c = archive.concerts()[0]
    d = c.path("discussion"); d.mkdir(parents=True, exist_ok=True)
    (d / "2026-10-01-旧.md").write_text("# 旧\n\n## 消息 1 · 用户原文\n\n看这篇 https://mp.weixin.qq.com/s/OLD\n")
    (d / "2026-10-31-发了.md").write_text(
        "# 发了\n\n## 消息 1 · 用户原文\n\n发了：https://mp.weixin.qq.com/s/NEW\n\n"
        "## 消息 2 · ChatGPT 原文\n\n恭喜 https://mp.weixin.qq.com/s/CHAT\n")
    manifest = {"concerts": [{"id": c.id}]}
    assert social.discussion_links(cfg, manifest, "2026-10-30") == ["https://mp.weixin.qq.com/s/NEW"]
