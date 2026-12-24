"""Static copy of the viewer for hosting outside this Mac (`cm site`).

The local viewer (`cm serve`) needs this Mac to be awake and the server running. The static copy is plain files:
index.html, static/marked.min.js, concerts/index.json and one concerts/<id>.json per concert, so any static
host can serve it. Protected serverless controls dispatch local preparation and
writing jobs without leaving the viewer. The last check's time and result are published as season-check.json. Only what the viewer shows is
published (no discussions or private reaction quotes).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from html import escape as html_escape
from pathlib import Path
import re

from . import english, indexer
from .archive import Archive
from .config import Config

WEB = Path(__file__).parent / "web"
PUBLIC_FILES = list(english.PUBLIC_FILES)


def without_discussions(summary: dict) -> dict:
    """The public site says nothing about your discussions beyond whether there is one."""
    out = {k: v for k, v in summary.items() if k not in ("discussion_issue", "discussion_archive")}
    if isinstance(out.get("files"), list):
        out["files"] = [f for f in out["files"] if not f.startswith("discussion/")]
    return out


def web_page(cfg: Config) -> str:
    """web/index.html with this orchestra's names, time zone and links filled in."""
    o = cfg.orchestra
    facts = {k: o.get(k) for k in ("name", "name_zh", "short_name", "site_title", "site_title_zh", "brand_zh", "website",
                                   "venue", "venue_zh", "language_tag", "season_start_month", "series", "series_zh") if o.get(k)}
    facts["timezone"] = cfg.tz.key
    data = json.dumps(facts, ensure_ascii=False).replace("<", "\\u003c")
    page = (WEB / "index.html").read_text()
    page = page.replace('<html lang="en"', f'<html lang="{html_escape(o.get("language_tag") or "en")}"', 1)
    page = page.replace("<title>Concert Companion</title>", f"<title>{html_escape(o['site_title'])}</title>", 1)
    return page.replace("<script", f"<script>window.CM_SITE = {data};</script>\n<script", 1)


class DeploymentResult(str):
    """The human-readable deployment receipt plus machine-readable public IDs."""
    def __new__(cls, value: str, publication: dict):
        result = super().__new__(cls, value)
        result.publication = publication
        return result


def _english_record(source: str, translated: str) -> dict:
    """Reconstruct the source-bound record shape before accepting an old public copy."""
    original, rendered = english.blocks(source), english.blocks(translated)
    return {"source_sha256": english.digest(source), "blocks": [
        {"source_sha256": english.digest(before), "text": after}
        for before, after in zip(original, rendered)
    ]}


def _summary_gaps(summary: dict, meta: dict) -> list[str]:
    """Check the public summary actually selected for this snapshot, not a stale global report."""
    gaps = list(english.metadata_gaps(summary, meta))

    def translated(value, replacement, name):
        if isinstance(value, str) and re.search(r"[\u3400-\u9fff]", value):
            if not isinstance(replacement, str) or not replacement.strip() or re.search(r"[\u3400-\u9fff]", replacement):
                gaps.append(name)

    translated(summary.get("reaction_quote"), summary.get("reaction_quote_en"), "reaction_quote")
    for i, item in enumerate(summary.get("articles", [])):
        translated(item.get("title"), item.get("title_en"), f"article:{i}:title")
        translated(item.get("excerpt"), item.get("excerpt_en"), f"article:{i}:excerpt")
    playlist = summary.get("playlist") or {}
    missing = playlist.get("missing_works") or []
    labels = playlist.get("missing_works_en") or []
    if len(labels) != len(missing):
        gaps.extend(f"playlist:{i}:work" for i, work in enumerate(missing)
                    if isinstance(work, str) and re.search(r"[\u3400-\u9fff]", work))
    else:
        for i, (work, label) in enumerate(zip(missing, labels)):
            translated(work, label, f"playlist:{i}:work")
    unavailable = playlist.get("unavailable_works") or []
    unavailable_labels = playlist.get("unavailable_works_en") or []
    for i, work in enumerate(unavailable):
        translated(work, unavailable_labels[i] if i < len(unavailable_labels) else None, f"playlist-unavailable:{i}:work")
    return sorted(set(gaps))


def _validated_pair(detail: object, expected_summary: dict | None = None) -> tuple[dict | None, list[str], list[str]]:
    """Return a complete, source-bound public concert pair or public-safe errors.

    A previous public edition is only useful when its summary and detail agree and
    every English Markdown document can be revalidated against the source that was
    published alongside it.  ``complete: true`` alone is deliberately insufficient.
    """
    if not isinstance(detail, dict) or set(detail) != {"concert", "files", "meta", "english"}:
        return None, ["invalid public detail"], []
    summary, files, meta, edition = (detail.get(name) for name in ("concert", "files", "meta", "english"))
    if not all(isinstance(value, dict) for value in (summary, files, meta, edition)):
        return None, ["invalid public detail"], []
    if expected_summary is not None and summary != expected_summary:
        return None, ["index/detail mismatch"], []
    ident = summary.get("id")
    if not isinstance(ident, str) or not ident:
        return None, ["missing concert id"], []
    if set(files) - set(PUBLIC_FILES) or any(not isinstance(text, str) for text in files.values()):
        return None, ["invalid public files"], []
    translated = edition.get("files")
    if not isinstance(translated, dict):
        return None, sorted(files), []
    unexpected = set(translated) - set(files)
    absent = set(files) - set(translated)
    if unexpected:
        return None, sorted(absent) or ["English document set differs"], []
    missing = []
    for name, source in files.items():
        rendered = translated.get(name)
        if not isinstance(rendered, str):
            missing.append(name)
            continue
        if len(english.blocks(source)) != len(english.blocks(rendered)):
            missing.append(name)
            continue
        if english.validate(source, _english_record(source, rendered)):
            missing.append(name)
    missing.extend(absent)
    metadata = _summary_gaps(summary, meta)
    if missing or metadata:
        return None, missing, metadata
    return {"concert": summary, "files": files, "meta": meta, "english": edition}, [], []


def _baseline_pair(cfg: Config, ident: str) -> tuple[dict | None, list[str], list[str]]:
    """Read, but never mutate, an earlier verified public package."""
    invalid = ([], [])
    for root in (cfg.local_dir / "published-site", cfg.local_dir / "english-baseline"):
        try:
            index = json.loads((root / "concerts" / "index.json").read_text())
            summaries = {row["id"]: row for row in index.get("concerts", []) if isinstance(row, dict) and isinstance(row.get("id"), str)}
            summary = summaries.get(ident)
            if summary is None:
                continue
            detail = json.loads((root / "concerts" / f"{ident}.json").read_text())
        except (FileNotFoundError, ValueError, TypeError):
            continue
        pair, files, metadata = _validated_pair(detail, summary)
        if pair is not None:
            return pair, [], []
        invalid = (files, metadata)
    return None, *invalid


def export(cfg: Config, out: Path) -> dict:
    archive = Archive(cfg)
    indexer.build(archive)
    idx, _ = english.localized_index(cfg.root, json.loads((cfg.concerts_dir / "index.json").read_text()))
    if out.exists():
        shutil.rmtree(out)
    (out / "static").mkdir(parents=True)
    (out / "concerts").mkdir()
    (out / "api").mkdir(parents=True)
    html = web_page(cfg)
    boot = "<script>window.CM_STATIC = true;</script>\n"
    (out / "index.html").write_text(html.replace("<script", boot + "<script", 1))
    from . import season
    (out / "season-check.json").write_text(json.dumps(season.public(season.last(cfg)), ensure_ascii=False))
    shutil.copy(WEB / "marked.min.js", out / "static" / "marked.min.js")
    (out / "concerts" / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1))
    # Fixed-scope serverless controls accompany the public export. Credentials
    # remain in the host environment; local configuration is never copied.
    handler = (Path(__file__).parent / "online" / "action.mjs").read_text()
    handler = "\n".join(
        f"const PROJECT_URL = {json.dumps(chatgpt_project_url(cfg))};" if line.startswith("const PROJECT_URL = ") else line
        for line in handler.splitlines()
    ) + "\n"
    (out / "api" / "action.mjs").write_text(handler)
    (out / "vercel.json").write_text(json.dumps({"functions": {"api/action.mjs": {"includeFiles": "concerts/index.json"}}}))
    coverage, summaries, hard_blockers = [], [], {}
    publication = {"published_ids": [], "retained_ids": [], "blockers": {}}
    for summary in map(without_discussions, idx["concerts"]):
        c = archive.get(summary["id"])
        files = {f: c.path(f).read_text() for f in PUBLIC_FILES if c.path(f).exists()}
        meta = json.loads(c.path("meta.json").read_text()) if c.path("meta.json").exists() else {}
        localized = english.edition(cfg.root, c.id, files, meta)
        current = {"concert": summary, "files": files, "meta": meta, "english": localized}
        detail, missing, metadata = _validated_pair(current)
        status = "ready_current"
        if detail is None:
            retained, retained_missing, retained_metadata = _baseline_pair(cfg, c.id)
            if retained is not None:
                detail = dict(retained, concert=without_discussions(retained["concert"]))
                # These fields carry no article or language content and follow
                # current inputs even when an older bilingual pair is retained.
                detail["concert"] = dict(detail["concert"],
                    writing_progress=summary.get("writing_progress", {}),
                    writing_history=summary.get("writing_history", []),
                    writing_sources=summary.get("writing_sources", {}))
                status = "retained_previous"
                publication["retained_ids"].append(c.id)
                publication["blockers"][c.id] = {
                    "reason": "english_pending", "files": sorted(set(missing)),
                    "metadata": sorted(set(metadata)), "retained_previous": True,
                }
                missing, metadata = [], []
            else:
                blocker = {
                    "reason": "english_pending", "files": sorted(set(missing or retained_missing)),
                    "metadata": sorted(set(metadata or retained_metadata)),
                }
                publication["blockers"][c.id] = blocker
                hard_blockers[c.id] = blocker
                detail = current
                status = "blocked"
        if status == "ready_current":
            publication["published_ids"].append(c.id)
        summaries.append(detail["concert"])
        coverage.append({"id": c.id, "documents": len(detail["files"]), "ready": len(detail["english"].get("files", {})),
                         "missing": missing, "metadata_missing": metadata, "status": status})
        (out / "concerts" / f"{c.id}.json").write_text(json.dumps(detail, ensure_ascii=False))
    idx["concerts"] = summaries
    (out / "concerts" / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1))
    fields_missing = [f"{ident}:{item}" for ident, row in hard_blockers.items()
                      for item in row["metadata"]]
    (out / "english-coverage.json").write_text(json.dumps({"complete": not hard_blockers, "fields_missing": fields_missing,
        "concerts": coverage}, ensure_ascii=False, indent=2))
    return {"out": str(out), "concerts": len(idx["concerts"]), "publication": publication}


def chatgpt_project_url(cfg: Config) -> str:
    """Owner-only destination, emitted into the server handler, never public HTML."""
    return cfg.section("site").get("chatgpt_project_url") or "https://chatgpt.com/"


def out_dir(cfg: Config) -> Path:
    return Path(cfg.section("site").get("out_dir") or cfg.local_dir / "site").expanduser()


class PublicationBlocked(RuntimeError):
    """A rejected candidate snapshot; the adopted public edition is untouched."""
    def __init__(self, message: str, reason: str, blockers: list | None = None):
        super().__init__(message)
        self.reason = reason
        self.blockers = blockers or []


def validate_public_snapshot(out: Path) -> None:
    if not (out / "api/action.mjs").is_file():
        raise RuntimeError("网站包缺少后台接口，已阻止旧版覆盖公开站")
    if (out / "index.html").is_file() and 'data-language="en"' in (out / "index.html").read_text():
        try:
            coverage = json.loads((out / "english-coverage.json").read_text())
        except (FileNotFoundError, ValueError):
            raise PublicationBlocked("English coverage is missing; public deployment blocked", "english_coverage_missing")
        if coverage.get("complete") is not True:
            raise PublicationBlocked("English reading is incomplete; public deployment blocked", "english_reading_incomplete",
                                     [{"id": row["id"], "files": row.get("missing", []),
                                       "metadata": row.get("metadata_missing", [])}
                                      for row in coverage.get("concerts", [])
                                      if row.get("missing") or row.get("metadata_missing")])


def _refuse_shrinking_catalog(out: Path, cache: Path) -> None:
    """A snapshot with fewer concerts than the last published one is never uploaded."""
    try:
        before = len(json.loads((cache / "concerts/index.json").read_text()).get("concerts", []))
    except (FileNotFoundError, ValueError):
        return
    after = len(json.loads((out / "concerts/index.json").read_text()).get("concerts", []))
    if after < before:
        raise RuntimeError(f"snapshot has {after} concerts but the published site has {before}; publication refused")


def deploy(cfg: Config) -> DeploymentResult:
    """Export, then run [site].deploy_command inside the export folder (e.g. a Vercel/Netlify/Supabase upload)."""
    cmd = cfg.section("site").get("deploy_command")
    if not cmd:
        out = out_dir(cfg)
        result = export(cfg, out)
        return DeploymentResult(f"exported to {out} (no [site].deploy_command set)", result["publication"])
    with tempfile.TemporaryDirectory(prefix="site-deploy-", dir=cfg.local_dir) as temp:
        out = Path(temp)
        result = export(cfg, out)
        validate_public_snapshot(out)
        cache = cfg.local_dir / "published-site"
        _refuse_shrinking_catalog(out, cache)
        from . import gitsync
        gitsync.ensure_current(cfg)
        r = subprocess.run(cmd, shell=True, cwd=out, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(f"deploy failed ({r.returncode})")
        # Keep the latest successful public package for the legacy scheduled publisher.
        shutil.copytree(out, cache, dirs_exist_ok=True)
    return DeploymentResult("deployed isolated public snapshot", result["publication"])
