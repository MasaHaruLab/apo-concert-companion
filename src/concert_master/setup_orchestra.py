"""Point this copy at another orchestra (`cm new-orchestra`) and check the settings (`cm check-site`).

Neither command uses a model or needs a key.  `new-orchestra` moves the previous orchestra's
concerts to local/previous-orchestra/ instead of deleting them, then writes orchestra.toml.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import re
import shutil
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from . import indexer, orchestra
from .archive import Archive
from .config import Config, load_config

TEMPLATE = '''# Which orchestra this copy follows. This is the only file to change for another one.
# `cm check-site` tells you whether it is right, without using a model.

[orchestra]
# --- Needed ---
name = {name}
short_name = {short_name}
timezone = {timezone}
# The page (or pages) that list the season's concerts.
listing_urls = {listing_urls}
# What the address of one concert page looks like. "*" stands for the part that changes,
# "{{season}}" for a part with a number in it, such as 2627.
concert_pages = {concert_pages}

# --- Optional: which concerts ---
# Series to follow, as written on the concert pages. Empty = every concert that lists its works.
series = []
# Concerts to follow whatever their series (full addresses).
explicit_urls = []
# Concert years to track. Empty = this year and next.
years = []
# A page about pre-concert talks, if there is one.
talks_url = ""
# Also look in the site's sitemap. Only if the listing page misses concerts: it can be slow.
use_sitemap = false

# --- Optional: what the site says ---
# name_zh = ""                  # the Chinese page uses these; without them it shows the English names
# site_title = "My Concert Companion"
# site_title_zh = ""
# venue = ""
# venue_zh = ""
# The month a season starts. 9: "2026–27 Season". 1: "2027 Season".
season_start_month = {season_start_month}

# A concert given on several dates: the one you are going to.
# [performance_preferences]
# "https://www.example.org/concert/some-concert" = "2027-02-13"
'''
# "Apr 2", "April 2-4", "2 April", "4/2/2027", "2027-04-02": a day next to a month, or a date in numbers.
# A date followed by a year before 2000 belongs to the history of a work, not to the concert.
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATE = re.compile(rf"(?:\b{MONTH}\s+\d{{1,2}}\b|\b\d{{1,2}}\s+{MONTH}\b|\b\d{{1,4}}[/.-]\d{{1,2}}[/.-]\d{{1,4}}\b)(?!,?\s+1\d{{3}}\b)", re.I)
CHATGPT_FILES = ("SETUP.md", "SETUP.zh-CN.md", "project-instructions.md", "project-instructions.zh-CN.md")


def pattern_from_example(url: str) -> str:
    """'https://x.org/concerts/2627/mahler-1' -> '/concerts/{season}/*': the last part changes, and so does any part with a digit."""
    p = urlparse(url)
    parts = p.path.strip("/").split("/")
    if not p.netloc or not parts[-1]:
        raise SystemExit(f"--concert needs the full address of one concert's page, not {url!r}")
    parts = ["*" if i == len(parts) - 1 else "{season}" if re.search(r"\d", seg) else seg for i, seg in enumerate(parts)]
    return "/" + "/".join(parts) + ("/" if p.path.endswith("/") else "")


def new_orchestra(cfg: Config, *, name: str, short_name: str, timezone: str, listing: list[str], concert: list[str],
                  season_start_month: int = 9) -> dict:
    try:
        ZoneInfo(timezone)
    except Exception:  # noqa: BLE001 - zoneinfo raises several kinds
        raise SystemExit(f"unknown timezone {timezone!r}; use a name such as America/Chicago") from None
    if any(not urlparse(u).netloc for u in listing):
        raise SystemExit("--listing needs a full address starting with https://")
    if not 1 <= season_start_month <= 12:
        raise SystemExit("--season-start must be a month from 1 to 12")
    patterns = []
    for url in concert:
        pattern = pattern_from_example(url)
        if orchestra._host(urlparse(url).netloc) != orchestra._host(urlparse(listing[0]).netloc):
            pattern = f"https://{urlparse(url).netloc}{pattern}"
        patterns.append(pattern)
    before = cfg.orchestra
    kept = cfg.local_dir / "previous-orchestra" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    kept.mkdir(parents=True)
    moved = []
    for rel in ("concerts", "content/en", "local/orchestra-pages.json", "local/season-check.json", "local/season-window",
                "local/published-site", "local/english-baseline", "local/site"):
        source = cfg.root / rel
        if source.exists():
            (kept / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, kept / rel)
            moved.append(rel)
    target = cfg.root / "orchestra.toml"
    if target.exists():
        shutil.copy(target, kept / "orchestra.toml")
    text = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731 - JSON strings and lists are valid TOML
    target.write_text(TEMPLATE.format(name=text(name), short_name=text(short_name), timezone=text(timezone),
                                      listing_urls=text(listing), concert_pages=text(list(dict.fromkeys(patterns))),
                                      season_start_month=season_start_month))
    (cfg.root / "content/en").mkdir(parents=True)
    (cfg.root / "content/en/fields.json").write_text("{}\n")
    fresh = load_config(cfg.root)
    indexer.build(Archive(fresh))
    for file in CHATGPT_FILES:
        path = cfg.root / "chatgpt" / file
        if path.exists():
            body = path.read_text().replace(before["name"], name)
            body = re.sub(rf"(?<![A-Za-z]){re.escape(before['short_name'])}(?![A-Za-z])", lambda _: short_name, body)
            path.write_text(body)
    return {"orchestra": name, "concert_pages": patterns, "previous_concerts_moved_to": str(kept.relative_to(cfg.root)),
            "next": "cm check-site"}


def _shapes(html: str, base: str) -> list[str]:
    """The commonest link shapes on a listing page, to help fill in concert_pages."""
    host, groups = orchestra._host(urlparse(base).netloc), collections.defaultdict(set)
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        p = urlparse(urljoin(base, a["href"]))
        if orchestra._host(p.netloc) == host and p.path.count("/") > 1:
            groups[p.path.rstrip("/").rsplit("/", 1)[0]].add(p.path)
    top = sorted(groups.items(), key=lambda kv: -len(kv[1]))[:5]
    return [f"{len(v)} links like {sorted(v)[0]}" for _, v in top]


def check_site(cfg: Config, today: dt.date, say=print, sample: int = 3) -> bool:
    """Fetch the listing and a few concert pages and say in plain words what is wrong, if anything."""
    s, ok, refused = cfg.section("orchestra"), True, False

    def line(good: bool | None, text: str) -> None:
        nonlocal ok
        ok = ok and good is not False
        say(("✅ " if good else "❌ " if good is False else "⚠️  ") + text)

    say(f"{cfg.orchestra['name']} · {cfg.tz.key}")
    missing = [k for k in ("name", "timezone", "listing_urls", "concert_pages") if not s.get(k)]
    if missing:
        line(False, f"orchestra.toml has no {', '.join(missing)}")
        return False
    pages = orchestra.ConcertPages(s["concert_pages"], cfg.orchestra["website"])
    found: set[str] = set()
    for url in s["listing_urls"]:
        try:
            r = requests.get(url, headers=orchestra.HEADERS, timeout=60)
        except requests.RequestException as e:
            line(False, f"{url} could not be opened: {type(e).__name__}")
            continue
        if r.status_code != 200:
            refused = refused or r.status_code in (401, 403, 406, 429)
            line(False, f"{url} answered {r.status_code}." + (" The site refuses programs; see 'If the site cannot be read' in README.md."
                                                               if r.status_code in (401, 403, 406, 429) else " Check the address."))
            continue
        if not orchestra._host(urlparse(r.url).netloc).endswith(orchestra._host(urlparse(url).netloc)) or "waitingroom" in r.url:
            line(False, f"{url} sent us to {urlparse(r.url).netloc} (a waiting room or login page), so the listing cannot be read")
            continue
        links = orchestra.concert_links(r.text, r.url, pages)
        found |= links
        if links:
            line(True, f"{len(links)} concert pages listed on {url}")
        else:
            # Not a fault when the concerts are given one by one.
            line(None if s.get("explicit_urls") else False, f"no link on {url} looks like {s['concert_pages']}")
            for shape in _shapes(r.text, r.url):
                say(f"     this page has {shape}")
            say("     If none of these is a concert, the site fills its list in the browser; "
                "try another listing page, or add concerts one by one (README.md).")
    found |= set(s.get("explicit_urls") or [])
    years, labels = orchestra.tracked_years(cfg, today), s.get("series") or []
    # Spread the samples over the listing instead of taking neighbours.
    ordered = sorted(found)
    chosen = ordered[:: max(1, len(ordered) // sample)][:sample]
    for url in chosen:
        try:
            html = orchestra.http_get(url)
        except requests.RequestException as e:
            blocked = getattr(e.response, "status_code", None) in (401, 403, 406, 429)
            refused = refused or blocked
            line(False, f"{url}: {e}" + (" The site refuses programs; see 'If the site cannot be read' in README.md." if blocked else ""))
            continue
        soup = BeautifulSoup(html, "html.parser")
        title = soup.h1 or soup.title
        words = len(orchestra.page_text(html).split())
        whole = orchestra._norm(soup.get_text(" "))
        heading = " ".join(title.get_text(" ").split())[:90] if title else "(none)"
        say(f"   {url}\n     title: {heading} · {words} words")
        if words < 80:
            line(False, "almost no text on this page: the site fills it in the browser, so it cannot be read directly")
        elif not any(str(y) in html for y in years):
            line(None, f"none of the years {years} is on this page; it will be skipped")
        elif labels and not any(orchestra.series_core(lbl) in whole for lbl in labels):
            line(None, "none of your series names is on this page; it will be skipped")
        elif not DATE.search(orchestra.page_text(html)) and not orchestra.json_ld_events(html):
            line(None, "readable, but no performance date is on it: the site fills the dates in the browser. "
                       "Save the page from your browser and read that; see 'If the site cannot be read' in README.md.")
        else:
            line(True, "readable")
    if chosen:
        say("\nCheck the titles above. If one is not a concert, the concert address you gave was another kind of page: "
            "run `cm new-orchestra` again with the address of a real concert.")
    say("\nNext: `cm monitor --limit 3` reads three concerts with your model. Compare them with the orchestra's pages, "
        "then run `cm monitor` for the rest." if ok else
        "\nThe site refuses programs, so changing orchestra.toml will not help. Save the pages from your browser; "
        "see 'If the site cannot be read' in README.md." if refused else "\nFix the ❌ lines in orchestra.toml and run `cm check-site` again.")
    return ok
