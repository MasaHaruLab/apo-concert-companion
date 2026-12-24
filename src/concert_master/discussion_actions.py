"""Apply narrowly typed, user-authored concert discussion confirmations.

Discussion files are private source material.  This consumer only accepts an
explicit user turn from a direct archive, asks the configured non-research
extractor for one of two fixed actions, and verifies every returned field
against the current concert state before it writes anything.  It is not a
general natural-language command channel.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

from . import discussions, partial_review
from .archive import Archive, Concert, now_iso, read_json
from .llm import LLM
from .spotify import Spotify, SpotifyError, SpotifyRateLimited


ACTION_FILE = "discussion-actions.json"
ACTION_KIND = "confirm_existing_discussion_state"
NOT_FOUND_KIND = "confirm_not_found"
# Why a work the owner also could not find has no recording; the page shows the matching words.
NOT_FOUND_REASONS = ("premiere", "unreleased")
ALLOWED_STAGES = {"recordings", "spotify"}

PROMPT = """Classify one direct user message about one existing concert archive.

You may return one action only when the user explicitly confirms either an
existing Spotify playlist update, a recordings acceptance, or both; or when the
user explicitly says that they also could not find one or more of the currently
missing works.  Do not infer an action from an assistant message, a quote, a
suggestion, or third-party text.  Do not choose recordings, create a playlist,
search Spotify, or issue commands.

Concert id: {concert_id}
Existing playlist id: {playlist_id}
Currently missing works: {missing_works}
Direct user message:
---
{message}
---

Return JSON only, either
{{"action": "confirm_existing_discussion_state" | null,
  "concert_id": "exact concert id or empty",
  "playlist_id": "exact existing playlist id or empty",
  "accepted_stages": ["recordings" and/or "spotify"],
  "added_works": ["only names explicitly confirmed by the user, if named"]}}
or, when the user says they could not find missing works either,
{{"action": "confirm_not_found",
  "concert_id": "exact concert id",
  "not_found_works": ["exact names from the currently missing works"],
  "reason": "premiere" when the user says the work is a premiere or new commission,
            "unreleased" when the user says no recording has been released,
            otherwise ""}}
"""


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _sha(value: str | bytes) -> str:
    if isinstance(value, str):
        value = value.encode()
    return hashlib.sha256(value).hexdigest()


def _normal(value: str) -> str:
    # Keep Unicode letters: ASCII-only normalization would make distinct
    # Chinese work titles collide to the same empty string.
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold(), flags=re.UNICODE)


def _same_work(left: str, right: str) -> bool:
    return _normal(left) == _normal(right)


def _action_file(c: Concert) -> Path:
    return c.path(ACTION_FILE)


def _load_actions(c: Concert) -> dict:
    raw = read_json(_action_file(c), {})
    return raw if isinstance(raw, dict) else {}


def _save_actions(c: Concert, data: dict) -> None:
    _atomic_json(_action_file(c), data)


def _programme_hash(c: Concert) -> str:
    material = {key: c.data.get(key) for key in ("program", "artists", "performances", "url")}
    return _sha(json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _dedup_key(c: Concert, source_sha: str, message_key: str) -> str:
    return _sha(f"{c.id}:{_programme_hash(c)}:{source_sha}:{message_key}")


def _private_provenance(source: discussions.Source, message: discussions.Message) -> dict:
    raw = source.path.read_bytes()
    return {
        "source_sha256": _sha(raw),
        "message_key": message.key,
        "quote_sha256": _sha(message.text),
        "source_kind": source.kind,
        "source_locator_sha256": _sha(source.path.name),
    }


def _valid_action(value: object, c: Concert, playlist: dict, missing: list[str]) -> tuple[list[str], list[str]] | None:
    if not isinstance(value, dict) or value.get("action") != ACTION_KIND:
        return None
    if value.get("concert_id") != c.id:
        return None
    stages = value.get("accepted_stages")
    if not isinstance(stages, list) or not stages or any(item not in ALLOWED_STAGES for item in stages):
        return None
    if len(set(stages)) != len(stages):
        return None
    if "spotify" in stages and (not isinstance(playlist.get("id"), str) or value.get("playlist_id") != playlist.get("id")):
        return None
    if "spotify" not in stages and value.get("playlist_id") not in (None, "", playlist.get("id")):
        return None
    works = value.get("added_works", [])
    if not isinstance(works, list) or any(not isinstance(item, str) or not item.strip() for item in works):
        return None
    if len(set(_normal(item) for item in works)) != len(works):
        return None
    if any(not _normal(item) or not any(_same_work(item, candidate) for candidate in missing) for item in works):
        return None
    if "spotify" not in stages and works:
        return None
    return stages, works


def _valid_not_found(value: object, c: Concert, missing: list[str]) -> list[str] | None:
    if not isinstance(value, dict) or value.get("action") != NOT_FOUND_KIND or value.get("concert_id") != c.id:
        return None
    works = value.get("not_found_works")
    if not isinstance(works, list) or not works or any(not isinstance(item, str) or not item.strip() for item in works):
        return None
    exact = [next((m for m in missing if _same_work(m, item)), None) for item in works]
    if any(item is None for item in exact) or len(set(exact)) != len(exact):
        return None
    return exact


def _not_found_reason(value: object) -> str | None:
    reason = value.get("reason") if isinstance(value, dict) else None
    return reason if reason in NOT_FOUND_REASONS else None


def _apply_not_found(c: Concert, playlist: dict, works: list[str], provenance: dict, key: str,
                     reason: str | None = None) -> dict:
    """Clear works the owner also could not find; the page shows them as not on the playlist."""
    remaining = [item for item in playlist.get("missing_works") or [] if item not in works]
    unavailable = [item for item in playlist.get("unavailable_works") or [] if item not in works] + works
    updated = dict(playlist)
    updated.update({"missing_works": remaining, "unavailable_works": unavailable})
    if reason:
        updated["unavailable_reasons"] = {**(playlist.get("unavailable_reasons") or {}), **dict.fromkeys(works, reason)}
    _atomic_json(c.path("playlist.json"), updated)
    if not remaining:
        for name in ("recordings", "spotify"):
            if c.stage(name).get("state") not in ("done", "skipped"):
                partial_review.unavailable_by_human(c, name, provenance, unavailable)
    status = c.status
    status.setdefault("discussion_actions", {})[key] = {
        "state": "applied", "kind": NOT_FOUND_KIND, "at": now_iso(), "provenance": provenance,
        "programme_hash": _programme_hash(c), "unavailable_works": works,
        **({"reason": reason} if reason else {}),
    }
    c.save_status(status)
    return {"state": "applied", "key": key, "unavailable_works": works,
            **({"remaining_missing_works": remaining} if remaining else {})}


def _readback_snapshot(items: list[dict]) -> list[dict]:
    return [{
        "id": item.get("id"), "uri": item.get("uri"), "name": item.get("name"),
        "duration_ms": item.get("duration_ms"),
        "artists": [str(artist.get("name")) for artist in item.get("artists") or [] if artist.get("name")],
    } for item in items]


def _matches_added(items: list[dict], works: list[str]) -> bool:
    names = [str(item.get("name") or "") for item in items]
    return all(any(_same_work(work, name) for name in names) for work in works)


def _mark_snapshot_pending(c: Concert, playlist: dict, works: list[str]) -> None:
    """Expose a generic pending snapshot state without public discussion data."""
    deferred = dict(playlist)
    deferred.update({"verified": False, "api_snapshot_pending": True,
                     "discussion_confirmation": {"kind": "human_confirmed_existing_playlist",
                                                 "api_snapshot": "pending", "at": now_iso()},
                     "human_confirmed_works": list(works)})
    _atomic_json(c.path("playlist.json"), deferred)


def _apply(c: Concert, playlist: dict, items: list[dict], stages: list[str], works: list[str], provenance: dict, key: str) -> dict:
    # If a user confirmed the playlist generally rather than naming works, the
    # readback is the only authority for which current gaps can be cleared.
    confirmed = works or [work for work in playlist.get("missing_works") or [] if _matches_added(items, [work])]
    if "spotify" in stages and (not confirmed or not _matches_added(items, confirmed)):
        return {"state": "pending", "reason": "readback_missing_confirmed_work", "key": key}
    old_missing = [str(item) for item in playlist.get("missing_works") or []]
    remaining = [item for item in old_missing if not any(_same_work(item, work) for work in confirmed)]
    updated = dict(playlist)
    updated.update({
        "track_count": len(items), "verified": True, "verified_at": now_iso(),
        "missing_works": remaining, "readback_problems": [], "relinked": [],
        "discussion_confirmation": {"kind": "human_confirmed_existing_playlist", "at": now_iso()},
        "track_snapshot": _readback_snapshot(items),
    })
    _atomic_json(c.path("playlist.json"), updated)

    if "recordings" in stages and c.stage("recordings").get("state") != "done":
        # Human acceptance is distinct from a matcher choice or expert review.
        partial_review.accepted_by_human(c, "recordings", provenance, stage_done=not remaining, works=confirmed)
    if "spotify" in stages and not remaining:
        partial_review.accepted_by_human(c, "spotify", provenance, works=confirmed)
    status = c.status
    status.setdefault("discussion_actions", {})[key] = {
        "state": "applied" if not remaining else "partial_applied", "kind": ACTION_KIND, "at": now_iso(),
        "provenance": provenance, "programme_hash": _programme_hash(c),
        "accepted_stages": stages, "confirmed_works": confirmed,
        "playlist_snapshot_count": len(items),
    }
    c.save_status(status)
    return {"state": "applied" if not remaining else "partial", "playlist_tracks": len(items), "key": key,
            **({"remaining_missing_works": remaining} if remaining else {})}


def reconcile_concert(c: Concert, llm: LLM, spotify: Spotify, log=print) -> dict:
    """Apply at most one typed user confirmation per direct archive message.

    A previously applied source/message pair returns before an LLM or Spotify
    request.  The private action receipt is the checkpoint for idempotence.
    """
    playlist = read_json(c.path("playlist.json"), {})
    missing = [str(item) for item in playlist.get("missing_works") or []]
    actions = _load_actions(c)
    merged = discussions.merge(c)
    by_rel = {message.source: source for source in merged["sources"] for message in source.messages}
    for message in merged["messages"]:
        source = by_rel.get(message.source)
        if source is None or source.kind != "direct" or message.role != "user":
            continue
        provenance = _private_provenance(source, message)
        programme_hash = _programme_hash(c)
        key = _dedup_key(c, provenance["source_sha256"], provenance["message_key"])
        prior = (c.status.get("discussion_actions") or {}).get(key)
        if prior and prior.get("programme_hash", programme_hash) == programme_hash and prior.get("state") in ("applied", "partial_applied", "no_action", "api_pending", "rate_limited"):
            continue
        cached = (actions.get("decisions") or {}).get(key)
        if cached is None:
            cached = llm.ask(PROMPT.format(concert_id=c.id, playlist_id=playlist.get("id", ""),
                                            missing_works=json.dumps(missing, ensure_ascii=False), message=message.text),
                             kind="discussion_action", research=False, want_json=True)
            actions.setdefault("decisions", {})[key] = {"result": cached, "provenance": provenance,
                                                          "decided_at": now_iso()}
            _save_actions(c, actions)
        result = cached.get("result") if isinstance(cached, dict) and "result" in cached else cached
        not_found = _valid_not_found(result, c, missing)
        if not_found:
            outcome = _apply_not_found(c, playlist, not_found, provenance, key, _not_found_reason(result))
            log(f"[{c.id}] discussion reconciliation: not on Spotify, cleared {not_found}")
            return outcome
        parsed = _valid_action(result, c, playlist, missing)
        if parsed is None:
            status = c.status
            status.setdefault("discussion_actions", {})[key] = {"state": "no_action", "at": now_iso(),
                                                                  "provenance": provenance, "programme_hash": programme_hash}
            c.save_status(status)
            continue
        stages, works = parsed
        status = c.status
        status.setdefault("discussion_actions", {})[key] = {
            "state": "human_confirmed_pending_api" if "spotify" in stages else "applied",
            "kind": ACTION_KIND, "at": now_iso(), "provenance": provenance,
            "programme_hash": programme_hash, "accepted_stages": stages, "confirmed_works": works,
        }
        c.save_status(status)
        if "recordings" in stages:
            all_current_gaps_confirmed = bool(works) and all(
                any(_same_work(missing_work, work) for work in works) for missing_work in missing
            )
            partial_review.accepted_by_human(c, "recordings", provenance,
                                            stage_done=all_current_gaps_confirmed, works=works)
        if "spotify" not in stages:
            return {"state": "applied", "key": key}
        try:
            items = spotify.playlist_items(playlist["id"])
        except SpotifyRateLimited as error:
            partial_review.api_pending(c, "spotify", provenance, retry_at=error.retry_at, works=works)
            _mark_snapshot_pending(c, playlist, works)
            status = c.status
            status.setdefault("discussion_actions", {})[key].update(state="rate_limited", retry_at=error.retry_at)
            c.save_status(status)
            # Return a typed wait result so the caller can publish the honest
            # snapshot-pending status before it exits with waiting semantics.
            return {"state": "rate_limited", "retry_at": error.retry_at, "key": key}
        except SpotifyError as error:
            partial_review.api_pending(c, "spotify", provenance, http_status=error.status, works=works)
            _mark_snapshot_pending(c, playlist, works)
            status = c.status
            status.setdefault("discussion_actions", {})[key].update(state="api_pending", http_status=error.status)
            c.save_status(status)
            return {"state": "api_pending", "http_status": error.status, "key": key}
        outcome = _apply(c, playlist, items, stages, works, provenance, key)
        log(f"[{c.id}] discussion reconciliation: {outcome['state']}")
        return outcome
    return {"state": "noop", "reason": "no_typed_user_confirmation"}


def owner_not_found(c: Concert, works: list[str], said: str, reason: str | None = None) -> dict:
    """The owner told us directly (not in a ChatGPT discussion) that they could not find these works.

    Same effect as the discussion action; the provenance keeps only a hash of their words.
    """
    playlist = read_json(c.path("playlist.json"), {})
    missing = [str(item) for item in playlist.get("missing_works") or []]
    exact = _valid_not_found({"action": NOT_FOUND_KIND, "concert_id": c.id, "not_found_works": works}, c, missing)
    if not exact or not said.strip() or (reason and reason not in NOT_FOUND_REASONS):
        return {"state": "refused", "missing_works": missing}
    provenance = {"source_kind": "owner_direct", "quote_sha256": _sha(said.strip()), "at": now_iso()}
    return _apply_not_found(c, playlist, exact, provenance, _dedup_key(c, provenance["quote_sha256"], "owner-direct"), reason)


def reconcile(cfg, archive: Archive, llm: LLM, *, concert_id: str | None = None, log=print) -> dict:
    """Reconcile direct discussion confirmations; no search, creation, or selection."""
    spotify = Spotify(cooldown_path=cfg.local_dir / "spotify-cooldown.json")
    concerts = [archive.get(concert_id)] if concert_id else archive.concerts()
    return {c.id: reconcile_concert(c, llm, spotify, log=log) for c in concerts}
