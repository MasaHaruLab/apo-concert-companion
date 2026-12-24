"""Read-only local HTTP bridge for other local apps.

  GET /concerts/index.json                      all concerts (summary)
  GET /concerts/<year>/<id>/<file>              any archive file (research.md, listening-guide.md, ...)
  GET /api/concert/<id>                         one concert: summary + text of its main files

Bound to 127.0.0.1 only. Requests must name this local service as Host; an Origin,
when present, must be the same local origin. Files are served from concerts/ only.
"""
from __future__ import annotations

import json
import os
import mimetypes
import subprocess
import sys
import threading
import re
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import english
from .archive import Archive
from .config import Config
from .site import web_page

TEXT_FILES = ["README.md", "research.md", "listening-guide.md", "selection.md"]
# POST /api/season-check starts `cm run` (the only write action); GET /api/season-check reports progress.
# GET /  -> a small read-only viewer page (web/index.html) for demos or for embedding in another app.


class SeasonCheck:
    """Runs `cm run` (site check + process every upcoming concert) in the background, one at a time."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def _log(self, cfg: Config) -> Path:
        (cfg.local_dir / "logs").mkdir(exist_ok=True)
        return cfg.local_dir / "logs" / "season-check.log"

    def start(self, cfg: Config) -> dict:
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return {"state": "running", "note": "already running"}
            log = open(self._log(cfg), "w")
            # same command as the online button's GitHub workflow; redeploys the online copy when one is configured
            self.proc = subprocess.Popen([sys.executable, "-m", "concert_master.cli", "season-check", "--deploy"], cwd=str(cfg.root),
                                         stdout=log, stderr=subprocess.STDOUT)
            return {"state": "running"}

    def status(self, cfg: Config) -> dict:
        from . import season
        lines = self._log(cfg).read_text(errors="replace").splitlines()[-12:] if self._log(cfg).exists() else []
        last = season.public(season.last(cfg))
        if self.proc is None:
            return {"state": "idle", "log": lines, "last": last}
        code = self.proc.poll()
        return {"state": "running" if code is None else ("done" if code == 0 else "failed"), "exit_code": code,
                "log": lines, "last": last}


season_check = SeasonCheck()


_COLLECTION_ID = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]{1,100}$")


def local_request_allowed(host: str | None, origin: str | None, port: int) -> bool:
    """Accept only requests addressed to this loopback service and its own HTTP origin."""
    allowed_hosts = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
    if (host or "").lower() not in allowed_hosts:
        return False
    return origin is None or origin.lower() in {f"http://{item}" for item in allowed_hosts}


class CollectionWrite:
    """Local bridge for the CLI collection draft command; only localhost can call it."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.request_id: str | None = None
        self.concert_ids: list[str] = []
        self.lock = threading.Lock()

    def start(self, cfg: Config, ids: object) -> tuple[dict, int]:
        if not isinstance(ids, list) or not ids:
            return {"message": "请至少选择一场音乐会。"}, 400
        if len(ids) > 12 or any(not isinstance(x, str) or not _COLLECTION_ID.fullmatch(x) for x in ids):
            return {"message": "所选音乐会格式不正确。"}, 400
        if len(set(ids)) != len(ids):
            return {"message": "所选音乐会格式不正确。"}, 400
        known = {concert.id for concert in Archive(cfg).concerts()}
        if any(ident not in known for ident in ids):
            return {"message": "有场次不在当前乐季资料里，请刷新页面后重试。"}, 400
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return {"state": "already_running", "request_id": self.request_id}, 202
            self.request_id = str(uuid.uuid4())
            self.concert_ids = ids
            log_dir = cfg.local_dir / "logs"
            log_dir.mkdir(exist_ok=True)
            log = open(log_dir / "collection-write.log", "w")
            self.proc = subprocess.Popen([sys.executable, "-m", "concert_master.cli", "collection", *ids, "--draft"],
                                         cwd=str(cfg.root), stdout=log, stderr=subprocess.STDOUT,
                                         env={**os.environ, "CM_COLLECTION_REQUEST_ID": self.request_id})
            return {"state": "requested", "request_id": self.request_id}, 202

    def status(self, request_id: str | None = None, cfg: Config | None = None) -> dict:
        # A stale poll must not be shown the state of a later selection.
        if request_id is not None and request_id != self.request_id:
            return {"state": "result_expired", "request_id": request_id, "run": None}
        if self.proc is None:
            return {"state": "idle"}
        code = self.proc.poll()
        if code is None:
            state = "running"
        elif code != 0:
            state = "failed"
        else:
            if cfg is None:
                return {"state": "result_pending", "request_id": self.request_id}
            from .writing_lifecycle import fingerprint
            rows = [Archive(cfg).get(ident) for ident in self.concert_ids]
            progress = [row.status.get("article_workflow", {}) for row in rows]
            if not rows or any(p.get("request_id") != self.request_id or p.get("input_fingerprint") != fingerprint(c)
                               for c, p in zip(rows, progress)):
                state = "result_pending"
            elif all(p.get("state") == "sent_to_draft_box" for p in progress):
                state = "done"
            else:
                state = "result_pending"
        return {"state": state, "request_id": self.request_id}


collection_write = CollectionWrite()


def make_handler(cfg: Config):
    root = cfg.concerts_dir.resolve()

    class H(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False, indent=2).encode(), "application/json; charset=utf-8")

        def _local_origin_ok(self) -> bool:
            if not local_request_allowed(self.headers.get("Host"), self.headers.get("Origin"), self.server.server_port):
                self._json({"error": "请求来源无效"}, 403)
                return False
            return True

        def do_GET(self):  # noqa: N802
            if not self._local_origin_ok():
                return
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            if path in ("/", "/index.html"):
                return self._send(200, web_page(cfg).encode(), "text/html; charset=utf-8")
            if path.startswith("/static/"):
                f = Path(__file__).parent / "web" / path[len("/static/"):]
                if f.parent != Path(__file__).parent / "web" or not f.is_file() or f.suffix not in (".js", ".css"):
                    return self._json({"error": "not found"}, 404)
                return self._send(200, f.read_bytes(), "text/javascript; charset=utf-8" if f.suffix == ".js" else "text/css; charset=utf-8")
            if path in ("/concerts", "/concerts/"):
                path = "/concerts/index.json"
            if path == "/concerts/index.json" and (root / "index.json").is_file():
                idx, _ = english.localized_index(cfg.root, json.loads((root / "index.json").read_text()))
                return self._json(idx)
            if path == "/api/season-check":
                return self._json(season_check.status(cfg))
            if path == "/api/collection-write":
                request_id = parse_qs(parsed.query).get("request_id", [None])[0]
                return self._json(collection_write.status(request_id, cfg))
            if path.startswith("/api/concert/"):
                ident = path.rsplit("/", 1)[-1]
                try:
                    c = Archive(cfg).get(ident)
                except SystemExit as e:
                    return self._json({"error": str(e)}, 404)
                idx = json.loads((root / "index.json").read_text()) if (root / "index.json").exists() else {"concerts": []}
                idx, _ = english.localized_index(cfg.root, idx)
                summary = next((x for x in idx["concerts"] if x["id"] == c.id), {"id": c.id})
                texts = {f: c.path(f).read_text() for f in TEXT_FILES if c.path(f).exists()}
                disc = sorted(c.path("discussion").glob("*.md")) if c.path("discussion").exists() else []
                texts.update({f"discussion/{p.name}": p.read_text() for p in disc})
                meta = json.loads(c.path("meta.json").read_text()) if c.path("meta.json").exists() else {}
                return self._json({"concert": summary, "files": texts, "meta": meta, "english": english.edition(cfg.root, c.id, texts, meta)})
            if path.startswith("/concerts/"):
                target = (root / path[len("/concerts/"):]).resolve()
                if root not in target.parents and target != root or not target.is_file():
                    return self._json({"error": "not found"}, 404)
                ctype = mimetypes.guess_type(target.name)[0] or "text/plain"
                if target.suffix == ".md":
                    ctype = "text/markdown"
                return self._send(200, target.read_bytes(), f"{ctype}; charset=utf-8")
            return self._json({"error": "not found", "endpoints": ["/concerts/index.json", "/concerts/<year>/<id>/<file>", "/api/concert/<id>"]}, 404)

        def do_POST(self):  # noqa: N802 - the two explicitly controlled local write actions
            if not self._local_origin_ok():
                return
            if urlparse(self.path).path == "/api/season-check":
                return self._json(season_check.start(cfg))
            if urlparse(self.path).path != "/api/collection-write":
                return self._json({"error": "not found"}, 404)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
            except (ValueError, json.JSONDecodeError):
                return self._json({"message": "请重新选择要写入合集的音乐会。"}, 400)
            response, code = collection_write.start(cfg, body.get("concert_ids") if isinstance(body, dict) else None)
            return self._json(response, code)

        def do_OPTIONS(self):  # noqa: N802 - CORS preflight
            if not self._local_origin_ok():
                return
            self._send(204, b"", "text/plain")

        def log_message(self, *a):
            pass

    return H


def serve(cfg: Config, port: int = 8787) -> None:
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cfg))
    print(f"concert-master read-only API on http://127.0.0.1:{port}/concerts/index.json")
    srv.serve_forever()
