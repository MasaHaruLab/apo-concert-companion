"""Source-bound English editions of public reading. No network or model calls.

Only the three public Markdown documents are eligible. Translations preserve a
one-to-one Markdown block map, URLs, citation numbers and listening timestamps.
A changed original invalidates its translation instead of serving stale prose.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import Callable, Iterator

PUBLIC_FILES = ("research.md", "listening-guide.md", "selection.md")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def target_fingerprint(path: Path) -> str | None:
    """Return the current cache witness without creating a target file."""
    try:
        return digest(path.read_text())
    except FileNotFoundError:
        return None


def _target_lock_path(root: Path, target: Path) -> Path:
    """Keep cache locks in local state so git never treats them as content."""
    identity = str(target.resolve())
    return root / "local" / "english-target-locks" / f"{digest(identity)}.lock"


@contextmanager
def target_lock(root: Path, target: Path) -> Iterator[None]:
    """Serialize all writers of one English target on this machine."""
    lock_path = _target_lock_path(root, target)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_json_atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            handle.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
            temporary = Path(handle.name)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def replace_json_if_current(root: Path, target: Path, expected: str | None, value: dict) -> bool:
    """CAS-write JSON while holding the target lock; model work stays outside it."""
    with target_lock(root, target):
        if target_fingerprint(target) != expected:
            return False
        _write_json_atomic(target, value)
        return True


def update_json_locked(root: Path, target: Path, update: Callable[[dict], dict]) -> dict:
    """Apply a small import merge under the same target lock as automatic refresh."""
    with target_lock(root, target):
        try:
            current = json.loads(target.read_text())
        except (FileNotFoundError, ValueError):
            current = {}
        if not isinstance(current, dict):
            current = {}
        result = update(current)
        if not isinstance(result, dict):
            raise ValueError("English target update must return a JSON object")
        _write_json_atomic(target, result)
        return result


def blocks(text: str) -> list[str]:
    return re.split(r"\n\s*\n", text.strip()) if text.strip() else []


def _tokens(text: str) -> tuple:
    normal = unicodedata.normalize("NFKC", text)
    urls = Counter(re.findall(r"https?://[^\s<>\)\]）]+", text))
    times = Counter(re.findall(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)", normal))
    citations = Counter(re.findall(r"\[\d+(?:\s*[,，、]\s*\d+)*\](?!\()", normal))
    return urls, times, citations


def validate(source: str, record: dict) -> list[str]:
    if not isinstance(record, dict) or record.get("source_sha256") != digest(source):
        return ["missing or stale source fingerprint"]
    original, translated = blocks(source), record.get("blocks")
    if not isinstance(translated, list) or len(translated) != len(original):
        return ["Markdown block count differs from the original"]
    errors = []
    for i, (before, after) in enumerate(zip(original, translated), 1):
        if not isinstance(after, dict) or after.get("source_sha256") != digest(before):
            errors.append(f"block {i}: missing or stale fingerprint")
            continue
        text = after.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(f"block {i}: empty English text")
            continue
        if re.search(r"[\u3400-\u9fff]", text):
            errors.append(f"block {i}: Chinese prose remains")
        if _tokens(before) != _tokens(text):
            errors.append(f"block {i}: URL, citation or timestamp changed")
        # Paragraphs, source lists, work headings and individual listening points stay addressable.
        shape = lambda value: re.findall(r"^(#{1,6}\s|[-*+]\s|\d+[.、]\s?)", value, re.M)
        if shape(unicodedata.normalize("NFKC", before)) != shape(text):
            errors.append(f"block {i}: Markdown heading/list structure differs")
    return errors


def _primary_path(root: Path, ident: str, name: str) -> Path:
    return root / "concerts" / ident[:4] / ident / (name.removesuffix(".md") + ".en.md")


def _matches_primary(record: dict, primary: str) -> bool:
    """The stored English must be exactly the current English manuscript blocks."""
    cached = record.get("blocks") if isinstance(record, dict) else None
    if not isinstance(cached, list):
        return False
    rendered = []
    for block in cached:
        text = block.get("text") if isinstance(block, dict) else None
        if not isinstance(text, str):
            return False
        rendered.append(text.strip())
    expected = [block.strip() for block in blocks(primary)]
    return rendered == expected and digest("\n\n".join(rendered)) == digest("\n\n".join(expected))


def edition(root: Path, ident: str, files: dict[str, str], meta: dict | None = None) -> dict:
    path = root / "content" / "en" / f"{ident}.json"
    try:
        raw = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        raw = {}
    records = raw.get("files", {}) if isinstance(raw, dict) else {}
    if not isinstance(records, dict):
        records = {}
    ready, missing = {}, {}
    for name in PUBLIC_FILES:
        if name not in files:
            continue
        errors = validate(files[name], records.get(name))
        primary = _primary_path(root, ident, name)
        if primary.exists() and not _matches_primary(records.get(name), primary.read_text()):
            errors = [*errors, "English primary does not match cached edition"]
        if errors:
            missing[name] = errors
        else:
            ready[name] = "\n\n".join(block["text"].strip() for block in records[name]["blocks"]) + "\n"
    return {"files": ready, "missing": missing, "complete": not missing, "meta": metadata_edition(root, meta or {})}


def packet(ident: str, files: dict[str, str]) -> dict:
    return {"concert_id": ident, "files": {
        name: {"source_sha256": digest(text), "blocks": [
            {"source_sha256": digest(block), "source": block, "text": ""} for block in blocks(text)
        ]} for name, text in files.items() if name in PUBLIC_FILES
    }}


def audit(root: Path) -> dict:
    archive = root / "concerts"
    index_path = archive / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"concerts": []}
    index, field_gaps = localized_index(root, index)
    summaries = {c["id"]: c for c in index.get("concerts", [])}
    rows = []
    for path in sorted(archive.glob("[0-9][0-9][0-9][0-9]/*/concert.json")):
        files = {name: (path.parent / name).read_text() for name in PUBLIC_FILES if (path.parent / name).exists()}
        localized = edition(root, path.parent.name, files)
        meta_path = path.parent / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        rows.append({"id": path.parent.name, "documents": len(files), "ready": len(localized["files"]),
                     "missing": localized["missing"], "metadata_missing": metadata_gaps(summaries.get(path.parent.name, {}), meta)})
    return {"complete": not field_gaps and all(not row["missing"] and not row["metadata_missing"] for row in rows), "fields_missing": field_gaps,
            "documents": sum(row["documents"] for row in rows), "ready": sum(row["ready"] for row in rows), "concerts": rows}


def localized_index(root: Path, index: dict) -> tuple[dict, list[str]]:
    """Localise only fields already present in the public index, never archive discussion."""
    import copy
    result = copy.deepcopy(index)
    path = root / "content/en/fields.json"
    try:
        records = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        records = {}
    missing = []

    def field(obj, name, identity):
        source = obj.get(name)
        if not isinstance(source, str) or not source.strip():
            return
        if not re.search(r"[\u3400-\u9fff]", source):
            obj[name + "_en"] = source
            return
        row = records.get(digest(source), {})
        text = row.get("text") if isinstance(row, dict) else None
        if isinstance(text, str) and text.strip() and not re.search(r"[\u3400-\u9fff]", text):
            obj[name + "_en"] = text
        else:
            missing.append(f"{identity}:{name}")

    def article(obj):
        for name in ("title", "excerpt"):
            field(obj, name, obj.get("id", "article"))

    for obj in result.get("articles", []):
        article(obj)
    for concert in result.get("concerts", []):
        field(concert, "reaction_quote", concert["id"])
        playlist = concert.get("playlist")
        if isinstance(playlist, dict):
            translated = []
            for i, work in enumerate(playlist.get("missing_works") or []):
                holder = {"work": work}
                field(holder, "work", f"{concert['id']}:playlist:{i}")
                translated.append(holder.get("work_en", work))
            playlist["missing_works_en"] = translated
            unavailable = []
            for i, work in enumerate(playlist.get("unavailable_works") or []):
                holder = {"work": work}
                field(holder, "work", f"{concert['id']}:playlist-unavailable:{i}")
                unavailable.append(holder.get("work_en", work))
            playlist["unavailable_works_en"] = unavailable
        for obj in concert.get("articles", []):
            article(obj)
    return result, sorted(set(missing))


def metadata_gaps(summary: dict, meta: dict) -> list[str]:
    """Native English facts/bios are supplied by the existing bilingual generator."""
    gaps = []
    def require(text, path):
        if not isinstance(text, str) or not text.strip() or re.search(r"[\u3400-\u9fff]", text):
            gaps.append(path)
    for field in ("title", "venue", "series"):
        if summary.get(field) or summary.get(field + "_zh"):
            require(summary.get(field), field)
    for i, item in enumerate(summary.get("program_items", [])):
        for field in ("composer", "work"):
            require(item.get(field), f"programme:{i}:{field}")
    for i, item in enumerate(summary.get("artist_items", [])):
        require(item.get("name"), f"artist:{i}:name")
        if item.get("role") or item.get("role_zh"):
            require(item.get("role"), f"artist:{i}:role")
    talk = summary.get("pre_concert_talk") or {}
    for field in ("speaker", "venue"):
        if talk.get(field) or talk.get(field + "_zh"):
            require(talk.get(field), f"talk:{field}")
    if meta.get("tagline_zh"):
        require(meta.get("tagline_en"), "tagline")
    for i, item in enumerate(meta.get("people", [])):
        if item.get("bio_zh"):
            require(item.get("bio_en"), f"bio:{i}")
    return gaps


def metadata_edition(root: Path, meta: dict) -> dict:
    """English-only, source-bound refinements; the original bilingual metadata stays intact."""
    import copy
    result = copy.deepcopy(meta)
    # New research supplies English as the canonical manuscript and Chinese as its
    # paired edition. A legacy Chinese-keyed field cache must never replace it.
    if result.get("canonical_language") == "en":
        return result
    try:
        records = json.loads((root / "content/en/fields.json").read_text())
    except (FileNotFoundError, ValueError):
        records = {}
    tagline = records.get(digest(result.get("tagline_zh", "")), {})
    if isinstance(tagline, dict) and isinstance(tagline.get("text"), str) and tagline["text"].strip() and not re.search(r"[\u3400-\u9fff]", tagline["text"]):
        result["tagline_en"] = tagline["text"]
    for person in result.get("people", []):
        source = person.get("bio_zh", "")
        record = records.get(digest(source), {}) if source else {}
        text = record.get("text") if isinstance(record, dict) else None
        if isinstance(text, str) and text.strip() and not re.search(r"[\u3400-\u9fff]", text):
            person["bio_en"] = text
    return result


def field_packet(root: Path) -> dict:
    """Editable strings from public index fields and public musician biographies only."""
    index_path = root / "concerts/index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {}
    try:
        existing = json.loads((root / "content/en/fields.json").read_text())
    except (FileNotFoundError, ValueError):
        existing = {}
    rows = {}
    def add(source, native=""):
        if not isinstance(source, str) or not re.search(r"[\u3400-\u9fff]", source):
            return
        key = digest(source)
        rows[key] = {"source": source, "text": existing.get(key, {}).get("text", native)}
    articles = list(index.get("articles", []))
    for concert in index.get("concerts", []):
        add(concert.get("reaction_quote"))
        for work in [*((concert.get("playlist") or {}).get("missing_works") or []),
                     *((concert.get("playlist") or {}).get("unavailable_works") or [])]:
            add(work)
        articles.extend(concert.get("articles", []))
        path = root / "concerts" / concert["id"][:4] / concert["id"] / "meta.json"
        if path.exists():
            meta = json.loads(path.read_text())
            if meta.get("canonical_language") != "en":
                add(meta.get("tagline_zh"), meta.get("tagline_en", ""))
                for person in meta.get("people", []):
                    add(person.get("bio_zh"), person.get("bio_en", ""))
    for article in articles:
        for name in ("title", "excerpt"):
            add(article.get(name))
    return rows
