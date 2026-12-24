"""Generate the navigation layer: concerts/INDEX.md, concerts/<year>/README.md,
concerts/<year>/<id>/README.md and concerts/index.json (machine-readable, also for the frontend).
Each page is English and links to a Chinese copy next to it (INDEX.zh-CN.md, README.zh-CN.md)."""
from __future__ import annotations

import re
import unicodedata

from . import partial_review

from .archive import Archive, Concert, STAGES, read_json, write_json

STATE_ICON = {"done": "✅", "partial": "🟡", "failed": "❌", "stale": "🔄", "pending": "⏳", "skipped": "➖"}
FILES = ["research.md", "listening-guide.md", "recordings.json", "playlist.json",
         "discussion/chatgpt-log.md"]


def _work_key(value: object) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value)).casefold(), flags=re.UNICODE)


def _prelistening_playlist(c: Concert, playlist: dict) -> dict | None:
    """Public, human-confirmed pre-listening plan; never a verified playlist."""
    plan = read_json(c.path("listening-plan.json"), {})
    pid = plan.get("playlist_id")
    if (c.data.get("program") or playlist.get("verified") is True
            or not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9]{22}", pid)
            or plan.get("url") != f"https://open.spotify.com/playlist/{pid}"
            or not isinstance(plan.get("name"), str) or not plan["name"].strip()
            or plan.get("source") != "selected_by_you" or plan.get("official_programme") != "not_announced"
            or plan.get("api_verified") is not False or plan.get("items_readback") != "not_requested_for_prelistening"
            or not all(plan.get(name) is value for name, value in (
                ("repertoire_confirmed_by_you", True), ("order_confirmed_by_you", True),
                ("order_matches_25th_budokan", True), ("recording_is_budokan_live", False),
                ("recording_versions_may_differ", True)))):
        return None
    return {"url": f"https://open.spotify.com/playlist/{pid}", "name": plan["name"], "verified": False,
            "items_state": "not_requested_for_prelistening", "reference_only": True,
            "label": "human_confirmed_prelistening"}


def _prelistening_pending(c: Concert, playlist: dict) -> dict | None:
    """A human-confirmed plan whose link metadata cannot yet be safely shown."""
    diagnostic = read_json(c.path("reference-discovery.json"), {})
    if (c.data.get("program") or playlist.get("verified") is True
            or not isinstance(diagnostic.get("human_confirmation_record"), str)
            or not diagnostic["human_confirmation_record"].strip()
            or diagnostic.get("status") not in ("blocked", "deferred")):
        return None
    return {"label": "human_confirmed_prelistening_pending"}


def _summary(c: Concert, archive: Archive | None = None) -> dict:
    d, st = c.data, c.status
    pl = read_json(c.path("playlist.json"), {})
    linked = read_json(c.path("user-linked-playlist.json"), {}) or {}
    linked_id = linked.get("id")
    user_linked = ({"url": linked["url"], "source": "user_provided", "verified": False,
                    # [{"zh": ..., "en": ...}]: what the owner's playlist is known to lack.
                    **({"missing": linked["missing"]} if linked.get("missing") else {})}
                   if isinstance(linked_id, str) and re.fullmatch(r"[A-Za-z0-9]{22}", linked_id)
                   and linked.get("url") == f"https://open.spotify.com/playlist/{linked_id}"
                   and linked.get("source") == "user_provided" and linked.get("verified") is False
                   and linked.get("items_readback") == "not_requested" else None)
    prelistening = _prelistening_playlist(c, pl)
    prelistening_pending = None if prelistening else _prelistening_pending(c, pl)
    reviews = partial_review.public(c)
    if prelistening:
        for name in ("recordings", "spotify", "research", "guide"):
            if reviews.get(name, {}).get("state") in ("awaiting_human", "programme_pending"):
                reviews[name]["reason"] = "programme_pending"
    from . import discussions
    from .writing_lifecycle import fingerprint
    merged = discussions.merge(c)
    progress = st.get("article_workflow") or {}
    if progress.get("input_fingerprint") != fingerprint(c):
        progress = {}
    safe_progress = {key: progress[key] for key in ("request_id", "state", "selected_count") if key in progress}
    safe_history = [{key: item[key] for key in ("request_id", "state", "selected_count") if key in item}
                    for item in (st.get("article_workflow_history") or [])[-5:] if isinstance(item, dict)]
    writing_sources = {"research": "available" if c.path("research.md").is_file() or c.path("research.en.md").is_file() else "missing",
                       "discussion": "available_timing_unknown" if discussions.sources(c, include_linked=True) else "missing"}
    dates = [src.path.name[:10] for src in merged["sources"] if src.path.name[:10].count("-") == 2]
    from . import articles
    linked_articles = articles.for_concert(archive, c) if archive else []
    public_missing = list(pl.get("missing_works") or [])
    if pl.get("api_snapshot_pending"):
        confirmed = {_work_key(work) for work in pl.get("human_confirmed_works") or []}
        public_missing = [work for work in public_missing if _work_key(work) not in confirmed]
    public_playlist = {k: pl.get(k) for k in ("name", "url", "verified", "api_snapshot_pending")} if pl else None
    if public_playlist is not None:
        public_playlist["missing_works"] = public_missing
        public_playlist["unavailable_works"] = list(pl.get("unavailable_works") or [])
        # Composer and programme position, so a gap names the piece and sits next to it.
        specs = {w.get("spec", {}).get("work"): w for w in (read_json(c.path("recordings.json"), {}) or {}).get("works", [])}
        reasons = pl.get("unavailable_reasons") or {}
        def located(works):
            return [{"work": work, "composer": (specs.get(work) or {}).get("spec", {}).get("composer"),
                     "position": (specs[work]["order"] - 1) if isinstance((specs.get(work) or {}).get("order"), int) else None,
                     **({"reason": reasons[work]} if work in reasons else {})}
                    for work in works]
        public_playlist["missing_items"] = located(public_missing)
        public_playlist["unavailable_items"] = located(public_playlist["unavailable_works"])
        recheck = st.get("missing_recheck") or {}
        if recheck.get("state") == "completed":
            completed = {name for name, row in (recheck.get("works") or {}).items()
                         if row.get("state") == "completed"}
            public_playlist["missing_works_rechecked"] = [work for work in public_missing if work in completed]
            public_playlist["missing_works_rechecked_indexes"] = [index for index, work in enumerate(public_missing)
                                                                    if work in completed]
    # Without a playlist of our own to carry the gap, name the works no recording was found for.
    recording_gaps = [] if pl else [
        {"composer": w.get("spec", {}).get("composer"), "work": w.get("spec", {}).get("work"),
         # Not on Spotify but playable elsewhere: {"url": ..., "name": ...}.
         **({"listen_elsewhere": w["listen_elsewhere"]} if w.get("listen_elsewhere") else {})}
        for w in (read_json(c.path("recordings.json"), {}) or {}).get("works", []) if not w.get("chosen")]
    return {
        "id": c.id, "path": c.dir.relative_to(c.dir.parents[2]).as_posix(), "date": c.date.isoformat(),
        "time": d["performances"][0].get("time"), "venue": d["performances"][0].get("venue"),
        "title": c.title, "title_zh": d.get("title_zh"), "series": d.get("series"),
        "series_zh": (archive.cfg.section("orchestra").get("series_zh") or {}).get(d.get("series") or "") if archive else None, "url": d.get("url"),
        "venue_zh": d["performances"][0].get("venue_zh"),
        "program_items": [{k: w.get(k) for k in ("composer", "composer_zh", "work", "work_zh", "orchestrator_or_arranger")} for w in d.get("program", [])],
        "artist_items": [{k: a.get(k) for k in ("name", "name_zh", "role", "role_zh")} for a in d.get("artists", [])],
        "program": [f"{w['composer']} — {w['work']}" + (f" (orch. {w['orchestrator_or_arranger']})" if w.get("orchestrator_or_arranger") else "") for w in d.get("program", [])],
        "artists": [f"{a['name']} ({a.get('role')})" for a in d.get("artists", [])],
        "pre_concert_talk": d.get("pre_concert_talk"),
        # Archive page: the listener's own words after the concert (unless kept private), and the article if any.
        "reaction_quote": None if d.get("reaction_quote_private") else d.get("reaction_quote"), "article_url": d.get("article_url"),
        "articles": linked_articles,
        "playlist": public_playlist,
        "user_linked_playlist": user_linked,
        "recording_gaps": recording_gaps,
        "prelistening_playlist": prelistening,
        "prelistening_pending": prelistening_pending,
        "partial_reviews": reviews,
        "writing_progress": safe_progress, "writing_history": safe_history, "writing_sources": writing_sources,
        "discussion_issue": st.get("discussion_issue"),
        "discussion_archive": {"files": len(merged["sources"]), "user": merged["counts"]["user"],
                               "assistant": merged["counts"]["assistant"], "last_date": max(dates, default=None)},
        "stages": {s: st["stages"].get(s, {}).get("state", "pending") for s in STAGES},
        "files": [f for f in FILES if c.path(f).exists()]
                 + [f"discussion/{p.name}" for p in sorted(c.path("discussion").glob("*.md"))
                    if p.name != "chatgpt-log.md"] if c.path("discussion").exists() else
                 [f for f in FILES if c.path(f).exists()],
    }


def concert_readme_zh(c: Concert, s: dict) -> str:
    lines = [f"# {s['date']} · {s['title']}", "", "[English](README.md) · 中文", "",
             f"- 系列：{s['series']}", f"- 时间地点：{s['date']} {s['time'] or ''} · {s['venue'] or ''}",
             f"- 官网：{s['url']}"]
    if s["pre_concert_talk"]:
        t = s["pre_concert_talk"]
        lines.append(f"- 演前讲座：{' · '.join(t[k] for k in ('speaker', 'time', 'venue') if t.get(k))}")
    lines += ["", "## 节目（按演出顺序）", *[f"{i}. {p}" for i, p in enumerate(s["program"], 1)],
              "", "## 演出者", *[f"- {a}" for a in s["artists"]], ""]
    if s["playlist"]:
        p = s["playlist"]
        lines += ["## Spotify 歌单", f"[{p['name']}]({p['url']}) · 回读核验：{'通过' if p['verified'] else '未通过'}"
                  + (f" · 缺：{p['missing_works']}" if p.get("missing_works") else ""), ""]
    lines += ["## 档案文件"]
    names = {"research.md": "研究资料", "listening-guide.md": "聆听指南（对应所选录音）", "recordings.json": "录音选择与依据",
             "playlist.json": "歌单核验记录", "discussion/chatgpt-log.md": "ChatGPT 讨论全文"}
    lines += [f"- [{names.get(f, '讨论原文 · ' + f.split('/')[-1])}]({f})" for f in s["files"]]
    additions = sorted(c.dir.glob("article-research-*.md"))
    if additions:
        lines += ["", "## 写作研究补充（私有续聊）", *[f"- [{p.name}]({p.name})" for p in additions]]
    lines += ["", "讨论写回：在 `discussion/` 新建 `YYYY-MM-DD-主题.md`，按“## 消息 N · 用户原文 / ChatGPT 原文”逐条保存双方原文；"
              "不改写、不覆盖已有文件（约定见 chatgpt/SETUP.md）。"]
    if s["discussion_issue"]:
        lines += [f"（可选旧通道：GitHub issue #{s['discussion_issue']}）"]
    lines += ["", "## 流程状态", " ".join(f"{k}{STATE_ICON.get(v, v)}" for k, v in s["stages"].items()), ""]
    return "\n".join(lines)


def concert_readme(c: Concert, s: dict) -> str:
    lines = [f"# {s['date']} · {s['title']}", "", "English · [中文](README.zh-CN.md)", "",
             f"- Series: {s['series']}", f"- When and where: {s['date']} {s['time'] or ''} · {s['venue'] or ''}",
             f"- Orchestra page: {s['url']}"]
    if s["pre_concert_talk"]:
        t = s["pre_concert_talk"]
        lines.append(f"- Pre-concert talk: {' · '.join(t[k] for k in ('speaker', 'time', 'venue') if t.get(k))}")
    lines += ["", "## Programme (in performance order)", *[f"{i}. {p}" for i, p in enumerate(s["program"], 1)],
              "", "## Artists", *[f"- {a}" for a in s["artists"]], ""]
    if s["playlist"]:
        p = s["playlist"]
        missing = p.get("missing_works")
        lines += ["## Spotify playlist", f"[{p['name']}]({p['url']}) · {'checked track by track' if p['verified'] else 'not fully checked'}"
                  + (f" · missing: {'; '.join(missing)}" if missing else ""), ""]
    names = {"research.md": "Research notes", "listening-guide.md": "Listening guide (for the chosen recordings)",
             "recordings.json": "Recordings compared (data)", "playlist.json": "Playlist check record (data)",
             "discussion/chatgpt-log.md": "ChatGPT discussion"}
    lines += ["## Files"]
    for f in s["files"]:
        label, english = names.get(f, "Discussion · " + f.split("/")[-1]), f.removesuffix(".md") + ".en.md"
        if f in ("research.md", "listening-guide.md"):
            translated = c.path(english).is_file()
            lines.append(f"- [{label}]({english if translated else f})" + ("" if translated else " (in Chinese)"))
            if f == "listening-guide.md" and c.path("selection.en.md").is_file():
                lines.append("- [Why these recordings](selection.en.md)")
        else:
            lines.append(f"- [{label}]({f})")
    additions = sorted(c.dir.glob("article-research-*.md"))
    if additions:
        lines += ["", "## Extra research for writing (private)", *[f"- [{p.name}]({p.name})" for p in additions]]
    lines += ["", "To save a discussion, add a new `YYYY-MM-DD-topic.md` under `discussion/` with both sides word for word. "
              "Never edit or overwrite an existing file (see chatgpt/SETUP.md)."]
    if s["discussion_issue"]:
        lines += [f"(Optional older channel: GitHub issue #{s['discussion_issue']})"]
    lines += ["", "## Progress", " ".join(f"{k}{STATE_ICON.get(v, v)}" for k, v in s["stages"].items()), ""]
    return "\n".join(lines)


YEAR_TEXT = {
    "en": ("{y} season", "English · [中文](README.zh-CN.md)",
           "| Date | Concert | Series | Playlist | Discussion | Progress (programme · recordings · playlist · research · guide · discussion) |", "Playlist", "README.md"),
    "zh": ("{y} 乐季", "[English](README.md) · 中文",
           "| 日期 | 音乐会 | 系列 | 歌单 | 讨论 | 状态（官网·录音·歌单·资料·指南·讨论） |", "歌单", "README.zh-CN.md"),
}
INDEX_TEXT = {
    "en": (["# {short} concerts", "", "English · [中文](INDEX.zh-CN.md)", "",
            "Pick a year, then a concert. Each concert folder has a README with the facts and links, plus research notes, a listening guide,",
            "the recordings compared and the playlist record. Files ending in `.en.md` are English; the same name without `.en` is Chinese.",
            "Machine-readable version: [index.json](index.json).", ""], "README.md", "INDEX.md"),
    "zh": (["# {short} 音乐会总索引", "", "[English](INDEX.md) · 中文", "",
            "组织方式：总索引 → 年份 → 每场独立档案。每场目录含 README（事实与文件导航）、research.md、",
            "listening-guide.md、recordings.json、playlist.json、discussion/（双方讨论全文）。",
            "机器可读版本：[index.json](index.json)。", ""], "README.zh-CN.md", "INDEX.zh-CN.md"),
}


def build(archive: Archive) -> None:
    all_s = []
    for c in archive.concerts():
        s = _summary(c, archive)
        all_s.append(s)
        c.path("README.md").write_text(concert_readme(c, s))
        c.path("README.zh-CN.md").write_text(concert_readme_zh(c, s))
    from . import articles
    write_json(archive.root / "index.json", {"concerts": all_s, "articles": articles.published(archive)})
    years = sorted({s["date"][:4] for s in all_s})
    for y in years:
        rows = [s for s in all_s if s["date"].startswith(y)]
        for title, switch, header, playlist, page in YEAR_TEXT.values():
            lines = [f"# {title.format(y=y)}", "", switch, "", header, "|---|---|---|---|---|---|"]
            for s in rows:
                pl = f"[{playlist}]({s['playlist']['url']})" if s["playlist"] else "—"
                iss = f"#{s['discussion_issue']}" if s["discussion_issue"] else "—"
                st = "".join(STATE_ICON.get(v, "?") for v in s["stages"].values())
                lines.append(f"| {s['date']} | [{s['title']}]({s['id']}/{page}) | {s['series']} | {pl} | {iss} | {st} |")
            (archive.root / y / page).write_text("\n".join(lines) + "\n")
    for intro, page, name in INDEX_TEXT.values():
        idx = [line.replace("{short}", archive.cfg.orchestra["short_name"]) for line in intro]
        for y in years:
            idx.append(f"## [{y}]({y}/{page})")
            idx += [f"- {s['date']} · [{s['title']}]({s['path'].split('/', 1)[1]}/{page}) · {s['series']}" for s in all_s if s["date"].startswith(y)]
            idx.append("")
        (archive.root / name).write_text("\n".join(idx))
