"""Concert archive: concerts/INDEX.md -> concerts/<year>/ -> concerts/<year>/<id>/.

Each concert directory holds plain text/JSON only:
  concert.json        facts confirmed from the orchestra's page (program order, versions, artists)
  status.json         pipeline stage state, notifications sent, discussion issue
  recordings.json     chosen recordings + rationale + Spotify track ids
  playlist.json       Spotify playlist link + read-back verification
  research.md         background research (facts / interpretation / uncertainty, sources)
  listening-guide.md  listening points tied to the chosen recordings
  discussion/         full ChatGPT discussion log (both sides) + optional summary
"""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .config import Config

STAGES = ["extract", "recordings", "spotify", "research", "guide", "issue"]


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s or "concert"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def read_json(p: Path, default=None):
    if not p.exists():
        return default
    return json.loads(p.read_text())


def write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if not p.exists() or p.read_text() != text:
        p.write_text(text)


@dataclass
class Concert:
    dir: Path

    @property
    def id(self) -> str:
        return self.dir.name

    @property
    def data(self) -> dict:
        return read_json(self.dir / "concert.json", {})

    def save_data(self, d: dict) -> None:
        write_json(self.dir / "concert.json", d)

    @property
    def status(self) -> dict:
        return read_json(self.dir / "status.json", {"stages": {}, "notifications": {}})

    def save_status(self, s: dict) -> None:
        write_json(self.dir / "status.json", s)

    @property
    def date(self) -> dt.date:
        return dt.date.fromisoformat(self.data["performances"][0]["date"])

    @property
    def title(self) -> str:
        return self.data.get("title", self.id)

    def stage(self, name: str) -> dict:
        return self.status["stages"].get(name, {"state": "pending"})

    def set_stage(self, name: str, state: str, **extra) -> None:
        s = self.status
        entry = {"state": state, "at": now_iso()}
        entry.update({k: v for k, v in extra.items() if v is not None})
        s["stages"][name] = entry
        from .partial_review import observe
        observe(s, name, state)
        self.save_status(s)

    def invalidate(self, *names: str) -> None:
        s = self.status
        s.pop("programme_review_at", None)
        for n in names:
            if n in s["stages"]:
                s["stages"][n]["state"] = "stale"
                s.get("partial_reviews", {}).pop(n, None)
        self.save_status(s)

    def path(self, *parts: str) -> Path:
        return self.dir.joinpath(*parts)


class Archive:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.root = cfg.concerts_dir
        self.root.mkdir(parents=True, exist_ok=True)

    def concerts(self, year: int | None = None) -> list[Concert]:
        out = []
        for p in sorted(self.root.glob("[0-9][0-9][0-9][0-9]/*/concert.json")):
            c = Concert(p.parent)
            if year is None or c.date.year == year:
                out.append(c)
        return sorted(out, key=lambda c: (c.date, c.id))

    def by_url(self, url: str) -> Concert | None:
        for c in self.concerts():
            if c.data.get("url", "").rstrip("/") == url.rstrip("/"):
                return c
        return None

    def get(self, ident: str) -> Concert:
        matches = [c for c in self.concerts() if c.id == ident or c.id.startswith(ident) or ident in c.id]
        if len(matches) != 1:
            raise SystemExit(f"concert '{ident}' matched {len(matches)} archives: {[c.id for c in matches]}")
        return matches[0]

    def create(self, date: dt.date, slug: str) -> Concert:
        d = self.root / str(date.year) / f"{date.isoformat()}-{slug}"
        d.mkdir(parents=True, exist_ok=True)
        return Concert(d)

    def rank_in_year(self, concert: Concert) -> int:
        same = self.concerts(concert.date.year)
        return [c.id for c in same].index(concert.id) + 1
