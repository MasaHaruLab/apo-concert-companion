"""Discussion sources for one concert, merged without double counting.

Convention (concerts/<year>/<id>/discussion/):
  <YYYY-MM-DD>-<topic>.md   written directly by ChatGPT through its GitHub tool (primary channel).
                            Originals: the program never edits, renames or overwrites them.
                            Messages are marked "## 消息 N · 用户原文" / "## 消息 N · ChatGPT 原文".
  chatgpt-log.md            generated from the optional per-concert discussion issue (comments).
  export-*.md               generated from a ChatGPT data export (`cm discussion import`).
  comments.json             raw issue comments (not a discussion text).

merge() reads every source in order, parses messages with their speaker, and keeps the first copy of any
message that appears in several sources (e.g. a direct file and the issue log), so each part of the
discussion is counted once. Files without recognisable message markers are kept whole, never dropped.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .archive import Concert

GENERATED = {"chatgpt-log.md", "README.md"}
USER_WORDS = ("用户", "user")
ASSISTANT_WORDS = ("chatgpt", "assistant", "gpt", "助手")

# "## 消息 3 · 用户原文（…）", "## 用户 · 2026-…" (export), "**用户**：" / "**ChatGPT（上一轮回复）**：" (issue turns)
HEADING = re.compile(r"^##\s*(?:消息\s*\d+\s*[·・:：-]\s*)?(?P<who>[^\n·・]+?)(?:原文)?(?:\s*[（(].*?[)）])?\s*(?:[·・].*)?$", re.M)
BOLD_TURN = re.compile(r"^\*\*(?P<who>用户|ChatGPT)[^*]*\*\*[：:]\s*$", re.M)


@dataclass
class Message:
    role: str            # "user" | "assistant" | "unknown"
    text: str
    source: str          # repo-relative path of the file it came from
    label: str = ""      # heading as written

    @property
    def key(self) -> str:
        norm = re.sub(r"\s+", "", self.text)
        return hashlib.sha256(f"{self.role}|{norm}".encode()).hexdigest()


@dataclass
class Source:
    path: Path
    kind: str            # "direct" | "issue" | "export"
    messages: list[Message] = field(default_factory=list)
    unparsed: str | None = None
    preamble: str = ""   # archive note before the first message (scope, attachments...), kept with the source


def _role(who: str) -> str | None:
    w = who.strip().lower()
    if any(x in w for x in ASSISTANT_WORDS):
        return "assistant"
    if any(x in w for x in USER_WORDS):
        return "user"
    return None


def _strip_separator(body: str) -> str:
    body = body.strip("\n")
    lines = body.rstrip().splitlines()
    # Drop trailing archive scaffolding (separators, issue-comment headers) that precede the next message.
    scaffold = re.compile(r"^(---|<!-- cm-turn -->|<!-- comment \d+ -->|##\s*(演前|演后)\s*·.*|)$")
    while lines and scaffold.match(lines[-1].strip()):
        lines.pop()
    return "\n".join(lines).strip()


def parse_messages(text: str, source: str) -> list[Message]:
    """Split on speaker headings only; headings and '---' inside a message body stay part of it."""
    marks = []
    for m in HEADING.finditer(text):
        role = _role(m.group("who"))
        if role and re.match(r"^##\s*(消息\s*\d+|用户|ChatGPT|User|Assistant)", m.group(0), re.I):
            marks.append((m.start(), m.end(), role, m.group(0).lstrip("# ").strip()))
    for m in BOLD_TURN.finditer(text):
        marks.append((m.start(), m.end(), _role(m.group("who")), m.group(0).strip("*：: ")))
    marks.sort()
    out = []
    for i, (start, end, role, label) in enumerate(marks):
        stop = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        body = _strip_separator(text[end:stop])
        if body and body not in ("（对话开始）", "(对话开始)"):
            out.append(Message(role=role, text=body, source=source, label=label))
    return out


def _own_sources(c: Concert) -> list[Source]:
    d = c.path("discussion")
    if not d.exists():
        return []
    root = c.dir.parents[2]
    out = []
    for p in sorted(d.glob("*.md")):
        kind = "issue" if p.name == "chatgpt-log.md" else "export" if p.name.startswith("export-") else "direct"
        if p.name in GENERATED and kind != "issue":
            continue
        rel = p.relative_to(root).as_posix()
        text = p.read_text()
        msgs = parse_messages(text, rel)
        if kind == "issue" and not msgs:
            continue  # generated log with no turns carries no discussion
        pre = ""
        if msgs:
            first = text.find(msgs[0].label) if msgs[0].label else -1
            head = text[: text.rfind("\n", 0, first) if first > 0 else 0]
            pre = _strip_separator("\n".join(ln for ln in head.splitlines() if not ln.startswith("# ")))
        out.append(Source(path=p, kind=kind, messages=msgs, unparsed=None if msgs else text, preamble=pre))
    # Originals first (direct files, then exports), the generated issue log last: duplicates resolve to the original.
    order = {"direct": 0, "export": 1, "issue": 2}
    return sorted(out, key=lambda s: (order[s.kind], s.path.name))


def sources(c: Concert, *, include_linked: bool = False) -> list[Source]:
    """Include explicitly linked originals only for writing material collection."""
    own = _own_sources(c)
    if not include_linked:
        return own
    root = c.dir.parents[2]
    archive = root / "concerts"
    linked = []
    turn = re.compile(r"^(?:##\s*(?:消息\s*\d+|用户|ChatGPT|User|Assistant)|\*\*(?:用户|ChatGPT))", re.M | re.I)
    id_pattern = re.compile(r"\b\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*\b")
    for path in sorted(archive.glob("*/*/discussion/*.md")):
        if path.parent == c.path("discussion") or path.name in GENERATED:
            continue
        text = path.read_text()
        first = turn.search(text)
        if first:
            preamble = text[:first.start()]
        else:
            section = re.search(r"^##\s", text, re.M)
            preamble = text[:section.start()] if section else "\n".join(text.splitlines()[:20])
        lines = re.findall(r"^关联场次[：:]\s*(.*)$", preamble, re.M)
        if not any(c.id in id_pattern.findall(line) for line in lines):
            continue
        rel = path.relative_to(root).as_posix()
        messages = parse_messages(text, rel)
        linked.append(Source(path=path, kind="direct", messages=messages,
                             unparsed=None if messages else text, preamble=preamble.strip()))
    return own + linked


def merge(c: Concert, *, include_linked: bool = False) -> dict:
    seen: dict[str, str] = {}
    kept: list[Message] = []
    whole: list[Source] = []
    dupes = []
    srcs = sources(c, include_linked=include_linked)
    for s in srcs:
        if s.unparsed is not None:
            h = hashlib.sha256(re.sub(r"\s+", "", s.unparsed).encode()).hexdigest()
            if h in seen:
                dupes.append({"source": s.path.name, "duplicate_of": seen[h]})
            else:
                seen[h] = s.path.name
                whole.append(s)
            continue
        for m in s.messages:
            if m.key in seen:
                dupes.append({"source": m.source, "label": m.label, "duplicate_of": seen[m.key]})
                continue
            seen[m.key] = m.source
            kept.append(m)
    counts = {"user": sum(m.role == "user" for m in kept), "assistant": sum(m.role == "assistant" for m in kept)}
    return {"sources": srcs, "messages": kept, "whole_files": whole, "duplicates": dupes, "counts": counts}


def render(c: Concert, merged: dict) -> str:
    """Single discussion document for the writing bundle: every message once, verbatim, with its source."""
    lines = [f"# 讨论全文 · {c.title}（{c.date.isoformat()}）", "",
             "> 由档案 discussion/ 下全部来源合并：每条消息原文保留、只出现一次，并注明来源文件。"
             f" 用户 {merged['counts']['user']} 条，ChatGPT {merged['counts']['assistant']} 条；"
             f"跳过重复 {len(merged['duplicates'])} 条。", ""]
    current = None
    notes = {s.path.relative_to(c.dir.parents[2]).as_posix(): s.preamble for s in merged["sources"]}
    for i, m in enumerate(merged["messages"], 1):
        if m.source != current:
            lines += ["", f"<!-- source: {m.source} -->", f"## 来源：`{m.source}`", ""]
            if notes.get(m.source):
                lines += ["> 归档说明（原文件开头，非对话内容）：", *[f"> {ln}" if ln else ">" for ln in notes[m.source].splitlines()], ""]
            current = m.source
        who = {"user": "用户", "assistant": "ChatGPT"}.get(m.role, "未标明")
        lines += [f"### {i}. {who}（{m.label}）", "", m.text, ""]
    for s in merged["whole_files"]:
        rel = s.path.relative_to(c.dir.parents[2]).as_posix()
        lines += ["", f"<!-- source: {rel} (no message markers, kept whole) -->", f"## 来源：`{rel}`（未分条，整篇保留）", "",
                  s.unparsed.strip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def summary(c: Concert) -> list[dict]:
    rows = []
    for s in sources(c):
        rows.append({"file": s.path.name, "kind": s.kind,
                     "user": sum(m.role == "user" for m in s.messages),
                     "assistant": sum(m.role == "assistant" for m in s.messages),
                     "unparsed": s.unparsed is not None})
    return rows
