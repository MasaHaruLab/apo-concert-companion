"""Season monitor for the orchestra described in orchestra.toml.

Deterministic: discover concert URLs (listing pages, optionally sitemaps), fetch, normalise text,
hash for change detection, pre-filter by series label text.
Model: turn one changed page into structured facts (program order, versions, artists),
then cross-checked against the page text (series evidence must be a verbatim quote).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .archive import Archive, Concert, now_iso, read_json, slugify, write_json
from .config import Config
from .llm import LLM

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en;q=0.9,*;q=0.5",
}
FETCH_INTERVAL = 0.5  # seconds between two requests to the orchestra's site
DOWNSTREAM = ["recordings", "spotify", "research", "guide"]
CACHE_VERSION = 3  # bump when filtering/extraction rules change, so skipped pages are re-checked


def series_core(label: str) -> str:
    """Distinctive part of a series name: 'The New Zealand Herald Premier Series' -> 'premier series'."""
    words = _norm(label).split()
    return " ".join(words[-2:]) if len(words) >= 2 else " ".join(words)


def match_series(found: str | None, labels: list[str]) -> str | None:
    """Map a label as written on the page (e.g. 'NZ Herald Premier Series') to the configured one."""
    if not found:
        return None
    f = _norm(found)
    for lbl in labels:
        if _norm(lbl) == f or series_core(lbl) in f:
            return lbl
    return None


_last_fetch = 0.0


def http_get(url: str) -> str:
    global _last_fetch
    time.sleep(max(0.0, _last_fetch + FETCH_INTERVAL - time.monotonic()))
    _last_fetch = time.monotonic()
    r = requests.get(url, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return decoded(r)


def decoded(r: requests.Response) -> str:
    """The page text. Without a declared charset, requests assumes Latin-1 and garbles quotes and accents."""
    if "charset" not in r.headers.get("Content-Type", "").lower():
        try:
            return r.content.decode("utf-8")
        except UnicodeDecodeError:
            pass
    return r.text


def page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "iframe"]):
        t.decompose()
    # The site's own header goes; a header inside the article often holds the concert's dates.  So may a ticket form.
    for t in soup.select("header, footer, nav, form"):
        inside = t.find_parent(["main", "article"]) is not None
        if t.decomposed or (t.name == "header" and inside) or (t.name == "form" and inside and re.search(r"\d:\d\d", t.get_text(" "))):
            continue
        t.decompose()
    main = soup.find("main") or soup.body or soup
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in main.get_text("\n").splitlines()]
    return "\n".join(ln for ln in lines if ln)


NAV_HINT = re.compile(r"(^|[-_ ])(nav|menu|footer|mega|dropdown|offcanvas|mobile-menu|site-header)([-_ ]|$)", re.I)


def series_contexts(html: str, labels: list[str]) -> list[dict]:
    """Where each series name appears on the page, excluding site navigation/menus/footer.

    The concert's own series tag often sits in the event header, which page_text() drops,
    so this scans the whole document instead.
    """
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    cores = {series_core(lbl): lbl for lbl in labels}
    out, seen = [], set()
    for node in soup.find_all(string=True):
        txt = re.sub(r"\s+", " ", str(node)).strip()
        if not txt or len(txt) > 300:
            continue
        hit = next((lbl for core, lbl in cores.items() if core in _norm(txt)), None)
        if not hit:
            continue
        chain, in_nav = [], False
        for anc in list(node.parents)[:8]:
            if anc.name in (None, "[document]", "html", "body"):
                continue
            ident = " ".join(anc.get("class") or []) + " " + (anc.get("id") or "")
            if anc.name in ("nav", "footer") or NAV_HINT.search(ident) or anc.get("role") == "navigation":
                in_nav = True
                break
            chain.append(anc.name + ("." + ".".join(anc.get("class") or []) if anc.get("class") else ""))
        if in_nav:
            continue
        key = (hit, txt)
        if key not in seen:
            seen.add(key)
            out.append({"label": hit, "text": txt, "where": " < ".join(chain[:3])})
    return out


def json_ld_events(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and "Event" in str(it.get("@type", "")):
                out.append({k: it.get(k) for k in ("name", "startDate", "endDate", "location", "performer") if k in it})
    return out


def talk_facts(talk) -> dict | None:
    """The talk as the page can show it: one time as text, and no box at all when neither time nor speaker is known."""
    if not isinstance(talk, dict):
        return None
    time = talk.get("time")
    if isinstance(time, dict):  # one time per performance: the first one
        time = time[min(time)] if time else None
    time = time if isinstance(time, str) and time.strip() else None
    return {**talk, "time": time} if time or talk.get("speaker") else None


class ConcertPages:
    """Recognises one concert's page from the [orchestra].concert_pages patterns.

    "*" stands for any text within one path segment, "{season}" for a segment with a digit in it, such as 2627.
    """

    def __init__(self, patterns: list[str], base: str):
        self.rules = []
        for pattern in patterns:
            p = urlparse(pattern if "://" in pattern else urljoin(base, pattern))
            segments = [r"[^/]*\d[^/]*" if seg == "{season}" else r"[^/]+".join(re.escape(x) for x in seg.split("*"))
                        for seg in p.path.strip("/").split("/")]
            self.rules.append((_host(p.netloc), re.compile("^/" + "/".join(segments) + "/?$", re.I), p.path.endswith("/")))

    def match(self, url: str) -> str | None:
        """The canonical address (no query, no fragment), or None when this is not a concert page."""
        p = urlparse(url)
        host = _host(p.netloc)
        for want, path, slash in self.rules:
            if (host == want or host.endswith("." + want)) and path.match(p.path):
                return f"https://{p.netloc}{p.path.rstrip('/')}" + ("/" if slash else "")
        return None


def _host(netloc: str) -> str:
    return netloc.lower().split(":")[0].removeprefix("www.")


def concert_links(html: str, base: str, pages: ConcertPages) -> set[str]:
    soup = BeautifulSoup(html, "html.parser")
    found = (pages.match(urljoin(base, a["href"].strip())) for a in soup.find_all("a", href=True))
    return {u for u in found if u}


def sitemap_concert_links(base: str, pages: ConcertPages) -> set[str]:
    out: set[str] = set()
    seen: set[str] = set()
    queue = [f"{base}/sitemap_index.xml", f"{base}/wp-sitemap.xml", f"{base}/sitemap.xml"]
    while queue and len(seen) < 40:
        u = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            xml = http_get(u)
        except requests.RequestException:
            continue
        for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml):
            p = urlparse(loc)
            if loc.endswith(".xml") and ("concert" in loc or "sitemap" in p.path and "post" not in p.path):
                queue.append(loc)
            elif pages.match(loc):
                out.add(pages.match(loc))
    return out


def tracked_years(cfg: Config, today: dt.date) -> list[int]:
    ys = cfg.section("orchestra").get("years") or []
    return [int(y) for y in ys] or [today.year, today.year + 1]


EXTRACT_PROMPT = """You extract concert facts from a concert web page of {orchestra}.
Use ONLY the page text below (and the pre-concert talks page excerpt). Do not invent anything.

Rules:
- "series": the series label this concert itself is marked with on its page, copied exactly
{series_examples}, or null if the page does not
  mark it. Ignore labels that only appear in navigation, menus or "other concerts" teasers.
  "series_evidence": a short verbatim quote from the page text showing that label for this concert.
- "program": every work in performance order. Keep the work exactly as the page names it and record
  the specific version: complete work vs suite vs excerpt vs arrangement/orchestration
  (e.g. "Mussorgsky orch. Ravel" = orchestral version, "complete ballet" != suite).
  If the page does not state a version, use "as_listed" and explain in version_note what you
  would assume (e.g. "concerto, presumably complete").
- "artists": conductor, soloists, ensembles, with their role as written.
- "pre_concert_talk": from either page, speaker/time/venue for THIS concert if stated, else null. "time" is one "HH:MM", for the first performance.
- Dates as YYYY-MM-DD, times as 24h HH:MM, local time at the venue ({timezone}).
- If the same programme is given on several dates, list every date in "performances".

Also give Simplified Chinese renderings for a Chinese-speaking audience, using the standard Chinese names of
composers, works and musicians (e.g. 贝多芬《第四钢琴协奏曲》, 宁峰); transliterate names that have no established
Chinese form; never invent a Chinese name for a person.

Return only a JSON object in a ```json block with keys:
title, title_zh, series, series_evidence, performances[{{date,time,venue,venue_zh}}], artists[{{name,role,name_zh,role_zh}}],
program[{{order,composer,composer_zh,work,work_zh,orchestrator_or_arranger,version,version_note}}],
pre_concert_talk{{speaker,speaker_zh,time,venue,venue_zh,evidence}} or null, notes[].

JSON-LD found on page (may be empty): {jsonld}

Places outside site navigation where a series name appears (text, enclosing elements):
{series_ctx}

=== CONCERT PAGE {url} ===
{text}

=== PRE-CONCERT TALKS PAGE (excerpt) ===
{talks}
"""


class Monitor:
    def __init__(self, cfg: Config, archive: Archive, llm: LLM, log=print):
        self.cfg = cfg
        self.archive = archive
        self.llm = llm
        self.s = cfg.section("orchestra")
        self.cache_path = cfg.local_dir / "orchestra-pages.json"
        self.log = log

    @property
    def pages(self) -> ConcertPages:
        return ConcertPages(self.s.get("concert_pages") or [], self.cfg.orchestra["website"])

    def discover(self) -> list[str]:
        listings = self.s.get("listing_urls") or []
        if not listings or not self.s.get("concert_pages"):
            raise RuntimeError("orchestra.toml needs listing_urls and concert_pages")
        urls: set[str] = set()
        for listing in listings:
            urls |= concert_links(http_get(listing), listing, self.pages)
        if self.s.get("use_sitemap"):
            urls |= sitemap_concert_links(self.cfg.orchestra["website"].rstrip("/"), self.pages)
        urls |= set(self.s.get("explicit_urls") or [])
        # Keep URLs we already archive even if they drop off listings (changes still tracked).
        urls |= {c.data["url"] for c in self.archive.concerts() if c.data.get("url")}
        return sorted(urls)

    def talks_excerpt(self) -> str:
        if not self.s.get("talks_url"):
            return "(this orchestra has no separate page about talks)"
        try:
            return page_text(http_get(self.s["talks_url"]))[:30000]
        except requests.RequestException as e:
            return f"(talks page unavailable: {e})"

    def run(self, today: dt.date, force: bool = False, only_url: str | None = None, include_past: bool = False, new_only: bool = False,
            limit: int | None = None, saved_page: str | None = None) -> dict:
        cache = read_json(self.cache_path, {})
        series_labels = self.s.get("series") or []
        years = tracked_years(self.cfg, today)
        urls = [only_url] if only_url else self.discover()
        talks = None
        summary = {"seen": len(urls), "new": [], "changed": [], "skipped": 0, "errors": []}
        read = 0
        for url in urls:
            if limit is not None and read >= limit:
                summary["stopped_after"] = limit
                break
            selected = url in (self.s.get("explicit_urls") or [])
            archived = self.archive.by_url(url)
            if new_only and archived and archived.data.get("program"):
                summary["skipped"] += 1
                continue
            try:
                html = saved_page if saved_page is not None else http_get(url)
            except requests.RequestException as e:
                summary["errors"].append(f"{url}: {e}")
                continue
            text = page_text(html)
            h = hashlib.sha256(text.encode()).hexdigest()
            existing = self.archive.by_url(url)
            prev = cache.get(url, {})
            if not force and not (only_url and include_past) and prev.get("v") == CACHE_VERSION and prev.get("hash") == h and (existing or not prev.get("target")):
                summary["skipped"] += 1
                continue
            # Cheap deterministic filter before any model call. Concert pages often omit the year in the visible
            # date ("Thursday 13 August"), so the year is looked for in the whole document (JSON-LD, meta, links).
            # A single URL given explicitly is always extracted.
            if not existing and not only_url and not selected and (
                    bool(series_labels) and not any(series_core(lbl) in _norm(BeautifulSoup(html, "html.parser").get_text(" ")) for lbl in series_labels)
                    or not any(str(y) in html for y in years)):
                cache[url] = {"v": CACHE_VERSION, "hash": h, "target": False, "checked_at": now_iso()}
                summary["skipped"] += 1
                continue
            read += 1
            if talks is None:
                talks = self.talks_excerpt()
            try:
                facts = self.extract(url, html, text, talks)
            except Exception as e:  # noqa: BLE001 - one page must not block the season
                summary["errors"].append(f"{url}: extract failed: {e}")
                continue
            canonical = match_series(facts.get("series"), series_labels)
            if canonical:
                facts["series_as_written"], facts["series"] = facts.get("series"), canonical
            # Without a series list, every concert that names its works is followed.
            target = canonical is not None or selected or (not series_labels and bool(facts.get("program")))
            dates = [p.get("date") for p in facts.get("performances", []) if p.get("date")]
            cache[url] = {"v": CACHE_VERSION, "hash": h, "target": target, "checked_at": now_iso(), "dates": dates,
                          "series_found": facts.get("series_as_written") or facts.get("series"),
                          "series_contexts": facts.get("_series_contexts"), "notes": facts.get("notes")}
            explicit = selected or bool(only_url and include_past)  # the user named this concert: archive it
            if not dates:
                summary.setdefault("why_not", []).append(f"{url}: no performance date found on the page")
                continue
            if not target:
                if not explicit:
                    if not series_labels:
                        summary.setdefault("why_not", []).append(f"{url}: no works named on the page; add it to explicit_urls to keep it anyway")
                    continue
                facts["series"] = None
                facts.setdefault("notes", []).append(
                    f"added explicitly; series not confirmed on page (model said {cache[url]['series_found']!r}, "
                    f"markers {[c['text'] for c in facts.get('_series_contexts') or []]})")
            first = dt.date.fromisoformat(min(dates))
            if (first.year not in years and not explicit) or (first < today and not existing and not include_past):
                summary.setdefault("why_not", []).append(f"{url}: {first} outside tracked years or already past")
                continue
            result = self.upsert(url, facts, h, existing)
            if result:
                summary[result[0]].append(result[1])
        write_json(self.cache_path, cache)
        return summary

    def extract(self, url: str, html: str, text: str, talks: str) -> dict:
        followed = list(self.s.get("series") or [])
        labels = followed + (list(self.s.get("extra_series") or []) if url in (self.s.get("explicit_urls") or []) else [])
        ctx = series_contexts(html, labels)
        prompt = EXTRACT_PROMPT.format(url=url, text=text[:40000], talks=talks, orchestra=self.cfg.orchestra["name"],
                                       timezone=self.cfg.tz.key,
                                       series_examples=f" (e.g. {json.dumps(followed[:3], ensure_ascii=False)[1:-1]})" if followed else "",
                                       jsonld=json.dumps(json_ld_events(html))[:4000],
                                       series_ctx=json.dumps(ctx[:20], ensure_ascii=False))
        facts = self.llm.ask(prompt, kind="page_extract", research=False)
        if not followed:  # nothing to match against: keep the label only if the page really carries it
            label = _norm(facts.get("series") or "")
            if label and label not in _norm(BeautifulSoup(html, "html.parser").get_text(" ")):
                facts.setdefault("notes", []).append(f"series {facts['series']!r} not found on the page")
                facts["series"] = None
            facts["_series_contexts"] = []
            return self.preferred_performance(url, facts)
        found = {c["label"] for c in ctx}
        chosen = match_series(facts.get("series"), labels)
        if len(found) == 1:
            # Exactly one followed series is marked on the page outside navigation: that is the series.
            only = next(iter(found))
            if chosen and chosen != only:
                facts.setdefault("notes", []).append(f"model said {facts.get('series')!r}; page marks only {only!r}")
            facts["series"], facts["series_evidence"] = only, next(c["text"] for c in ctx if c["label"] == only)
        elif chosen and chosen in found:
            facts["series"] = chosen
        else:
            if facts.get("series"):
                facts.setdefault("notes", []).append(f"series {facts.get('series')!r} not supported by page markers {sorted(found)}")
            facts["series"] = None
        facts["_series_contexts"] = ctx[:6]
        return self.preferred_performance(url, facts)

    def preferred_performance(self, url: str, facts: dict) -> dict:
        date = self.cfg.section("performance_preferences").get(url)
        if not date:
            return facts
        performances = [p for p in facts.get("performances", []) if p.get("date") == date]
        if not performances:
            raise ValueError("the selected performance date is not confirmed in the concert facts")
        return {**facts, "performances": performances}

    def upsert(self, url: str, facts: dict, h: str, existing: Concert | None):
        facts = self.preferred_performance(url, facts)
        record = {
            "url": url,
            "title": facts.get("title"),
            "title_zh": facts.get("title_zh"),
            "series": facts.get("series"),
            "series_evidence": facts.get("series_evidence"),
            "performances": sorted(facts.get("performances", []), key=lambda p: (p.get("date") or "", p.get("time") or "")),
            "artists": facts.get("artists", []),
            "program": sorted(facts.get("program", []), key=lambda w: w.get("order", 0)),
            "pre_concert_talk": talk_facts(facts.get("pre_concert_talk")),
            "notes": facts.get("notes", []),
        }
        if existing is None:
            first = dt.date.fromisoformat(record["performances"][0]["date"])
            c = self.archive.create(first, slugify(urlparse(url).path.rstrip("/").split("/")[-1]))
            record.update(source={"fetched_at": now_iso(), "text_hash": h}, history=[{"at": now_iso(), "change": "created"}])
            c.save_data(record)
            c.set_stage("extract", "done")
            self.log(f"new concert: {c.id}")
            return ("new", c.id)
        old = existing.data
        changes = [k for k in ("performances", "artists", "program", "series", "pre_concert_talk") if _canon(old.get(k)) != _canon(record[k])]
        material = bool(set(changes) & {"program", "artists"}) and self.is_material_change(old, record)
        if set(changes) & {"program", "artists"} and not material:
            # Same works, versions, order and performers, only worded differently: keep downstream work.
            changes = [k for k in changes if k not in ("program", "artists")] + ["wording"]
        record.update(source={"fetched_at": now_iso(), "text_hash": h}, history=old.get("history", []))
        if changes:
            record["history"].append({"at": now_iso(), "change": "updated: " + ", ".join(changes),
                                      "before": {k: old.get(k) for k in changes}})
        existing.save_data(record)
        existing.set_stage("extract", "done")
        if material:
            existing.invalidate(*DOWNSTREAM)
            st = existing.status
            st["program_changed_at"] = now_iso()
            existing.save_status(st)
        if changes:
            self.log(f"changed concert: {existing.id}: {changes}")
            return ("changed", existing.id)
        return None


    def is_material_change(self, old: dict, new: dict) -> bool:
        prompt = SAME_PROMPT.format(old=json.dumps({k: old.get(k) for k in ("program", "artists", "notes")}, ensure_ascii=False),
                                    new=json.dumps({k: new.get(k) for k in ("program", "artists", "notes")}, ensure_ascii=False))
        try:
            return bool(self.llm.ask(prompt, kind="page_change_check", research=False).get("material_change", True))
        except Exception:  # noqa: BLE001 - when unsure, treat as a real change
            return True


SAME_PROMPT = """Two extractions of the same concert page. Is there a MATERIAL change: a different work, a different
version (complete vs suite, orchestration, revision), a different order, or a different performer?
Differences only in wording (full vs short composer name, catalogue numbers added, "No. 4" vs "No.4", role
written differently, extra notes) are NOT material.
Compare the facts across ALL fields: a performer or supporting ensemble already mentioned in OLD notes
and moved into NEW artists is not a new performer. Translation changes alone are not material.

OLD: {old}
NEW: {new}

Return only JSON in a ```json block: {{"material_change": true|false, "summary": "..."}}
"""


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", " ", s.lower()).strip()


def _canon(v) -> str:
    """Compare facts ignoring case/punctuation noise from re-extraction."""
    return _norm(json.dumps(v, sort_keys=True, ensure_ascii=False)) if v is not None else ""
