"""Associate a user-supplied Spotify link without changing Spotify. The owner made this playlist, so its stage is done."""
from __future__ import annotations

import re

from .archive import read_json, write_json


def associate(archive, links: list[str]) -> list[str]:
    if not links:
        raise ValueError("at least one concert=playlist association is required")
    pending = []
    seen = set()
    for link in links:
        concert_id, sep, playlist_id = link.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z0-9]{22}", playlist_id) or concert_id in seen:
            raise ValueError("invalid or duplicate concert=playlist association")
        seen.add(concert_id)
        concert = archive.get(concert_id)
        if concert.id != concert_id:
            raise ValueError("an exact archived concert id is required")
        existing = read_json(concert.path("playlist.json"), {}) or {}
        saved = read_json(concert.path("user-linked-playlist.json"), {}) or {}
        if saved and (saved.get("id") != playlist_id or saved.get("source") != "user_provided"):
            raise ValueError(f"existing playlist conflicts for {concert_id}")
        target_url = f"https://open.spotify.com/playlist/{playlist_id}"
        if ((existing.get("id") and existing["id"] != playlist_id)
                or (existing.get("url") and existing["url"] != target_url)
                or (saved.get("id") and saved["id"] != playlist_id)):
            raise ValueError(f"existing playlist conflicts for {concert_id}")
        pending.append((concert, playlist_id, saved))
    for concert, playlist_id, saved in pending:
        if not saved:
            write_json(concert.path("user-linked-playlist.json"), {
                "id": playlist_id, "url": f"https://open.spotify.com/playlist/{playlist_id}",
                "source": "user_provided", "verified": False, "items_readback": "not_requested",
            })
        if concert.stage("spotify")["state"] in ("pending", "skipped"):
            concert.set_stage("spotify", "done", source="user_provided")
    return [concert.id for concert, _, _ in pending]
