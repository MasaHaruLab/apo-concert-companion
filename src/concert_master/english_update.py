"""Bounded source-bound English maintenance helpers."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from . import english, english_primary


def _read_json(path: Path, default: dict) -> dict:
    try:
        value = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return default
    return value if isinstance(value, dict) else default


def _target_snapshot(path: Path) -> tuple[dict, str | None]:
    """Read the cache content and its witness from the exact same bytes."""
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return {}, None
    try:
        value = json.loads(raw)
    except ValueError:
        value = {}
    return (value if isinstance(value, dict) else {}), english.digest(raw)


def _valid_block(source: str, block: object) -> bool:
    return isinstance(block, dict) and not english.validate(source, {
        "source_sha256": english.digest(source), "blocks": [block],
    })


def _valid_field(source: str, text: object) -> bool:
    return (isinstance(text, str) and bool(text.strip())
            and not re.search(r"[\u3400-\u9fff]", text)
            and english._tokens(source) == english._tokens(text))


def _rows(response: object, list_name: str, key_name: str) -> tuple[dict[str, str], str | None]:
    if not isinstance(response, dict) or not isinstance(response.get(list_name), list):
        return {}, "model response lacks the requested JSON list"
    result = {}
    for row in response[list_name]:
        if not isinstance(row, dict) or not isinstance(row.get(key_name), (str, int)) or not isinstance(row.get("text"), str):
            return {}, "model response has a malformed row"
        result[str(row[key_name])] = row["text"]
    return result, None


def _translate(llm: Any, prompt: str, *, kind: str, requested: dict[str, str], list_name: str,
               key_name: str, validate) -> tuple[dict[str, str], str | None, int]:
    """One normal call plus one bounded corrective retry."""
    suffix = ""
    for calls in (1, 2):
        rows, malformed = _rows(llm.ask(prompt + suffix, kind=kind, research=False), list_name, key_name)
        errors = [malformed] if malformed else [f"{key}: invalid or missing translation"
            for key, source in requested.items() if not validate(source, rows.get(key))]
        if not errors:
            return {key: rows[key] for key in requested}, None, calls
        suffix = ("\n\nPrevious output failed: " + "; ".join(errors)
                  + ". Return the complete JSON again, preserving URLs, citations, timestamps and Markdown markers exactly.")
    return {}, "; ".join(errors), 2


def _root(concert: Any) -> Path:
    return Path(concert.dir).parents[2]  # concerts/<year>/<id>


def _public_documents(concert: Any) -> dict[str, str]:
    return {name: concert.path(name).read_text() for name in english.PUBLIC_FILES if concert.path(name).exists()}


def _rendered_english(record: object) -> str | None:
    if not isinstance(record, dict) or not isinstance(record.get("blocks"), list):
        return None
    values = []
    for block in record["blocks"]:
        text = block.get("text") if isinstance(block, dict) else None
        if not isinstance(text, str) or not text.strip():
            return None
        values.append(text.strip())
    return "\n\n".join(values) + "\n"


def _pair_is_current(chinese: str, record: object, english_text: str) -> bool:
    return (isinstance(record, dict)
            and not english.validate(chinese, record)
            and [block.strip() for block in english.blocks(_rendered_english(record) or "")]
            == [block.strip() for block in english.blocks(english_text)])


def _block_sources_match(chinese: str, record: object) -> bool:
    """Allow a cache-witness repair only when every original Chinese block agrees."""
    stored = record.get("blocks") if isinstance(record, dict) else None
    source_blocks = english.blocks(chinese)
    return (isinstance(stored, list) and len(stored) == len(source_blocks)
            and all(isinstance(row, dict) and row.get("source_sha256") == english.digest(source)
                    for row, source in zip(stored, source_blocks)))


def refresh_concert(concert: Any, llm: Any, *, batch_size: int = 8) -> dict:
    """Maintain English-first pairs, with one explicitly marked legacy fallback."""
    root, ident = _root(concert), concert.id
    target = root / "content" / "en" / f"{ident}.json"
    cached, cache_witness = _target_snapshot(target)
    old_files = cached.get("files", {})
    current = _public_documents(concert)
    updated, blocked, calls, cache_repairs = [], [], 0, []
    pending, legacy = {}, {}
    for name, source in current.items():
        prior = old_files.get(name, {}) if isinstance(old_files, dict) else {}
        primary_path = concert.path(name.removesuffix(".md") + ".en.md")
        if primary_path.exists():
            primary = primary_path.read_text()
            # These witnesses must describe the exact text above, rather than a
            # later filesystem read that could silently bless another writer's
            # replacement.
            expected_primary = english.digest(primary)
            expected_chinese = english.digest(source)
            if _pair_is_current(source, prior, primary):
                continue
            # If only the cache fingerprint was damaged, the stored pairing still
            # names this exact primary. Rebuild its witness without translating
            # Chinese again. A changed primary always goes forward en -> zh.
            if (prior.get("en_sha256") == english.digest(primary)
                    and _block_sources_match(source, prior)):
                outcome = english_primary.adopt_legacy_pair(concert, name, primary,
                                                            origin=prior.get("origin", "authored_from_english_sources"),
                                                            expected_cache_sha=cache_witness,
                                                            expected_primary_sha=expected_primary,
                                                            expected_chinese_sha=expected_chinese)
                repaired_cache = outcome["state"] == "done"
            else:
                outcome = english_primary.write_pair(
                    concert, name, primary, llm,
                    expected_primary_sha=expected_primary,
                )
                repaired_cache = False
            if outcome["state"] == "done":
                updated.append(name)
                cache_witness = english.target_fingerprint(target)
                if repaired_cache:
                    # Kept for callers that distinguish a cache repair from prose work.
                    cache_repairs.append(name)
            else:
                blocked.append({"scope": "documents", "name": name, "reason": outcome["reason"]})
            continue
        rendered = _rendered_english(prior)
        if rendered is not None and not english.validate(source, prior):
            outcome = english_primary.adopt_legacy_pair(
                concert, name, rendered, origin="adopted_legacy_pair",
                expected_cache_sha=cache_witness, expected_primary_sha=None,
                expected_chinese_sha=english.digest(source))
            if outcome["state"] == "done":
                updated.append(name)
                cache_witness = english.target_fingerprint(target)
            else:
                blocked.append({"scope": "documents", "name": name, "reason": outcome["reason"]})
            continue
        legacy[name] = source
        for index, original in enumerate(english.blocks(source)):
            pending[f"{name}:{index}"] = original

    completed = {}
    # This snapshot is deliberately taken before any legacy model calls.  Each
    # successful commit advances it for the next document; an outside write is
    # therefore rejected rather than silently merged over.
    legacy_cache_sha = cache_witness
    todo = list(pending.items())
    for start in range(0, len(todo), max(1, batch_size)):
        group = dict(todo[start:start + max(1, batch_size)])
        prompt = ("Translate the finished Chinese into faithful, natural, elegant English for a concert listener. Translate only; do not research, rewrite the argument or add facts. Keep the author's meaning, tone and musical terminology. Return JSON only: "
                  "{\"blocks\":[{\"id\":\"FILE:INDEX\",\"text\":\"English Markdown\"}]}. "
                  "Preserve URLs, citations, timestamps and Markdown heading/list structure exactly; use idiomatic English punctuation. Add no facts or private material.\n\n" +
                  json.dumps([{"id": key, "source": value} for key, value in group.items()], ensure_ascii=False))
        translated, error, used = _translate(llm, prompt, kind="english_refresh", requested=group,
            list_name="blocks", key_name="id", validate=lambda source, text: _valid_block(source, {"source_sha256": english.digest(source), "text": text}))
        calls += used
        if error:
            blocked.append({"scope": "documents", "blocks": sorted(group), "reason": error})
        else:
            completed.update(translated)
    if legacy and _public_documents(concert) != current:
        return {"concert_id": ident, "updated": updated, "blocked": [*blocked, {"scope": "documents", "reason": "source_changed_during_refresh"}], "calls": calls}
    if not blocked:
        for name, source in legacy.items():
            translated = [completed.get(f"{name}:{index}") for index, _ in enumerate(english.blocks(source))]
            if any(text is None for text in translated):
                blocked.append({"scope": "documents", "name": name, "reason": "legacy English translation was incomplete"})
                continue
            outcome = english_primary.adopt_legacy_pair(
                concert, name, "\n\n".join(translated) + "\n", origin="legacy_zh_translation",
                expected_cache_sha=legacy_cache_sha, expected_primary_sha=None,
                expected_chinese_sha=english.digest(source))
            if outcome["state"] == "done":
                updated.append(name)
                legacy_cache_sha = english.target_fingerprint(target)
            else:
                blocked.append({"scope": "documents", "name": name, "reason": outcome["reason"]})
    result = {"concert_id": ident, "updated": sorted(set(updated)), "blocked": blocked, "calls": calls}
    if cache_repairs:
        result["packet_refreshed"] = True
    if not updated and not blocked:
        result["unchanged"] = True
    return result


def refresh_fields(cfg: Any, llm: Any, *, limit: int = 100) -> dict:
    """Refresh public index and biography fields, with one bounded request/retry pair."""
    root = Path(cfg.root)
    target = root / "content" / "en" / "fields.json"
    target_before = english.target_fingerprint(target)
    packet = english.field_packet(root)
    all_pending = {key: item["source"] for key, item in packet.items() if not _valid_field(item["source"], item.get("text"))}
    pending = dict(list(all_pending.items())[:limit])
    remaining = sorted(set(all_pending) - set(pending))
    if not pending:
        return {"updated": [], "blocked": [], "remaining": [], "calls": 0, "unchanged": True}
    prompt = ("Translate these finished public-facing strings into faithful, natural, elegant English. Translate only; do not research or add facts. Return JSON only: "
              "{\"fields\":[{\"sha256\":\"SOURCE_HASH\",\"text\":\"English text\"}]}. "
              "Preserve URLs, citations and timestamps; add no facts or private material.\n\n" +
              json.dumps([{"sha256": key, "source": value} for key, value in pending.items()], ensure_ascii=False))
    translated, error, calls = _translate(llm, prompt, kind="english_fields_refresh", requested=pending,
        list_name="fields", key_name="sha256", validate=_valid_field)
    if error:
        return {"updated": [], "blocked": [{"scope": "fields", "reason": error}], "calls": calls}
    latest = english.field_packet(root)
    if any(key not in latest or latest[key].get("source") != value for key, value in pending.items()):
        return {"updated": [], "blocked": [{"scope": "fields", "reason": "source_changed_during_refresh"}], "calls": calls}
    records = _read_json(target, {})
    for key, text in translated.items(): records[key] = {"source": pending[key], "text": text}
    if not english.replace_json_if_current(root, target, target_before, records):
        return {"updated": [], "blocked": [{"scope": "fields", "reason": "english_cache_changed_during_refresh"}], "calls": calls}
    blocked = ([{"scope": "fields", "reason": "limit_reached", "remaining": remaining}] if remaining else [])
    return {"updated": sorted(translated), "blocked": blocked, "remaining": remaining, "calls": calls}
