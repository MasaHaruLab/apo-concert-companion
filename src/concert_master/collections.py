"""Build a traceable writing bundle from one or more selected concert archives.

The bundle is a source compendium, not a newly invented conversation: each concert
keeps its own discussion document and raw discussion files in a separate directory.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

from . import discussions
from .archive import Archive, Concert, now_iso
from .config import Config
from .handoff import writing_discussion
from .writing_lifecycle import inventory

MATERIALS = {
    "research.md": "research.md",
    "listening-guide.md": "listening-guide.md",
    "concert.json": "concert.json",
    "meta.json": "meta.json",
    "research.en.md": "research.en.md",
    "article-research-supplement.en.md": "article-research-supplement.en.md",
    "article-research-supplement.md": "article-research-supplement.md",
    "listening-guide.en.md": "listening-guide.en.md",
    "recordings.json": "recordings.json",
}


def collection_id(concerts: list[Concert], name: str | None = None) -> str:
    """Stable, readable local bundle id.  It is not a public article identifier."""
    fallback = "-".join(c.id for c in concerts)
    raw = name or fallback
    value = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    if not value:
        value = fallback
    return value[:120]


def select(archive: Archive, identifiers: list[str]) -> list[Concert]:
    """Resolve 1..n distinct concert ids while retaining the listener's selection order."""
    if not identifiers:
        raise ValueError("select at least one concert")
    out, seen = [], set()
    for ident in identifiers:
        c = archive.get(ident)
        if c.id in seen:
            continue
        out.append(c)
        seen.add(c.id)
    return out


def _copy_file(src: Path, target: Path, files: dict, missing: list, label: str, source: str) -> None:
    if src.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        files[label] = source
    else:
        missing.append(source)


def build_bundle(cfg: Config, archive: Archive, identifiers: list[str], name: str | None = None) -> tuple[str, dict]:
    """Create a local multi-concert source bundle without calling a model or publishing."""
    concerts = select(archive, identifiers)
    ident = collection_id(concerts, name)
    out = cfg.local_dir / "collections" / ident
    out.mkdir(parents=True, exist_ok=True)
    # Sources are reproducible.  Continuation notes and draft receipts are not: never
    # remove either when the same selection is rebuilt after another conversation.
    (out / "continuation").mkdir(exist_ok=True)
    (out / "drafts").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{ident}-", dir=out.parent) as tmp:
        source_root = Path(tmp) / "sources"
        source_root.mkdir()
        rows, compendium = [], ["# 已选音乐会的讨论与资料", "", "这是一份按场次分开的资料汇编；它不代表三场之间发生过同一段对话。", ""]
        seen_discussion_sources = set()
        for c in concerts:
            target = source_root / "concerts" / c.id
            target.mkdir(parents=True)
            files, missing = {}, []
            for label, rel in MATERIALS.items():
                _copy_file(c.path(rel), target / label, files, missing, label, rel)
            for extra in sorted(c.dir.glob("article-research-*.md")):
                _copy_file(extra, target / extra.name, files, missing, extra.name, extra.name)
            merged = discussions.merge(c, include_linked=True)
            rendered = discussions.render(c, merged)
            (target / "discussion-full.md").write_text(rendered)
            files["discussion-full.md"] = "merged from discussion/*.md"
            # One shared original may be explicitly linked to several selected
            # concerts; feed it to the writer once, keeping its original path.
            fresh = [src for src in merged["sources"] if src.path not in seen_discussion_sources]
            fresh_paths = {src.path.relative_to(c.dir.parents[2]).as_posix() for src in fresh}
            writing_merge = dict(merged, sources=fresh,
                messages=[msg for msg in merged["messages"] if msg.source in fresh_paths],
                whole_files=[src for src in merged["whole_files"] if src.path in {item.path for item in fresh}])
            seen_discussion_sources.update(src.path for src in merged["sources"])
            writing_view, excluded = writing_discussion(c, writing_merge)
            (target / "discussion-writing.md").write_text(writing_view)
            files["discussion-writing.md"] = "filtered writing view of discussion-full.md"
            for source in merged["sources"]:
                raw_target = (target / "discussion" / source.path.name if source.path.parent == c.path("discussion")
                              else target / "discussion" / "linked" / source.path.parent.parent.name / source.path.name)
                raw_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source.path, raw_target)
            discussion = {
                "sources": [{"path": s.path.relative_to(c.dir.parents[2]).as_posix(), "kind": s.kind,
                             "messages": len(s.messages), "kept_whole": s.unparsed is not None} for s in merged["sources"]],
                "counts": merged["counts"], "duplicates_skipped": merged["duplicates"],
            }
            if not (merged["counts"]["user"] and merged["counts"]["assistant"]):
                missing.append("two-sided discussion")
            rows.append({"id": c.id, "title": c.title, "date": c.date.isoformat(), "files": files,
                         "missing": missing, "discussion": discussion, "writing_exclusions": excluded,
                         "writing_lifecycle": inventory(files=files, discussion=discussion, exclusions=excluded)})
            compendium += [f"## {c.date.isoformat()} · {c.title}", "", f"<!-- source: concerts/{c.id}/discussion-full.md -->", rendered, ""]
        (source_root / "collection-discussion.md").write_text("\n".join(compendium).rstrip() + "\n")
        new_sources = out / ".sources-new"
        if new_sources.exists():
            shutil.rmtree(new_sources)
        shutil.move(str(source_root), new_sources)
        old_sources = out / ".sources-old"
        if old_sources.exists():
            shutil.rmtree(old_sources)
        if (out / "sources").exists():
            (out / "sources").replace(old_sources)
        new_sources.replace(out / "sources")
        if old_sources.exists():
            shutil.rmtree(old_sources)
    manifest = {
        "kind": "concert_collection", "collection_id": ident, "built_at": now_iso(),
        "source_root": "sources",
        "concerts": rows,
        "missing": [{"concert_id": row["id"], "items": row["missing"]} for row in rows if row["missing"]],
        "files": {"collection-discussion.md": "sources/collection-discussion.md; per-concert discussion documents; no cross-concert merge"},
        "continuation": {
            "mode": "human_in_the_loop",
            "description": "先按场次继续和我讨论；确认范围与取舍后，再把所选场次资料交给既有写稿入口。",
            "discussion_sources": [f"concerts/{c.id}/discussion/" for c in concerts],
        },
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return str(out), manifest
