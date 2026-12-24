"""Published article records and their links to one or more concerts.

An article is deliberately separate from a concert.  A seasonal round-up can belong
to several concerts, while a concert can later appear in more than one article.
Only published article metadata lives here; drafts and discussion text remain local.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .archive import Archive, Concert

PUBLIC_FIELDS = ("id", "title", "url", "excerpt", "published_at", "concert_ids", "kind")


def _safe_id(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", value):
        raise ValueError("article id must contain lowercase letters, numbers, and hyphens only")
    return value


def article_dir(archive: Archive) -> Path:
    """Directory of one JSON file per published article, under the archive root."""
    return archive.root / "articles"


def _article_file(archive: Archive, article_id: str) -> Path:
    return article_dir(archive) / f"{_safe_id(article_id)}.json"


def normalise(data: dict) -> dict:
    """Validate and reduce a record to public, display-safe article metadata."""
    article_id = _safe_id(str(data.get("id") or ""))
    title, url = str(data.get("title") or "").strip(), str(data.get("url") or "").strip()
    if not title or not url.startswith(("https://", "http://")):
        raise ValueError("published article needs a title and an http(s) url")
    ids = data.get("concert_ids")
    if not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not x for x in ids):
        raise ValueError("published article needs one or more concert_ids")
    result = {
        "id": article_id,
        "title": title,
        "url": url,
        "excerpt": str(data.get("excerpt") or "").strip(),
        "published_at": str(data.get("published_at") or "").strip(),
        "concert_ids": list(dict.fromkeys(ids)),
        "kind": str(data.get("kind") or "concert").strip() or "concert",
    }
    return result


def save(archive: Archive, data: dict) -> dict:
    """Save one explicitly published article record.  Drafts never use this API."""
    record = normalise(data)
    missing = sorted(set(record["concert_ids"]) - {c.id for c in archive.concerts()})
    if missing:
        raise ValueError(f"article references unknown concerts: {', '.join(missing)}")
    path = _article_file(archive, record["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    if not path.exists() or path.read_text() != text:
        path.write_text(text)
    return record


def published(archive: Archive) -> list[dict]:
    """Read independent article records, newest first where a date is supplied."""
    folder = article_dir(archive)
    if not folder.exists():
        return []
    rows = []
    for path in sorted(folder.glob("*.json")):
        rows.append(normalise(json.loads(path.read_text())))
    return sorted(rows, key=lambda row: (row["published_at"], row["id"]), reverse=True)


def _legacy(c: Concert) -> dict | None:
    """Keep existing per-concert links visible while records are migrated gradually."""
    url = c.data.get("article_url")
    if not url:
        return None
    return {
        "id": f"legacy-{c.id}",
        "title": c.data.get("article_title") or "阅读文章",
        "url": url,
        "excerpt": c.data.get("article_excerpt") or "",
        "published_at": c.data.get("article_published_at") or "",
        "concert_ids": [c.id],
        "kind": "concert",
    }


def for_concert(archive: Archive, concert: Concert | str) -> list[dict]:
    """Public article cards for one concert, de-duplicated by destination URL."""
    c = archive.get(concert) if isinstance(concert, str) else concert
    rows = [row for row in published(archive) if c.id in row["concert_ids"]]
    legacy = _legacy(c)
    if legacy:
        rows.append(legacy)
    seen, result = set(), []
    for row in rows:
        if row["url"] not in seen:
            seen.add(row["url"])
            result.append(row)
    return result


def public_index(archive: Archive) -> dict[str, list[dict]]:
    """A per-concert projection for the website.  It exposes no draft or discussion data."""
    return {c.id: for_concert(archive, c) for c in archive.concerts()}
