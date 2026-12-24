"""Configuration and secret loading.

Config, later files win: config.example.toml (defaults), orchestra.toml (which orchestra; committed),
$CM_CONFIG or config.toml (this computer; not committed).
Secrets: environment, plus ~/.config/concert-master/secrets.env if present.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
SECRETS_FILE = Path(os.environ.get("CM_SECRETS", Path.home() / ".config" / "concert-master" / "secrets.env"))


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if v == "":
            continue  # an empty value in config.toml means "use the default"
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_secrets_file(path: Path = SECRETS_FILE) -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing vars."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


@dataclass
class Config:
    raw: dict
    root: Path = field(default=REPO_ROOT)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.section("orchestra").get("timezone") or self.raw.get("timezone") or "UTC")

    @property
    def orchestra(self) -> dict:
        """The [orchestra] section with the optional names filled in."""
        o = dict(self.section("orchestra"))
        o["name"] = o.get("name") or "the orchestra"
        o["short_name"] = o.get("short_name") or o["name"]
        o["site_title"] = o.get("site_title") or f"{o['short_name']} Concert Companion"
        o["site_title_zh"] = o.get("site_title_zh") or f"{o['short_name']} 音乐会伴学"
        first = urlparse((o.get("listing_urls") or [""])[0])
        o["website"] = o.get("website") or (f"{first.scheme}://{first.netloc}/" if first.netloc else "")
        return o

    @property
    def concerts_dir(self) -> Path:
        return self.root / "concerts"

    @property
    def local_dir(self) -> Path:
        """Machine-local state that is not synced (gitignored)."""
        d = self.root / "local"
        d.mkdir(exist_ok=True)
        return d

    def section(self, name: str) -> dict:
        return self.raw.get(name, {})


def load_config(root: Path | None = None) -> Config:
    root = root or Path(os.environ.get("CM_ROOT", REPO_ROOT))
    load_secrets_file()
    base = tomllib.loads((REPO_ROOT / "config.example.toml").read_text())
    orchestra_path = Path(os.environ.get("CM_ORCHESTRA", root / "orchestra.toml"))
    if orchestra_path.exists():
        base = _deep_merge(base, tomllib.loads(orchestra_path.read_text()))
    cfg_path = Path(os.environ.get("CM_CONFIG", root / "config.toml"))
    if cfg_path.exists():
        base = _deep_merge(base, tomllib.loads(cfg_path.read_text()))
    return Config(raw=base, root=root)


def secret(name: str, required: bool = True) -> str | None:
    v = os.environ.get(name)
    if required and not v:
        raise MissingSecret(name)
    return v


class MissingSecret(RuntimeError):
    def __init__(self, name: str):
        super().__init__(f"missing secret {name}: set it in the environment or {SECRETS_FILE}")
        self.name = name
