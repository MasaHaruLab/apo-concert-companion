"""Hand a concert's material to the owner's article workflow and check what comes back.

Concert-master supplies the material and the brief for a concert article; the
writer command configured in ``[writing]`` writes it, and the publish command delivers
the draft.  Between
writing and publishing, the article is checked against the owner's
requirements for concert articles; one rewrite is asked for with the problems named.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from . import discussions
from .archive import Archive, now_iso, read_json, write_json
from .config import Config
from .handoff import writing_discussion

RECEIPT = "public-receipt.json"
RESULT = re.compile(r"^\{.*\}$")

# The owner's requirements for concert articles; adapt them to your own.
BRIEF = """## 写作要求（音乐会文章）

- 读者是爱乐者。用你的声音写：书面语，第一人称；不用口语颗粒和俚语，全文感叹号最多一个。
- 只写中文，不出现整句英文；英文资料读懂后用中文写。
- 人名第一次出现写英文名，后面括号注中文名，如 Clara Schumann（克拉拉·舒曼）；之后再提到只用英文名。作品名照常用中文。
- 年份和数字用半角阿拉伯数字，如 1805—1806 年；不用全角数字（１８０５）或中文数字。
- 一场音乐会只写这一篇。下面「完整曲目」里的每一首都要写到：作品的来历与结构、听什么（芭蕾、交响诗要讲情节），以及当晚的演绎和你的听感。
- 把研究与聆听指南、你的听感和复盘揉成一篇连贯的文章，按音乐会本身来组织（按曲目，或按一条贯穿整场的线索），不按你获得资料的经过来组织。
- 「你的听感」一节是你亲历的事实，只能用这些事实，不编；转述成书面语，不照抄聊天里的原句和语气。
- 史实与评价只用这里列出的研究资料，写明是谁的判断；不引用维基百科。
"""
FULL_WIDTH_DIGIT = re.compile(r"[０-９]")
ENGLISH_SENTENCE = re.compile(r"(?:[A-Za-z][A-Za-z'’-]*[ ,;:]+){6,}[A-Za-z]")


def _owner_words(c, merged: dict) -> list[tuple[str, str]]:
    """The owner's own turns, verbatim, from the same sources the writing view keeps."""
    _, excluded = writing_discussion(c, merged)
    skipped = {row["source"] for row in excluded}
    return [(Path(m.source).name, m.text.strip()) for m in merged["messages"]
            if m.role == "user" and Path(m.source).name not in skipped and m.text.strip()]


def _names(work: dict) -> list[str]:
    zh = re.findall(r"《([^》]+)》", work.get("work_zh") or "")
    return [n for n in [work.get("composer_zh"), work.get("composer"), work.get("work"), *zh] if n]


def write(cfg: Config, archive: Archive, bundle: str, manifest: dict, today: dt.date | None = None) -> Path:
    today = today or dt.datetime.now(cfg.tz).date()
    root = Path(bundle)
    sources = root / manifest.get("source_root", "sources")
    rows = manifest["concerts"]
    recaps = Path(os.path.expanduser(cfg.section("writing").get("recap_dir") or "daily-recaps"))
    lines = ["# 音乐会文章交接单 · " + " / ".join(f"{row['date']} {row['title']}" for row in rows), "",
             "按本单的写作要求写。本单之外不要找材料。", "", BRIEF]
    exemplars = []
    for item in cfg.section("writing").get("exemplars") or []:
        path = Path(os.path.expanduser(item))
        # A folder stands for its top level: the newest published versions (rules live elsewhere).
        # Raw edit records (改稿记录/), drained material (归档/) and proposals (草案) are not references.
        exemplars += [f for f in sorted(path.glob("*.md")) if "草案" not in f.name] if path.is_dir() else [path]
    if exemplars:
        lines += ["## 文风参照（你自己写过、你认可的音乐文章，以及对照分析；学它们组织材料、推进叙述、"
                  "把知识和亲历交织的方式，不搬内容、不套句子）", ""]
        lines += [f"- {p}" if p.is_file() else f"- （找不到：{p}）" for p in exemplars]
        lines.append("")
    lines += ["## 完整曲目", ""]
    concerts = [archive.get(row["id"]) for row in rows]
    for row, c in zip(rows, concerts):
        phase = "演前（演出尚未举行）" if dt.date.fromisoformat(row["date"]) >= today else "演后"
        lines.append(f"### {row['date']} · {c.data.get('title_zh') or row['title']}（{phase}）")
        lines += [f"- {w.get('composer_zh') or w.get('composer')}（{w.get('composer')}）：{w.get('work_zh') or w.get('work')}（{w.get('work')}）"
                  for w in c.data.get("program", [])]
        lines += [f"- {a.get('role_zh') or a.get('role') or '演出'}：{a.get('name_zh') or a.get('name')}（{a.get('name')}）"
                  for a in c.data.get("artists", [])]
        lines.append("")
    lines += ["## 你的听感（你亲历的事实，只能用这些；转述成书面语，不照抄原句和语气）", ""]
    seen = set()
    for row, c in zip(rows, concerts):
        words = [(name, text) for name, text in _owner_words(c, discussions.merge(c, include_linked=True))
                 if (name, text) not in seen]
        seen.update(words)
        lines += [f"### {row['date']}", ""]
        if not words:
            lines += ["（这一场还没有你的听感记录。）", ""]
        for name, text in words:
            lines += [f"[{name[:10]}]", text, ""]
    lines += ["## 当天与第二天的复盘（只取与这场音乐会有关的部分）", ""]
    for row in rows:
        day = dt.date.fromisoformat(row["date"])
        for d in (day, day + dt.timedelta(days=1)):
            path = recaps / f"{d.isoformat()} 复盘.md"
            lines.append(f"- {path}" if path.is_file() else f"- （{d.isoformat()} 没有复盘）")
    lines += ["", "## 资料（中文版优先；英文原稿只在缺中文时读；写明观点出自谁）", ""]
    labels = {"research.md": "研究资料", "listening-guide.md": "聆听指南与选版", "article-research-supplement.md": "研究补充",
              "research.en.md": "研究资料（英文原稿）", "listening-guide.en.md": "聆听指南（英文原稿）",
              "article-research-supplement.en.md": "研究补充（英文原稿）"}
    for row, c in zip(rows, concerts):
        lines.append(f"### {row['date']}")
        files = row.get("files", {})
        for name, label in labels.items():
            if name in files and not (name.endswith(".en.md") and name.replace(".en.md", ".md") in files):
                lines.append(f"- {label}：{sources / 'concerts' / row['id'] / name}")
        lines.append(f"- 讨论全文（只用来理解你的听感；里面另一方的解释不是你的经历，这段交流本身不写进文章）："
                     f"{sources / 'concerts' / row['id'] / 'discussion-writing.md'}")
        lines.append("")
    path = root / "public-handoff.md"
    path.write_text("\n".join(lines).rstrip() + "\n")
    return path


def article_problems(text: str, programme: list[dict]) -> list[str]:
    """The owner's concert-article requirements that can be checked mechanically."""
    problems = []
    english = [m.group(0) for line in text.splitlines() if "http" not in line for m in ENGLISH_SENTENCE.finditer(line)]
    if english:
        problems.append(f"有整句英文（如「{english[0][:60]}」）：改成中文，只保留名字")
    if FULL_WIDTH_DIGIT.search(text):
        problems.append("用了全角数字（如１８０５）：改成半角 1805")
    bangs = text.count("！") + text.count("!")
    if bangs > 1:
        problems.append(f"感叹号有 {bangs} 个：最多一个")
    for work in programme:
        if not any(name in text for name in _names(work)):
            problems.append(f"没写到 {work.get('composer_zh') or work.get('composer')}《{work.get('work_zh') or work.get('work')}》")
    return problems


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _call(template: str, values: dict, runner, timeout: int) -> tuple[int, dict]:
    argv = [os.path.expanduser(part) for part in shlex.split(template)]
    for key, value in values.items():
        argv = [part.replace("{" + key + "}", str(value)) for part in argv]
    done = runner(argv, capture_output=True, text=True, timeout=timeout)
    lines = [line.strip() for line in (done.stdout or "").splitlines() if RESULT.match(line.strip())]
    try:
        return done.returncode, (json.loads(lines[-1]) if lines else {})
    except ValueError:
        return done.returncode, {}


def run(cfg: Config, archive: Archive, bundle: str, manifest: dict, runner=subprocess.run) -> dict:
    """Write the handoff, have the article written and checked, publish it, keep the receipt.

    Unchanged material that already reached the draft box is not written again, and an
    article that stopped at the cover (nothing pushed yet) is published as it is.
    """
    w = cfg.section("writing")
    if not (w.get("write_command") and w.get("publish_command")):
        return {"state": "blocked", "reason": "writing.write_command / publish_command not configured"}
    handoff = write(cfg, archive, bundle, manifest)
    receipt_path = Path(bundle) / "drafts" / RECEIPT
    previous = read_json(receipt_path, {})
    fingerprint = _fingerprint(handoff)
    if previous.get("state") == "sent_to_draft_box" and previous.get("handoff_sha256") == fingerprint:
        return {**previous, "state": "already_sent"}
    timeout = int(w.get("timeout_seconds", 5400))
    date = max(row["date"] for row in manifest["concerts"])
    programme = [work for row in manifest["concerts"] for work in archive.get(row["id"]).data.get("program", [])]

    def finish(result: dict) -> dict:
        receipt = {**result, "at": now_iso(), "handoff_sha256": fingerprint}
        write_json(receipt_path, receipt)
        return receipt

    article = None
    if (previous.get("state") == "failed" and previous.get("stage") == "cover"
            and previous.get("handoff_sha256") == fingerprint and Path(previous.get("article") or "").is_file()):
        article = Path(previous["article"])
    problems = []
    for attempt in (1, 2):
        if article is not None:
            break
        code, result = _call(w["write_command"], {"handoff": handoff, "date": date}, runner, timeout)
        if code != 0 or result.get("state") != "written" or not Path(result.get("article") or "").is_file():
            return finish({"state": "failed", "stage": result.get("stage") or "writer",
                           "reason": result.get("reason") or f"exit {code}"})
        problems = article_problems(Path(result["article"]).read_text(), programme)
        if not problems:
            article = Path(result["article"])
        elif attempt == 1:
            handoff.write_text(handoff.read_text() + "\n## 上一稿的问题（这一稿必须改掉）\n\n"
                               + "\n".join(f"- {p}" for p in problems) + "\n")
        else:
            return finish({"state": "failed", "stage": "article_check", "article": result["article"],
                           "reason": "；".join(problems)})
    code, result = _call(w["publish_command"], {"article": article}, runner, timeout)
    if code != 0 or result.get("state") != "sent_to_draft_box" or not result.get("readback"):
        result = {"state": "failed", "reason": result.get("reason") or f"exit {code}",
                  "article": str(article), **{k: result[k] for k in ("stage",) if k in result}}
    return finish(result)
