"""GitHub as the two-way channel with ChatGPT.

ChatGPT (custom GPT action) reads archive files via GraphQL and appends each
discussion turn as a comment on the concert's discussion issue. This module creates those issues
and pulls every comment back verbatim into concerts/<year>/<id>/discussion/.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import unicodedata
import zipfile
from pathlib import Path

import requests

from .archive import Archive, Concert, now_iso, read_json, write_json
from .config import Config

API = "https://api.github.com"
TURN_MARKER = "<!-- cm-turn -->"


def gh_token() -> str:
    t = os.environ.get("CM_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if t:
        return t
    try:
        return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as e:
        raise RuntimeError("no GitHub token: set CM_GITHUB_TOKEN or log in with `gh auth login`") from e


class GitHub:
    def __init__(self, cfg: Config):
        self.repo = cfg.section("github")["repo"]
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {gh_token()}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})

    def req(self, method: str, path: str, **kw):
        r = self.s.request(method, API + path, timeout=30, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    def graphql_read(self, path: str, ref: str = "HEAD") -> str | None:
        """Read a file exactly the way the ChatGPT action does (used to verify the channel)."""
        owner, name = self.repo.split("/")
        q = ("query($owner:String!,$name:String!,$expr:String!){repository(owner:$owner,name:$name)"
             "{object(expression:$expr){... on Blob{text isTruncated}}}}")
        d = self.req("POST", "/graphql", json={"query": q, "variables": {"owner": owner, "name": name, "expr": f"{ref}:{path}"}})
        if d.get("errors"):
            raise RuntimeError(f"GraphQL error: {d['errors']}")
        obj = (d.get("data", {}).get("repository") or {}).get("object")
        return obj.get("text") if obj else None

    def read_file(self, path: str, ref: str) -> str | None:
        """File content on GitHub at `ref` (what ChatGPT's GitHub tool sees), or None if absent."""
        r = self.s.get(f"{API}/repos/{self.repo}/contents/{path}", params={"ref": ref}, timeout=30,
                       headers={"Accept": "application/vnd.github.raw+json"})
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise RuntimeError(f"GitHub read {path} -> {r.status_code}: {r.text[:200]}")
        return r.content.decode("utf-8")

    def find_issue(self, marker: str) -> int | None:
        page = 1
        while True:
            items = self.req("GET", f"/repos/{self.repo}/issues", params={"state": "all", "per_page": 100, "page": page, "labels": "concert-discussion"})
            for it in items:
                if marker in (it.get("body") or ""):
                    return it["number"]
            if len(items) < 100:
                return None
            page += 1

    def ensure_label(self) -> None:
        r = self.s.get(f"{API}/repos/{self.repo}/labels/concert-discussion", timeout=30)
        if r.status_code == 404:
            self.req("POST", f"/repos/{self.repo}/labels", json={"name": "concert-discussion", "color": "8a63d2",
                                                                    "description": "ChatGPT discussion log for one concert"})

    def comments(self, number: int) -> list[dict]:
        out, page = [], 1
        while True:
            items = self.req("GET", f"/repos/{self.repo}/issues/{number}/comments", params={"per_page": 100, "page": page})
            out += items
            if len(items) < 100:
                return out
            page += 1


def ensure_issue(gh: GitHub, c: Concert) -> int:
    st = c.status
    if st.get("discussion_issue"):
        return st["discussion_issue"]
    marker = f"<!-- concert:{c.id} -->"
    num = gh.find_issue(marker)
    if num is None:
        gh.ensure_label()
        rel = c.dir.relative_to(c.dir.parents[2]).as_posix()
        body = (f"{marker}\n讨论记录：**{c.title}**（{c.date.isoformat()}）\n\n"
                f"档案目录：`{rel}/`\n\n每条评论是一轮完整对话（用户原话 + ChatGPT 原文回复），由 ChatGPT 自动追加；"
                f"本地工作流会把全部评论原样同步到 `{rel}/discussion/chatgpt-log.md`。")
        num = gh.req("POST", f"/repos/{gh.repo}/issues", json={"title": f"讨论 · {c.date.isoformat()} · {c.title}",
                                                              "body": body, "labels": ["concert-discussion"]})["number"]
    st = c.status
    st["discussion_issue"] = num
    c.save_status(st)
    return num


def _phase(c: Concert, created_at: str, tz) -> str:
    when = dt.datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(tz)
    perf = c.data["performances"][0]
    start = dt.datetime.fromisoformat(f"{perf['date']}T{perf.get('time') or '19:30'}").replace(tzinfo=tz)
    return "演前" if when < start else "演后"


def pull_discussion(gh: GitHub, c: Concert, tz) -> int:
    num = c.status.get("discussion_issue")
    if not num:
        return 0
    comments = gh.comments(num)
    if not comments:
        return 0  # nothing said yet: do not create an empty log
    raw = [{"id": x["id"], "created_at": x["created_at"], "updated_at": x["updated_at"], "author": x["user"]["login"],
            "url": x["html_url"], "body": x["body"]} for x in comments]
    write_json(c.path("discussion", "comments.json"), raw)
    lines = [f"# 讨论全文 · {c.title}（{c.date.isoformat()}）", "",
             f"> 来源：GitHub issue #{num} 的全部评论，原样保存，按时间排序。最后同步：{now_iso()}", ""]
    for x in raw:
        lines += [f"---", f"<!-- comment {x['id']} -->",
                  f"## {_phase(c, x['created_at'], tz)} · {x['created_at']} · {x['author']}", "", x["body"].replace(TURN_MARKER, "").strip(), ""]
    p = c.path("discussion", "chatgpt-log.md")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    return len(raw)


# ---- ChatGPT data export (verbatim fallback / completeness check) -------------
def _export_conversations(path: Path) -> list[dict]:
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("conversations.json"))
    return json.loads(path.read_text())


def _linear_messages(conv: dict) -> list[tuple[str, str, float | None]]:
    mapping, node = conv.get("mapping", {}), conv.get("current_node")
    chain = []
    while node:
        n = mapping.get(node, {})
        m = n.get("message")
        if m and m.get("author", {}).get("role") in ("user", "assistant"):
            parts = [p for p in (m.get("content", {}).get("parts") or []) if isinstance(p, str)]
            text = "\n".join(parts).strip()
            if text:
                chain.append((m["author"]["role"], text, m.get("create_time")))
        node = n.get("parent")
    return list(reversed(chain))


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s)


def key_terms(c: Concert) -> list[str]:
    d = c.data
    terms = []
    for w in d.get("program", []):
        terms += _norm(w.get("composer", "")).split()[-1:]
        terms += [t for t in _norm(w.get("work", "")).split() if len(t) > 4 and t not in {"concerto", "symphony", "major", "minor", "suite"}][:3]
    for a in d.get("artists", []):
        parts = _norm(a.get("name", "")).split()
        if parts:
            terms.append(parts[-1])
    talk = d.get("pre_concert_talk") or {}
    if talk.get("speaker"):
        terms.append(_norm(talk["speaker"]).split()[-1])
    return [t for t in dict.fromkeys(terms) if t and len(t) > 2]


def _about_concert(c: Concert, conv: dict, blob: str) -> bool:
    """Conversation started within 45 days before / 30 days after the concert and names >= 2 of its key terms."""
    ts = conv.get("create_time")
    if ts:
        day = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date()
        if not -45 <= (day - c.date).days <= 30:
            return False
    return sum(t in blob for t in key_terms(c)) >= 2


def import_export(archive: Archive, path: Path, concert_id: str | None = None, title_filter: str | None = None) -> list[str]:
    """Save matching ChatGPT conversations verbatim into discussion/export-<id>.md."""
    written = []
    concerts = [archive.get(concert_id)] if concert_id else archive.concerts()
    for conv in _export_conversations(path):
        title = conv.get("title") or ""
        if title_filter and title_filter.lower() not in title.lower():
            continue
        msgs = _linear_messages(conv)
        blob = (title + "\n" + "\n".join(t for _, t, _ in msgs)).lower()
        if concert_id and not title_filter:
            # A named concert still needs evidence the conversation is about it: never import the whole history.
            hits = [c for c in concerts if _about_concert(c, conv, blob)]
        else:
            hits = [c for c in concerts if (concert_id and title_filter) or c.id in blob or c.title.lower() in blob]
        if len(hits) != 1:
            continue
        c = hits[0]
        lines = [f"# ChatGPT 导出对话 · {title}", "", f"> 来源：ChatGPT 数据导出 conversation {conv.get('id')}，原样保存。", ""]
        for role, text, ts in msgs:
            when = dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat() if ts else ""
            lines += ["---", f"## {'用户' if role == 'user' else 'ChatGPT'} · {when}", "", text, ""]
        p = c.path("discussion", f"export-{re.sub(r'[^a-zA-Z0-9-]', '', conv.get('id', 'conv'))[:40]}.md")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n")
        written.append(str(p))
    return written


__all__ = ["GitHub", "ensure_issue", "pull_discussion", "import_export", "read_json"]
