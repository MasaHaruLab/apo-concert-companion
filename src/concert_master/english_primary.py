"""English-primary public writing with a source-bound Chinese edition."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from . import english
from .archive import Concert

_UNSET = object()


def _root(c: Concert) -> Path:
    return c.dir.parents[2]


def _english_path(c: Concert, name: str) -> Path:
    if name not in english.PUBLIC_FILES:
        raise ValueError(f"not a public document: {name}")
    return c.path(name.removesuffix(".md") + ".en.md")


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            handle.write(text)
            temporary = Path(handle.name)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _shape(text: str) -> list[str]:
    return re.findall(r"^(#{1,6}\s|[-*+]\s|\d+[.、]\s?)", text, re.M)


def _chinese_from_response(source: str, response: Any) -> str:
    rows = response.get("blocks") if isinstance(response, dict) else None
    source_blocks = english.blocks(source)
    if not isinstance(rows, list) or len(rows) != len(source_blocks):
        raise ValueError("translation block count differs from English primary")
    values: list[str] = []
    for index, (before, row) in enumerate(zip(source_blocks, rows), 1):
        if not isinstance(row, dict) or row.get("id") != str(index):
            raise ValueError(f"translation block {index} has a missing or reordered id")
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"translation block {index} is empty")
        if english._tokens(before) != english._tokens(text):
            raise ValueError(f"translation block {index} changed URL, citation or timestamp")
        if _shape(before) != _shape(text):
            raise ValueError(f"translation block {index} changed Markdown structure")
        values.append(text.strip())
    chinese = "\n\n".join(values) + "\n"
    if not re.search(r"[\u3400-\u9fff]", chinese):
        raise ValueError("translation contains no Chinese prose")
    return chinese


def _cache_record(ident: str, name: str, chinese: str, english_text: str, origin: str) -> dict:
    packet = english.packet(ident, {name: chinese})["files"][name]
    english_blocks = english.blocks(english_text)
    if len(packet["blocks"]) != len(english_blocks):
        raise ValueError("Chinese edition cannot be paired with English primary")
    for row, text in zip(packet["blocks"], english_blocks):
        row["text"] = text
    errors = english.validate(chinese, packet)
    if errors:
        raise ValueError("invalid English-primary pair: " + "; ".join(errors))
    packet["canonical_language"] = "en"
    packet["en_sha256"] = english.digest(english_text)
    packet["origin"] = origin
    return packet


def _target(c: Concert) -> Path:
    return _root(c) / "content" / "en" / f"{c.id}.json"


def _commit_pair(c: Concert, name: str, english_text: str, record: dict, *, expected_cache_sha: str | None,
                 expected_primary_sha: str | None, expected_chinese_sha: str | None,
                 chinese_to_write: str | None) -> str | None:
    """Compare all source witnesses and commit a pair under the common English target lock."""
    root, target, en_path, chinese_path = _root(c), _target(c), _english_path(c, name), c.path(name)
    with english.target_lock(root, target):
        if english.target_fingerprint(target) != expected_cache_sha:
            return "english_cache_changed_during_pair_commit"
        if english.target_fingerprint(en_path) != expected_primary_sha:
            return "english_primary_changed_during_pair_commit"
        if english.target_fingerprint(chinese_path) != expected_chinese_sha:
            return "chinese_edition_changed_during_pair_commit"
        try:
            current = json.loads(target.read_text())
        except (FileNotFoundError, ValueError):
            current = {}
        if not isinstance(current, dict):
            current = {}
        files = current.get("files")
        if not isinstance(files, dict):
            files = {}
            current["files"] = files
        if chinese_to_write is not None:
            _atomic_text(chinese_path, chinese_to_write)
        _atomic_text(en_path, english_text)
        files[name] = record
        current["concert_id"] = c.id
        english._write_json_atomic(target, current)
    return None

def write_pair(c: Concert, name: str, english_text: str, llm: Any, *, origin: str = "authored_from_english_sources",
               expected_primary_sha: str | None | object = _UNSET) -> dict:
    """Save an English source text, then atomically replace its Chinese edition when faithful."""
    if llm is None:
        raise ValueError("English-primary Chinese translation requires an LLM")
    english_text = english_text.strip() + "\n"
    if not english_text.strip() or re.search(r"[\u3400-\u9fff]", english_text):
        raise ValueError("English primary must contain English prose only")
    root, target, en_path, chinese_path = _root(c), _target(c), _english_path(c, name), c.path(name)
    # Every primary writer shares this lock.  The model runs after the lock is released;
    # the final commit will reject a primary that another writer changed meanwhile.
    with english.target_lock(root, target):
        if expected_primary_sha is not _UNSET and english.target_fingerprint(en_path) != expected_primary_sha:
            return {"state": "blocked", "name": name, "reason": "english_primary_changed_before_translation",
                    "english_path": str(en_path), "origin": origin}
        expected_cache_sha = english.target_fingerprint(target)
        expected_chinese_sha = english.target_fingerprint(chinese_path)
        _atomic_text(en_path, english_text)
    expected_primary_sha = english.digest(english_text)
    blocks = [{"id": str(i), "source": text} for i, text in enumerate(english.blocks(english_text), 1)]
    prompt = (
        "Translate these public English Markdown blocks faithfully into Simplified Chinese. "
        "Return JSON only: {\"blocks\":[{\"id\":\"1\",\"text\":\"Chinese Markdown\"}]}. "
        "Preserve every URL, citation marker, timestamp, heading and list structure. "
        "Do not add facts or private material.\n\n" + json.dumps(blocks, ensure_ascii=False)
    )
    try:
        response = llm.ask(prompt, kind="english_primary_to_chinese", research=False, want_json=True)
        chinese = _chinese_from_response(english_text, response)
        record = _cache_record(c.id, name, chinese, english_text, origin)
    except Exception as exc:  # source English is deliberately retained for a later bounded retry
        return {"state": "blocked", "name": name, "reason": str(exc), "english_path": str(en_path), "origin": origin}
    reason = _commit_pair(c, name, english_text, record, expected_cache_sha=expected_cache_sha,
                          expected_primary_sha=expected_primary_sha, expected_chinese_sha=expected_chinese_sha,
                          chinese_to_write=chinese)
    if reason:
        return {"state": "blocked", "name": name, "reason": reason, "english_path": str(en_path), "origin": origin}
    return {"state": "done", "name": name, "origin": origin, "english_path": str(en_path),
            "chinese_path": str(chinese_path), "cache_updated": True}


def adopt_legacy_pair(c: Concert, name: str, english_text: str, *, origin: str = "legacy_zh_translation",
                      expected_cache_sha: str | None | object = _UNSET, expected_primary_sha: str | None | object = _UNSET,
                      expected_chinese_sha: str | None | object = _UNSET) -> dict:
    """Mark a verified existing Chinese-to-English edition as legacy; never call a model or rewrite Chinese."""
    chinese_path, en_path, target = c.path(name), _english_path(c, name), _target(c)
    if not chinese_path.exists():
        return {"state": "blocked", "name": name, "reason": "legacy_chinese_document_absent", "origin": origin}
    # Omitted witnesses are sampled for standalone use. Explicit None means the caller
    # observed an absent file and must remain an absence at the final locked CAS.
    if expected_cache_sha is _UNSET:
        expected_cache_sha = english.target_fingerprint(target)
    if expected_primary_sha is _UNSET:
        expected_primary_sha = english.target_fingerprint(en_path)
    if expected_chinese_sha is _UNSET:
        expected_chinese_sha = english.target_fingerprint(chinese_path)
    chinese = chinese_path.read_text()
    try:
        record = _cache_record(c.id, name, chinese, english_text, origin)
    except Exception as exc:
        return {"state": "blocked", "name": name, "reason": str(exc), "origin": origin}
    reason = _commit_pair(c, name, english_text.strip() + "\n", record, expected_cache_sha=expected_cache_sha,
                          expected_primary_sha=expected_primary_sha, expected_chinese_sha=expected_chinese_sha,
                          chinese_to_write=None)
    if reason:
        return {"state": "blocked", "name": name, "reason": reason, "origin": origin}
    return {"state": "done", "name": name, "origin": origin, "english_path": str(en_path), "cache_updated": True}

