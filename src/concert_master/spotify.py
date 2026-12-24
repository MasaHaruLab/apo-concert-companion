"""Spotify Web API client (post February-2026 Development Mode endpoints).

Needs: SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REFRESH_TOKEN with scopes
playlist-read-private playlist-modify-private playlist-modify-public user-read-private.
A rotated refresh token is kept in ~/.config/concert-master/spotify-token.json (never in the repo).
"""
from __future__ import annotations

import base64
import datetime as dt
import math
import fcntl
from email.utils import parsedate_to_datetime
import http.server
import json
import os
import secrets as pysecrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import requests

from .config import SECRETS_FILE, REPO_ROOT, secret

API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"
SCOPES = "playlist-read-private playlist-modify-private playlist-modify-public user-read-private"
TOKEN_CACHE = Path(os.environ.get("CM_SPOTIFY_TOKEN", Path.home() / ".config" / "concert-master" / "spotify-token.json"))
REDIRECT_URI = os.environ.get("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")


class SpotifyError(RuntimeError):
    """A Spotify API failure whose HTTP status is safe for callers to classify."""

    def __init__(self, message: str, *, status: int | None = None):
        self.status = status
        super().__init__(message)


class SpotifyRateLimited(SpotifyError):
    def __init__(self, retry_at: float | None):
        self.retry_at = dt.datetime.fromtimestamp(retry_at, dt.timezone.utc).isoformat() if retry_at is not None else None
        self.retry_after = max(1, math.ceil(retry_at - time.time())) if retry_at is not None else None
        super().__init__(f"Spotify rate limit; continue after {self.retry_at}" if self.retry_at else "Spotify rate limit; the resume time could not be read", status=429)


def _basic() -> str:
    raw = f"{secret('SPOTIFY_CLIENT_ID')}:{secret('SPOTIFY_CLIENT_SECRET')}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def _save_token_cache(data: dict) -> None:
    TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_CACHE.write_text(json.dumps(data))
    TOKEN_CACHE.chmod(0o600)


class Spotify:
    def __init__(self, cooldown_path: Path | None = None):
        self.cooldown_path = cooldown_path or Path(os.environ.get("CM_ROOT", REPO_ROOT)) / "local/spotify-cooldown.json"
        self._token = None
        self._exp = 0.0
        self._me = None

    def _refresh_token(self) -> str:
        if TOKEN_CACHE.exists():
            rt = json.loads(TOKEN_CACHE.read_text()).get("refresh_token")
            if rt:
                return rt
        return secret("SPOTIFY_REFRESH_TOKEN")

    def token(self) -> str:
        if self._token and time.time() < self._exp - 60:
            return self._token
        r = requests.post(f"{ACCOUNTS}/api/token", headers={"Authorization": _basic()},
                          data={"grant_type": "refresh_token", "refresh_token": self._refresh_token()}, timeout=30)
        if r.status_code != 200:
            raise SpotifyError(f"token refresh failed {r.status_code}: {r.text[:300]}")
        d = r.json()
        self._token, self._exp = d["access_token"], time.time() + d.get("expires_in", 3600)
        if d.get("refresh_token"):
            _save_token_cache({"refresh_token": d["refresh_token"]})
        granted = set(d.get("scope", "").split())
        missing = set(SCOPES.split()) - granted
        if granted and missing:
            raise SpotifyError(f"refresh token lacks scopes {sorted(missing)}; run `cm spotify auth`")
        return self._token

    def ensure_ready(self):
        if self.cooldown_path.exists():
            data = json.loads(self.cooldown_path.read_text())
            if data.get("manual_review_required"):
                raise SpotifyRateLimited(None)
            until = data.get("retry_at", 0)
            if until > time.time():
                raise SpotifyRateLimited(until)

    def req(self, method: str, path: str, **kw):
        self.cooldown_path.parent.mkdir(parents=True, exist_ok=True)
        # One shared API request lane: check the server deadline before auth/HTTP,
        # and publish any new deadline before another process can enter.
        with self.cooldown_path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.ensure_ready()
            url = path if path.startswith("http") else API + path
            for attempt in range(5):
                r = requests.request(method, url, headers={"Authorization": f"Bearer {self.token()}"}, timeout=30, **kw)
                if r.status_code == 429:
                    header = r.headers.get("Retry-After")
                    try:
                        seconds = max(1, int(header))
                        until = time.time() + seconds
                    except (ValueError, TypeError):
                        try:
                            when = parsedate_to_datetime(header)
                            until = max(time.time() + 1, when.timestamp())
                        except (ValueError, TypeError, AttributeError):
                            until = None  # unknown deadline must not become an invented 60-second retry
                    previous = json.loads(self.cooldown_path.read_text()).get("retry_at", 0) if self.cooldown_path.exists() else 0
                    if until is not None:
                        until = max(previous or 0, until)
                    self.cooldown_path.parent.mkdir(parents=True, exist_ok=True)
                    temp = self.cooldown_path.with_suffix(".tmp")
                    temp.write_text(json.dumps({"retry_at": until, "manual_review_required": until is None}))
                    temp.replace(self.cooldown_path)
                    raise SpotifyRateLimited(until)
                if r.status_code >= 500 and attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                if r.status_code >= 400:
                    raise SpotifyError(f"{method} {path} -> {r.status_code}: {r.text[:300]}", status=r.status_code)
                return r.json() if r.content else {}
            raise SpotifyError(f"{method} {path}: rate limited")

    # --- reads ---------------------------------------------------------------
    def me(self) -> dict:
        if self._me is None:
            self._me = self.req("GET", "/me")
        return self._me

    def search(self, q: str, types: str = "album", limit: int = 10) -> dict:
        return self.req("GET", "/search", params={"q": q, "type": types, "limit": min(limit, 10), "market": "from_token"})

    def album(self, album_id: str) -> dict:
        return self.req("GET", f"/albums/{album_id}", params={"market": "from_token"})

    def album_tracks(self, album_id: str) -> list[dict]:
        out, url = [], f"/albums/{album_id}/tracks"
        params = {"limit": 50, "market": "from_token"}
        while url:
            d = self.req("GET", url, params=params)
            out += d.get("items", [])
            url, params = d.get("next"), None
        return out

    def my_playlists(self) -> list[dict]:
        out, url = [], "/me/playlists"
        params = {"limit": 50}
        while url:
            d = self.req("GET", url, params=params)
            out += [p for p in d.get("items", []) if p]
            url, params = d.get("next"), None
        return out

    def playlist(self, playlist_id: str) -> dict:
        """Read playlist metadata before any user-supplied reference is accepted."""
        return self.req("GET", f"/playlists/{playlist_id}", params={"market": "from_token"})

    def playlist_items(self, playlist_id: str) -> list[dict]:
        out, url = [], f"/playlists/{playlist_id}/items"
        params = {"limit": 50, "market": "from_token"}
        while url:
            d = self.req("GET", url, params=params)
            for it in d.get("items", []):
                obj = it.get("item") or it.get("track")  # field renamed in 2026
                if obj:
                    out.append(obj)
            url, params = d.get("next"), None
        return out

    # --- writes --------------------------------------------------------------
    def create_playlist(self, name: str, description: str) -> dict:
        return self.req("POST", "/me/playlists", json={"name": name, "description": description[:300], "public": False})

    def update_details(self, playlist_id: str, name: str, description: str) -> None:
        self.req("PUT", f"/playlists/{playlist_id}", json={"name": name, "description": description[:300]})

    def replace_items(self, playlist_id: str, uris: list[str]) -> None:
        self.req("PUT", f"/playlists/{playlist_id}/items", json={"uris": uris[:100]})
        for i in range(100, len(uris), 100):
            self.req("POST", f"/playlists/{playlist_id}/items", json={"uris": uris[i : i + 100]})


def authorize_interactive() -> str:
    """One-time Authorization Code flow on this Mac; stores the refresh token outside the repo."""
    cid = secret("SPOTIFY_CLIENT_ID")
    state = pysecrets.token_urlsafe(16)
    u = urllib.parse.urlparse(REDIRECT_URI)
    result: dict = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write("Spotify authorised. You can close this tab.".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer((u.hostname, u.port or 80), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    url = f"{ACCOUNTS}/authorize?" + urllib.parse.urlencode(
        {"client_id": cid, "response_type": "code", "redirect_uri": REDIRECT_URI, "scope": SCOPES, "state": state})
    print(f"Opening browser for Spotify consent. If nothing opens, visit:\n{url}")
    webbrowser.open(url)
    for _ in range(300):
        if result:
            break
        time.sleep(1)
    srv.server_close()
    if result.get("state") != state or "code" not in result:
        raise SpotifyError(f"authorisation failed: {result}")
    r = requests.post(f"{ACCOUNTS}/api/token", headers={"Authorization": _basic()}, timeout=30,
                      data={"grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT_URI})
    if r.status_code != 200:
        raise SpotifyError(f"code exchange failed {r.status_code}: {r.text[:300]}")
    _save_token_cache({"refresh_token": r.json()["refresh_token"]})
    return str(TOKEN_CACHE)


__all__ = ["Spotify", "SpotifyError", "authorize_interactive", "SECRETS_FILE"]
