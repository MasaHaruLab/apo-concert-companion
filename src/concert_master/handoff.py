"""One concert's material bundle, and the writing view of its discussion.

The bundle lives outside git (local/handoff/<id>/) so nothing is duplicated in the repo.
Articles are written from collections.build_bundle through public_handoff.
"""
from __future__ import annotations

import json
import shutil

from . import discussions
from .archive import Concert, now_iso
from .config import Config

PARTS = {
    "research.md": "research.md",
    "listening-guide.md": "listening-guide.md",
    "concert.json": "concert.json",
    "recordings.json": "recordings.json",
}

PRIMARY_ENGLISH_PARTS = {
    "research.en.md": "research.en.md",
    "meta.json": "meta.json",
    "article-research-supplement.md": "article-research-supplement.md",
    "article-research-supplement.en.md": "article-research-supplement.en.md",
    "listening-guide.en.md": "listening-guide.en.md",
}


def writing_discussion(c: Concert, merged: dict) -> tuple[str, list[dict]]:
    """Build a writing view from source-declared non-conversation exclusions."""
    excluded, allowed = [], []
    for source in merged["sources"]:
        note = source.preamble
        reason = None
        if "本文件所有消息均为系统验收材料" in note:
            reason = "system_acceptance"
        elif "入口之后未附用户亲手输入的自然聊天" in note:
            reason = "navigation_only"
        if reason:
            excluded.append({"source": source.path.name, "reason": reason})
        else:
            allowed.append(source)
    allowed_paths = {s.path.relative_to(c.dir.parents[2]).as_posix() for s in allowed}
    view = dict(merged, sources=allowed,
                messages=[m for m in merged["messages"] if m.source in allowed_paths],
                whole_files=[source for source in merged["whole_files"] if source in allowed])
    view["counts"] = {role: sum(m.role == role for m in view["messages"]) for role in ("user", "assistant")}
    return discussions.render(c, view), excluded


def build_bundle(cfg: Config, c: Concert) -> tuple[str, dict]:
    out = cfg.local_dir / "handoff" / c.id
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    manifest = {"concert_id": c.id, "title": c.title, "date": c.date.isoformat(), "built_at": now_iso(), "files": {}, "missing": []}
    for name, rel in PARTS.items():
        src = c.path(rel)
        if src.exists():
            shutil.copy2(src, out / name)
            manifest["files"][name] = rel
        else:
            manifest["missing"].append(rel)
    # English is the canonical manuscript where it is available.  These files
    # are optional while legacy archives are progressively refreshed.
    for name, rel in PRIMARY_ENGLISH_PARTS.items():
        src = c.path(rel)
        if src.exists():
            shutil.copy2(src, out / name)
            manifest["files"][name] = rel
    for extra in sorted(c.dir.glob("article-research-*.md")):
        shutil.copy2(extra, out / extra.name)
        manifest["files"][extra.name] = extra.name
    # All discussion sources (direct ChatGPT files, issue log, exports) merged once each, verbatim.
    merged = discussions.merge(c, include_linked=True)
    (out / "discussion-full.md").write_text(discussions.render(c, merged))
    manifest["files"]["discussion-full.md"] = "merged from discussion/*.md"
    writing_view, excluded = writing_discussion(c, merged)
    (out / "discussion-writing.md").write_text(writing_view)
    manifest["files"]["discussion-writing.md"] = "filtered writing view of discussion-full.md"
    manifest["writing_exclusions"] = excluded
    manifest["discussion"] = {
        "sources": [{"path": s.path.relative_to(c.dir.parents[2]).as_posix(), "kind": s.kind,
                     "messages": len(s.messages), "kept_whole": s.unparsed is not None} for s in merged["sources"]],
        "counts": merged["counts"], "duplicates_skipped": merged["duplicates"],
    }
    from .writing_lifecycle import inventory
    manifest["writing_lifecycle"] = inventory(files=manifest["files"], discussion=manifest["discussion"], exclusions=excluded)
    if not (merged["counts"]["user"] and merged["counts"]["assistant"]):
        manifest["warnings"] = ["discussion is one-sided: only the listener's own words are available"]
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return str(out), manifest
