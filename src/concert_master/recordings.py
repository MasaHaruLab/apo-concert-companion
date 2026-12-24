"""Recording research -> Spotify matching -> evidence check -> playlist -> read-back verification.

Goal of a choice: one main recording per work that is moving AND lets the listener follow phrasing,
voice-leading between parts, structural development and emotional change, so repeated listening moves
from being moved to understanding why.

1. Model + web: up to five *verified* candidates per work (unverified ones kept apart as leads), each
   with a comparative reason, plus the exact version spec of the work being performed.
2. Spotify: the model maps the release's tracks onto the work's sections. The program enforces what must
   hold (identity of release, every section covered once, playback order, every track playable) and turns
   heuristics (track gaps, track count, duration, missing performer names) into warnings.
3. Warnings trigger an automatic evidence check (model + web): confirmed -> pass, conflict -> reject,
   unknown -> insufficient. Insufficient never counts as pass.
4. Playlist in program order, read back track by track, allowing Spotify relinking only when the
   returned track is the same recording (title, duration, artists).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import unicodedata

from .archive import Archive, Concert, now_iso, read_json, write_json
from .config import Config
from .llm import LLM
from .spotify import Spotify, SpotifyError, SpotifyRateLimited

RESEARCH_PROMPT = """You are choosing recordings for a listener preparing for a live concert.

What "suitable for serious advance listening" means for this listener:
Prefer excellent recordings that are emotionally compelling AND make phrasing, the dialogue between parts,
structural development and changes of mood clearly audible, so that repeated listening leads from being
moved to gradually understanding why. Clear does not mean bland, cautious or "for beginners": do not exclude
strongly characterful, high-tension performances; equally, do not pick a version just because it is called
the most exciting without asking whether it rewards repeated, attentive listening. Recording quality means
being able to hear instruments answering each other, layers inside the strings, fine dynamic and colour
changes - not just low noise or a big glossy sound. Do not presume a preference for modern, historical or
period-instrument recordings; when interpretations are equally convincing, prefer the one where detail is
clearer. Label size is not a criterion; prefer releases whose identity is clear and verifiable (label,
catalogue number, recording date/venue). If tonight's performers made a fitting recording, treat it only
as a tie-breaker between equally suitable candidates (to get to know their voice), not as a preview.

Ground the ranking in critical judgement, not in whatever ranks high in a web search, and weigh it together
with the performance itself, recording clarity and completeness. Look first for comparative surveys that weigh
many recordings against each other: BBC Radio 3 "Building a Library" / Record Review, the Gramophone Collection
and Gramophone reviews/awards, BBC Music Magazine reviews and its Building a Library column, Presto Music and
MusicWeb International reviews, Diapason, Fanfare, American Record Guide, Classics Today, and critics in major
newspapers (Guardian, Telegraph, Times, New York Times, Financial Times), The Arts Desk, Limelight. Retail product
copy, label marketing, forums and blogs do not count. Every candidate needs at least one review that judges THIS
recording; where several exist, weigh where they agree or disagree instead of following one critic. Use
label/orchestra pages only to confirm identity (dates, catalogue number). Do NOT take the first search hit.
The choice must be a real comparison for this listener, never a fallback to whatever was found.

Concert: {title} on {date} ({series}), performers: {artists}
Program in order:
{program}

For EACH work return:
1. "spec": the recording identity to evaluate: composer, work (title, key, catalogue no.), version (complete ballet,
   suite, orchestration by X, original/revised version...), "movements": ordered list of SHORT names of the
   movements or sections a complete performance must contain (names only, no explanations; use [] when the work
   has no stable list of sections, e.g. a continuous ballet whose numbering differs between editions), "typical_duration_min": [low, high] for complete performances
   of THIS recording identity, "version_notes": known variants that change length or content (e.g. composer's revised
   version, cuts), so a different length can be interpreted. When movements is [], also return "structure":
   {{"kind":"continuous", "source":{{"title":"", "url":""}}, "note":""}} from a source that actually identifies
   the work as continuous; never infer continuous form from an empty list. Return "duration_evidence":
   {{"range_min": number, "range_max": number, "source":{{"title":"", "url":""}}}} when a source supports the range.
   The official listing may say live version unknown. In that case, identify a complete recording of the named work,
   but do not claim it is equivalent to an unpublished live edition.
2. "candidates": UP TO FIVE recordings, ranked, only ones whose identity you verified from a source. Never pad
   the list. Each: conductor, orchestra, soloists[], label, catalogue_no, recorded (year or date), venue,
   release_title, "why": 2-3 sentences answering why this ranks above the next candidate, what it helps this
   listener hear and understand in this work, and what the trade-off is. When citing critics, say it is their
   judgement (you have not listened to the whole recording yourself). Write it for the listener: never mention
   evidence thresholds, ranking eligibility, verification status or that something needs further checking. "sources"[{{title,url,publication,critic,
   kind ("comparative survey" | "review" | "award" | "identity"), "judgement" (one line: what they said)}}]
   with the URL of the actual page,
   "completeness_risk", "spotify_queries" (2-3 short search strings).
3. "leads": promising recordings whose identity is unverified or that no review judges (same fields,
   plus "what_is_unverified"); never ranked.

Return only JSON in a ```json block: {{"works":[{{"order":n,"spec":{{...}},"candidates":[...],"leads":[...]}}]}}
"""

MATCH_PROMPT = """Identify, on Spotify, the release of ONE specific recording and the tracks that make up the work.

Work spec (version being performed, ordered sections): {spec}
Wanted recording (performers, label, date): {cand}

Candidate Spotify albums (tracks as disc-track, title, duration, artists):
{albums}

Rules:
- Pick the album that is this recording (same soloist(s), conductor and orchestra, same performance). If an
  album shows only some of the names, say what is and is not shown; never substitute a recording by the same
  soloist with a different conductor/orchestra, or vice versa.
- Choose the tracks that form the complete work in playback order; a section may be split over several tracks,
  or several sections may share a track. Exclude other works, suites or excerpts.
- Map every section in spec.movements to its track(s) in "coverage".
- If no album is this recording with the complete work, return null for "match".

Return only JSON in a ```json block:
{{"match": {{"album_id": "...", "tracks": [[disc, track], ...],
             "coverage": [{{"section": "<name from spec.movements>", "tracks": [[disc, track], ...]}}],
             "performers_shown": ["..."], "performers_not_shown": ["..."], "reason": "..."}} or null}}
"""

EVIDENCE_PROMPT = """Verify a proposed Spotify selection for a recording. Use web search (label/orchestra pages,
discographies, official track lists with timings, reviews). Decide only from evidence.

Work spec: {spec}
Wanted recording: {cand}
Spotify release: {album}
Selected tracks (playback order): {tracks}
Open questions raised by automatic checks: {warnings}

You MUST search and cite at least one source you actually opened, never Wikipedia (label/orchestra page, discography, review with
track list). "confirmed" or "conflict" without a cited source is not allowed: answer "unknown" instead.

Answer: is this release the wanted recording, with the recording identity requested in Work spec, and are all
required sections complete and in order? Check the selected recording's version and completeness, not an
unpublished concert edition. If ``live_version.status`` is "unknown", say that the live edition cannot be
compared from the official listing; do not call that absence a conflict. If it is "confirmed", a cited,
real difference between the release and that official version is a conflict. A suite, excerpt, cut, wrong
authorised version, or a missing required section is a conflict regardless of live-version status.

Return only JSON in a ```json block:
{{"verdict": "confirmed" | "conflict" | "unknown", "findings": "2-4 sentences", "sources": [{{"title":"","url":""}}]}}
"""


# e.g. "2027.10.15 Beethoven's Piano No. 4 No.01"
DEFAULT_NAME_TEMPLATE = "{ymd} {name} No.{seq}"
RETRY_DAYS = 3  # how often an unresolved work is searched again
CRITERIA_VERSION = 2  # bump only when existing concerts should be redone; new research always uses current rules
# v2: the current selection standard; unresolved works are researched and matched once more.
SELECTION_POLICY = "prelisten-identity-v2"
DEMO_NAME_TEMPLATE = "{ymd} {name} test demo v{criteria_v}"
REFERENCE_QUERY_LIMIT = 4
REFERENCE_CANDIDATE_LIMIT = 12
ALBUM_OVERRIDE_POLICY = "user-prelisten-album-v1"
REFERENCE_PREFERENCE_POLICY = "reference-preference-v1"
ORCH_STOP = {"orchestra", "symphony", "philharmonic", "philharmonia", "chamber", "of", "the", "and", "orchestre",
             "national", "de", "la", "radio", "sinfonieorchester", "orchester", "ensemble", "so", "po"}


class ReferencePlaylistBlocked(RuntimeError):
    """No readable existing playlist matched the requested listening reference."""

    def __init__(self, reason: str, diagnostic: dict):
        self.reason = reason
        self.diagnostic = diagnostic
        super().__init__(
            "The reference playlist is not readable with this account, so it could not be checked; no empty or substitute playlist was created"
            if reason == "permission_blocked"
            else "No usable version of the reference playlist was found; no empty or substitute playlist was created"
        )


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("name", "title", "work", "composer"):
            if isinstance(value.get(key), str):
                return value[key]
    if value is None:
        return ""
    raise ValueError("recording identity needs a name or title string")


def _canonical_performers(cands: list[dict]) -> None:
    """Research may name performers as {"name": ...} objects; keep plain strings."""
    for cand in cands:
        for key in ("conductor", "orchestra"):
            cand[key] = _text(cand.get(key))
        cand["soloists"] = [_text(n) for n in cand.get("soloists") or []]


def _catalogue_title(value) -> str:
    """Keep the named work, dropping parenthetical/year explanatory tails only."""
    return re.split(r"\s*(?:\(|—)\s*", _text(value), maxsplit=1)[0].strip()


def _norm(s: str) -> str:
    s = _text(s)
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def _surnames(cand: dict) -> list[str]:
    out = []
    for n in [cand.get("conductor") or ""] + list(cand.get("soloists") or []):
        parts = _norm(n).split()
        if parts and len(parts[-1]) > 2:
            out.append(parts[-1])
    return out


def _performer_keys(cand: dict) -> dict[str, list[str]]:
    """Each named performer -> tokens that should appear in Spotify metadata."""
    keys = {}
    for n in [cand.get("conductor")] + list(cand.get("soloists") or []):
        n = _text(n)
        parts = _norm(n or "").split()
        if parts:
            keys[n] = [parts[-1]]
    orch = _text(cand.get("orchestra"))
    if orch:
        toks = [t for t in _norm(orch).split() if t not in ORCH_STOP and len(t) > 2]
        if toks:
            keys[orch] = toks
    return keys


def _source_url(value: dict | None) -> str:
    """Return a cited source URL from the compact research structures."""
    if not isinstance(value, dict):
        return ""
    source = value.get("source")
    if isinstance(source, dict):
        return str(source.get("url") or "")
    return str(value.get("source_url") or "")


def _source_verified(value: dict | None) -> bool:
    if not isinstance(value, dict):
        return False
    source = value.get("source")
    return isinstance(source, dict) and str(source.get("url") or "").startswith("http") and source.get("verified") is True


def validate_structure_evidence(works: list[dict], check_url=None) -> None:
    """Mark structural and duration sources only after the App has checked their URLs."""
    if check_url is None:
        check_url = url_alive
    cache: dict[str, bool] = {}
    for work in works:
        spec = work.get("spec") or {}
        for key in ("structure", "duration_evidence"):
            value = spec.get(key)
            if not isinstance(value, dict) or not isinstance(value.get("source"), dict):
                continue
            source = value["source"]
            url = str(source.get("url") or "")
            if not url.startswith("http"):
                source["verified"] = False
                continue
            if url not in cache:
                try:
                    cache[url] = bool(check_url(url))
                except Exception:
                    cache[url] = False
            source["verified"] = cache[url]


def _official_live_version(program_work: dict | None) -> dict:
    version = str((program_work or {}).get("version") or "").strip()
    if version and version != "as_listed":
        return {"status": "confirmed", "official_version": version}
    return {"status": "unknown", "reason": "official programme does not state an exact live version"}


def normalize_research_structure(works: list[dict], program: list[dict], check_url=None) -> None:
    """Attach App-derived live-version status and URL-checked structural evidence to research output."""
    if check_url is None:
        check_url = url_alive
    programme_by_order = {row.get("order"): row for row in program}
    for work in works:
        spec = work.setdefault("spec", {})
        spec["live_version"] = _official_live_version(programme_by_order.get(work.get("order")))
        structure = spec.get("structure") if isinstance(spec.get("structure"), dict) else {}
        kind = structure.get("kind")
        if kind not in {"continuous", "sectioned"}:
            kind = "sectioned" if spec.get("movements") else "unknown"
        structure["kind"] = kind
        spec["structure"] = structure
        spec["structure_required"] = True
        spec["selection_policy"] = SELECTION_POLICY
    validate_structure_evidence(works, check_url=check_url)


def needs_policy_research_refresh(work: dict) -> bool:
    """One bounded policy refresh for unresolved works whose named candidates are absent from Spotify."""
    if (work.get("chosen") or {}).get("status") == "pass" or (work.get("policy_research") or {}).get("policy") == SELECTION_POLICY:
        return False
    spec = work.get("spec") or {}
    # Legacy unresolved research predates source-backed structure. Re-research it once;
    # successful historical choices are returned above and therefore never reopened.
    if spec.get("selection_policy") != SELECTION_POLICY or not spec.get("structure_required"):
        return True
    candidates = (work.get("candidates") or []) + (work.get("leads") or [])
    if not candidates:
        return True
    attempts = work.get("attempts") or []
    return bool(attempts) and all(
        row.get("status") == "reject"
        and any("not found" in str(item).casefold() or "no spotify results" in str(item).casefold()
                for item in row.get("failures") or [])
        for row in attempts
    )


def check_selection(spec: dict, cand: dict, album: dict, tracks: list[dict], coverage: list[dict] | None) -> tuple[list[str], list[str]]:
    """Return (failures, warnings). Failures reject; warnings need evidence before the choice can pass."""
    fails, warns = [], []
    if not tracks:
        return ["no tracks selected"], warns
    keys = [(t["disc_number"], t["track_number"]) for t in tracks]
    if len(set(keys)) != len(keys):
        fails.append("a track is selected twice")
    if keys != sorted(keys):
        fails.append("tracks are not in the release's playback order (disc, track)")
    for a, b in zip(keys, keys[1:]):
        if a[0] == b[0] and b[1] != a[1] + 1:
            warns.append(f"track numbers jump from {a} to {b}: possible missing section")
    sections = spec.get("movements") or []
    if any(not isinstance(m, str) or len(m) > 80 for m in sections):
        sections = []  # prose instead of section names: not usable as a checklist
    if not sections:
        structure = spec.get("structure") or {}
        required = bool(spec.get("structure_required"))
        continuous = structure.get("kind") == "continuous" and _source_verified(structure)
        # Missing structural sources trigger cited evidence (warnings), not rejection: under the
        # 10-06 selection standard an anomaly is checked first and only a confirmed mismatch rejects.
        if required and not continuous:
            warns.append("no source-backed section list or continuous structure: confirm from a cited source "
                         "that this release holds the complete work")
        elif required and not _source_verified(spec.get("duration_evidence")):
            warns.append("continuous work without a sourced duration range: confirm from a cited source "
                         "that this release holds the complete work")
        elif not required:
            warns.append("no reliable section list: completeness rests on duration and the release's track list")
    if sections:
        cov = coverage or []
        named = [x.get("section") for x in cov]
        # Walk the work's sections in order; repeated names (e.g. each Promenade) are matched positionally.
        pos, matched, out_of_order = 0, set(), []
        normed = [_norm(x).strip() for x in sections]
        for n in named:
            n = _norm(n or "").strip()
            nxt = next((i for i in range(pos, len(normed)) if normed[i] == n), None)
            if nxt is None:
                if n in normed:
                    out_of_order.append(n)
                continue
            matched.add(nxt)
            pos = nxt + 1
        missing = [m for i, m in enumerate(sections) if i not in matched]
        if out_of_order:
            fails.append(f"sections not in the work's order: {out_of_order}")
        if missing:
            fails.append(f"sections not covered: {missing}")
        assigned = [tuple(k) for x in cov for k in x.get("tracks", [])]
        if sorted(assigned) != sorted(keys):
            warns.append("coverage map does not account for each selected track exactly once")
        # Track count vs section count is not checked: releases split or merge sections; the map decides.
    duration = spec.get("duration_evidence") or {}
    if _source_verified(duration):
        rng = [duration.get("range_min"), duration.get("range_max")]
    else:
        rng = spec.get("typical_duration_min") or []
    total_min = sum(t["duration_ms"] for t in tracks) / 60000
    if len(rng) == 2 and rng[0] and rng[1] and not float(rng[0]) <= total_min <= float(rng[1]):
        warns.append(f"total {total_min:.1f} min outside typical {rng[0]}-{rng[1]} min: check version and official track list")
    unplayable = [t["name"] for t in tracks if t.get("is_playable") is False]
    if unplayable:
        fails.append(f"not playable on this account: {unplayable[:3]}")
    unknown = [t["name"] for t in tracks if "is_playable" not in t]
    if unknown:
        warns.append(f"playability not reported for {len(unknown)} track(s)")
    meta = _norm(" ".join([a["name"] for a in album.get("artists") or []] + [album.get("name") or ""]
                          + [a["name"] for t in tracks for a in t.get("artists") or []]))
    words = set(meta.split())
    absent = [name for name, toks in _performer_keys(cand).items() if not all(t in words for t in toks)]
    if absent:
        warns.append(f"not shown in Spotify metadata: {absent}")
    return fails, warns


def same_recording(a: dict, b: dict) -> bool:
    """Relinked track is acceptable only if it is evidently the same recording."""
    if not a or not b:
        return False
    names = lambda t: {_norm(x["name"]).strip() for x in t.get("artists") or []}  # noqa: E731
    return (_norm(a.get("name", "")).strip() == _norm(b.get("name", "")).strip()
            and abs(a.get("duration_ms", 0) - b.get("duration_ms", 0)) <= 3000
            and (not names(a) or not names(b) or names(a) == names(b)))


def _compact_tracks(album: dict, tracks: list[dict]) -> str:
    head = f"album_id={album['id']} | {album.get('name')} | {', '.join(a['name'] for a in album.get('artists') or [])} | {album.get('release_date', '')} | {album.get('label', '')}"
    rows = [f"  {t['disc_number']}-{t['track_number']} {t['name']} ({t['duration_ms'] // 60000}:{t['duration_ms'] // 1000 % 60:02d}) [{', '.join(a['name'] for a in t.get('artists') or [])}]" for t in tracks]
    return head + "\n" + "\n".join(rows)


def archive_previous_selection(c: Concert) -> str | None:
    """Keep files made under older selection criteria as *.v<N> before redoing them. Returns the label."""
    rec = read_json(c.path("recordings.json"))
    if not rec or rec.get("criteria") == CRITERIA_VERSION:
        return None
    label = f"v{(rec.get('criteria') or 1) - 1}"  # criteria 1 (unversioned) -> v0
    import shutil
    for f in ("recordings.json", "playlist.json", "listening-guide.md"):
        src = c.path(f)
        if src.exists():
            stem, dot, ext = f.partition(".")
            dst = c.path(f"{stem}.{label}.{ext}")
            if not dst.exists():
                shutil.copy2(src, dst)
    return label


# Review publications whose judgements count as evidence (domain -> name).  The current
# selection standard names Gramophone, BBC Music Magazine, Presto and MusicWeb as authoritative; reviews
# are one basis next to the performance itself, recording clarity and completeness.  Retail product copy,
# label marketing, forums and blogs may be cited but never count.
PRO_CRITICS = {
    "musicweb-international.com": "MusicWeb International", "prestomusic.com": "Presto Music",
    "thestrad.com": "The Strad", "classicalsource.com": "The Classical Source", "scherzo.es": "Scherzo",
    "klassik-heute.com": "Klassik Heute", "klassik-heute.de": "Klassik Heute", "fmq.fi": "Finnish Music Quarterly",
    "hifinews.com": "Hi-Fi News", "washingtonpost.com": "The Washington Post", "irishtimes.com": "The Irish Times",
    "theabsolutesound.com": "The Absolute Sound", "clevelandclassical.com": "ClevelandClassical",
    "gramophone.co.uk": "Gramophone", "bbc.co.uk": "BBC Radio 3", "classical-music.com": "BBC Music Magazine",
    "diapasonmag.fr": "Diapason", "fanfarearchive.com": "Fanfare", "fanfaremag.com": "Fanfare",
    "americanrecordguide.com": "American Record Guide", "classicstoday.com": "Classics Today",
    "theguardian.com": "The Guardian", "telegraph.co.uk": "The Telegraph", "thetimes.co.uk": "The Times",
    "thetimes.com": "The Times", "nytimes.com": "The New York Times", "ft.com": "Financial Times",
    "theartsdesk.com": "The Arts Desk", "limelightmagazine.com.au": "Limelight", "pizzicato.lu": "Pizzicato",
    "operanews.com": "Opera News", "opera.co.uk": "Opera", "theoperacritic.com": "The Opera Critic",
}
MIN_PRO_SOURCES = 1  # at least one checked review; the reasons must still compare and weigh


def publication_of(url: str) -> str | None:
    from urllib.parse import urlparse
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    for dom, name in PRO_CRITICS.items():
        if host == dom or host.endswith("." + dom):
            return name
    return None


def url_alive(url: str) -> bool:
    """A cited page must exist. Bot walls (401/403/429) count as existing; 404/410 or no host do not."""
    import requests
    from .orchestra import HEADERS
    try:
        r = requests.get(url, headers=HEADERS, timeout=20, allow_redirects=True)
        return r.status_code not in (404, 410)
    except requests.RequestException:
        return False


def enforce_professional_sources(works: list[dict], check_url=url_alive) -> None:
    """Keep as candidates recordings judged by >= MIN_PRO_SOURCES review publications whose cited pages
    exist; recordings with no checked review at all become leads (never ranked)."""
    cache: dict[str, bool] = {}
    for w in works:
        kept = []
        for cand in w.get("candidates") or []:
            pubs, dead = set(), []
            for s in cand.get("sources") or []:
                url = s.get("url") or ""
                pub = publication_of(url)
                if not pub or (s.get("kind") == "identity"):
                    continue
                if url not in cache:
                    cache[url] = check_url(url)
                if cache[url]:
                    pubs.add(pub)
                else:
                    dead.append(url)
            cand["professional_sources"] = sorted(pubs)
            if dead:
                cand["dead_links"] = dead
            if len(pubs) >= MIN_PRO_SOURCES:
                kept.append(cand)
            else:
                cand["what_is_unverified"] = "no review with a working link"
                w.setdefault("leads", []).append(cand)
        w["candidates"] = kept


class RecordingPipeline:
    def __init__(self, cfg: Config, archive: Archive, llm: LLM, sp: Spotify | None = None, log=print):
        self.cfg, self.archive, self.llm, self.log = cfg, archive, llm, log
        self._sp = sp
        self.retry_now = False  # set by `cm run --force` / explicit runs to ignore the retry interval

    @property
    def sp(self) -> Spotify:
        if self._sp is None:
            self._sp = Spotify(cooldown_path=self.cfg.local_dir / "spotify-cooldown.json")
        return self._sp

    # ---- step 1: research ---------------------------------------------------
    def research(self, c: Concert) -> dict:
        d = c.data
        prog = "\n".join(f"{w['order']}. {w['composer']} — {w['work']}"
                         + (f" (orch./arr. {w['orchestrator_or_arranger']})" if w.get("orchestrator_or_arranger") else "")
                         + f" [version: {w.get('version')}; {w.get('version_note') or ''}]" for w in d["program"])
        artists = "; ".join(f"{a['name']} ({a.get('role')})" for a in d.get("artists", []))
        prompt = RESEARCH_PROMPT.format(title=d["title"], date=d["performances"][0]["date"], series=d.get("series"), artists=artists, program=prog)
        res = self.llm.ask(prompt, kind="recording_research", research=True)
        normalize_research_structure(res["works"], d["program"])
        enforce_professional_sources(res["works"])
        out = {"researched_at": now_iso(), "program_hash": _program_hash(d), "criteria": CRITERIA_VERSION, "works": res["works"]}
        write_json(c.path("recordings.json"), out)
        return out

    def _refresh_unresolved_work_for_policy(self, c: Concert, work: dict) -> dict:
        """Research one unresolved work once under the source-backed identity policy.

        This preserves prior attempts as audit history and deliberately never touches a
        chosen recording.  It is called only after ``needs_policy_research_refresh``.
        """
        order = work.get("order")
        programme_work, researched = self._research_one(c, order)
        prior = {
            "policy": SELECTION_POLICY,
            "at": now_iso(),
            "prior_research": {
                "spec": work.get("spec") or {},
                "candidates": work.get("candidates") or [],
                "leads": work.get("leads") or [],
                "attempts": work.get("attempts") or [],
            },
        }
        history = list(work.get("policy_research_history") or []) + [prior]
        if researched is None:
            # A malformed research response is a bounded failed refresh, never a reason
            # to erase previously collected candidates or invent a replacement.
            refreshed = json.loads(json.dumps(work))
            normalize_research_structure([refreshed], [programme_work])
            refreshed["policy_research"] = {"policy": SELECTION_POLICY, "at": prior["at"], "outcome": "no_matching_work"}
            refreshed["policy_research_history"] = history
            return refreshed
        normalize_research_structure([researched], [programme_work])
        enforce_professional_sources([researched])
        researched["policy_research"] = {"policy": SELECTION_POLICY, "at": prior["at"], "outcome": "refreshed"}
        researched["policy_research_history"] = history
        researched["chosen"] = None
        researched["attempts"] = []
        researched.pop("last_try", None)
        return researched

    def _research_one(self, c: Concert, order) -> tuple[dict, dict | None]:
        """Research a single programme work with the current prompt; None when the reply lacks it."""
        d = c.data
        programme_work = next((row for row in d["program"] if row.get("order") == order), None)
        if programme_work is None:
            raise ValueError(f"recording research work {order!r} is absent from the programme")
        artists = "; ".join(f"{a['name']} ({a.get('role')})" for a in d.get("artists", []))
        program = (f"{programme_work['order']}. {programme_work['composer']} — {programme_work['work']}"
                   + (f" (orch./arr. {programme_work['orchestrator_or_arranger']})"
                      if programme_work.get("orchestrator_or_arranger") else "")
                   + f" [version: {programme_work.get('version')}; {programme_work.get('version_note') or ''}]")
        prompt = RESEARCH_PROMPT.format(title=d["title"], date=d["performances"][0]["date"],
                                        series=d.get("series"), artists=artists, program=program)
        result = self.llm.ask(prompt, kind="recording_research", research=True) or {}
        researched = next((row for row in result.get("works") or [] if row.get("order") == order), None)
        return programme_work, researched if isinstance(researched, dict) else None

    # ---- owner-confirmed selection standard (one-time, named works) ---------
    def accept_under_standard(self, c: Concert, works: list[str], standard: str) -> list[str]:
        """Record that the owner accepted these existing picks under the named standard."""
        rec = read_json(c.path("recordings.json"))
        accepted = []
        for w in rec["works"]:
            chosen = w.get("chosen") or {}
            if w["spec"].get("work") in works and chosen.get("status") == "pass":
                chosen["accepted_under"] = standard
                accepted.append(w["spec"]["work"])
        write_json(c.path("recordings.json"), rec)
        return accepted

    def recompare(self, c: Concert, works: list[str], standard: str) -> list[dict]:
        """Research and compare named chosen works again, once per standard.

        The current pick stays unless a better-ranked recording passes every hard check; if
        the comparison confirms it, its reasons are rewritten from the new research.
        """
        rec = read_json(c.path("recordings.json"))
        results = []
        for w in rec["works"]:
            name = w["spec"].get("work")
            if name not in works:
                continue
            chosen = w.get("chosen") or {}
            if (w.get("recompare") or {}).get("standard") == standard:
                results.append({"work": name, "outcome": "already_recompared"})
                continue
            _, researched = self._research_one(c, w.get("order"))
            entry = {"standard": standard, "at": now_iso(),
                     "previous": {"recording": chosen.get("recording"), "album": (chosen.get("album") or {}).get("id"),
                                  "why": chosen.get("why")}}
            if researched is None:
                entry["outcome"] = "kept_research_failed"
            else:
                normalize_research_structure([researched], [row for row in c.data["program"] if row.get("order") == w.get("order")])
                enforce_professional_sources([researched])
                _canonical_performers((researched.get("candidates") or []) + (researched.get("leads") or []))
                attempts, winner = [], None
                for rank, cand in enumerate(researched.get("candidates") or [], 1):
                    got = self._try_candidate(w["spec"], cand)
                    attempts.append({"rank": rank, "candidate": _cand_label(cand), "status": got["status"],
                                     "failures": got.get("failures"), "warnings": got.get("warnings")})
                    if got["status"] == "pass":
                        winner = (rank, cand, got["selection"])
                        break
                entry["attempts"] = attempts
                w["candidates"], w["leads"] = researched.get("candidates") or [], researched.get("leads") or []
                if winner is None:
                    entry["outcome"] = "kept_no_alternative"
                else:
                    rank, cand, selection = winner
                    same = selection["album"]["id"] == (chosen.get("album") or {}).get("id") and \
                        [t["uri"] for t in selection["tracks"]] == [t["uri"] for t in chosen.get("tracks") or []]
                    entry["outcome"] = "confirmed" if same else "replaced"
                    w["chosen"] = {"status": "pass", "tier": "candidate", "candidate_rank": rank,
                                   "recording": _cand_label(cand), "why": cand.get("why"),
                                   "sources": cand.get("sources", []), "accepted_under": standard, **selection}
            w["recompare"] = entry
            write_json(c.path("recordings.json"), rec)  # each work is checkpointed before the next search
            results.append({"work": name, "outcome": entry["outcome"]})
        return results

    # ---- step 2: match on Spotify --------------------------------------------
    def prepare_missing_recheck(self, c: Concert, request_id: str) -> list[str]:
        """Refresh each unresolved work and make one bounded catalogue discovery.

        This deliberately does not choose a recording.  Matching remains the
        normal evidence-gated path below; the checkpoint makes an interrupted
        request resumable without pretending that a 429 was a review.
        """
        from . import partial_review
        rec = read_json(c.path("recordings.json")) or self.research(c)
        unresolved = [w for w in rec.get("works", []) if (w.get("chosen") or {}).get("status") != "pass"]
        for work in unresolved:
            name = _text((work.get("spec") or {}).get("work"))
            if not name:
                continue
            prior = (c.status.get("missing_recheck") or {}).get("works", {}).get(name, {})
            if prior.get("state") in ("discovered", "completed", "resolved"):
                continue
            # Do the bounded catalogue observation from the original official
            # identity first: research evidence may be incomplete, but that
            # must not turn into a zero-query "review".
            spec = work.get("spec") or {}
            query = " ".join(filter(None, (_text(spec.get("composer")), _catalogue_title(spec.get("work")))))
            discovery = []
            for kind in ("track", "album"):
                result = self.sp.search(query, kind) or {}
                rows = ((result.get(f"{kind}s") or {}).get("items") or [])[:8]
                discovery.append({"kind": kind, "query": query, "count": len(rows),
                                  "ids": [row.get("id") for row in rows if isinstance(row, dict) and row.get("id")]})
            partial_review.record_missing_recheck_work(c, name, state="discovered", discovery=discovery)
            if work.get("order") is not None:
                original_identity = {key: (work.get("spec") or {}).get(key) for key in ("composer", "work")}
                refreshed = self._refresh_unresolved_work_for_policy(c, work)
                refreshed.setdefault("spec", {}).update({key: value for key, value in original_identity.items() if value})
                work.clear()
                work.update(refreshed)
            write_json(c.path("recordings.json"), rec)  # atomic per-work progress before matching
        return [_text((w.get("spec") or {}).get("work")) for w in unresolved if _text((w.get("spec") or {}).get("work"))]

    def finish_missing_recheck(self, c: Concert) -> None:
        """Publish only completed, named outcomes; never expose private queries."""
        from . import partial_review
        rec = read_json(c.path("recordings.json")) or {}
        for work in rec.get("works", []):
            spec, chosen = work.get("spec") or {}, work.get("chosen") or {}
            name = _text(spec.get("work"))
            if not name or name not in (c.status.get("missing_recheck") or {}).get("works", {}):
                continue
            discovery = ((c.status.get("missing_recheck") or {}).get("works", {}).get(name, {}).get("discovery") or [])
            count = sum(int(row.get("count") or 0) for row in discovery)
            if chosen.get("status") == "pass":
                partial_review.record_missing_recheck_work(c, name, state="resolved", reason="matched")
            elif count:
                partial_review.record_missing_recheck_work(c, name, state="completed",
                    reason="candidate_or_catalogue_result_needs_evidence")
            else:
                partial_review.record_missing_recheck_work(c, name, state="completed",
                    reason="no_catalogue_match_this_recheck")
        partial_review.complete_missing_recheck(c)

    def match(self, c: Concert) -> dict:
        rec = read_json(c.path("recordings.json"))
        override = self.album_override(c)
        if override:
            program_hash = _program_hash(c.data)
            current = rec.get("album_override") if rec else None
            # A selected advance-listening album cannot establish what a newly
            # changed official programme means.  Preserve the prior archive and
            # require a fresh programme-to-research binding rather than relabel
            # the old work with new official material.
            if rec and current and current.get("program_hash") != program_hash:
                raise RuntimeError("album_override_programme_material_changed")
            if rec and current and current.get("fingerprint") == override["fingerprint"]:
                return rec
            return self._apply_album_override(c, rec, override, program_hash)
        changed_at = c.status.get("program_changed_at") or ""
        if not rec or rec.get("criteria") != CRITERIA_VERSION or changed_at > (rec.get("researched_at") or ""):
            rec = self.research(c)
        for w in rec["works"]:
            # Old fixture/import records can lack a programme order. They remain
            # matchable, but cannot be safely re-researched as a named work.
            if w.get("order") is not None and needs_policy_research_refresh(w):
                refreshed = self._refresh_unresolved_work_for_policy(c, w)
                w.clear()
                w.update(refreshed)
            # Preserve cached research and its sources; canonicalize only identity fields.
            for key in ("composer", "work"):
                w["spec"][key] = _text(w["spec"].get(key))
            _canonical_performers((w.get("candidates") or []) + (w.get("leads") or []))
            if (w.get("chosen") or {}).get("status") == "pass":
                continue
            last = w.get("last_try") or ""
            if last and not self.retry_now and (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last)).days < RETRY_DAYS:
                continue  # unresolved works are retried every few days, not on every scheduled run
            w["chosen"], w["attempts"], w["last_try"] = None, [], now_iso()
            # Verified candidates first; unverified leads only as a separate second tier, and a lead can
            # only pass through the sourced evidence check (its identity was not verified in research).
            tiers = [("candidate", w.get("candidates") or []), ("lead", w.get("leads") or [])]
            for tier, items in tiers:
                for rank, cand in enumerate(items, 1):
                    try:
                        got = self._try_candidate(w["spec"], cand, require_evidence=(tier == "lead"))
                    except SpotifyRateLimited:
                        checkpoint = c.path("recordings.json").with_suffix(".deferred.tmp")
                        write_json(checkpoint, rec)
                        checkpoint.replace(c.path("recordings.json"))  # preserve successful work atomically
                        raise
                    w["attempts"].append({"tier": tier, "rank": rank, "candidate": _cand_label(cand), "status": got["status"],
                                          "failures": got.get("failures"), "warnings": got.get("warnings"),
                                          "evidence": got.get("evidence"), "search_expanded": got.get("search_expanded", False)})
                    if got["status"] == "pass":
                        w["chosen"] = {"status": "pass", "tier": tier, "candidate_rank": rank, "recording": _cand_label(cand),
                                       "why": cand.get("why"), "sources": cand.get("sources", []), **got["selection"]}
                        break
                if w["chosen"]:
                    break
            if not w["chosen"]:
                pending = [x for x in w["attempts"] if x["status"] == "insufficient"]
                self.log(f"  ! {c.id}: no verified Spotify match for {w['spec'].get('work')}"
                         + (f" ({len(pending)} candidate(s) need more evidence)" if pending else ""))
        rec["matched_at"] = now_iso()
        write_json(c.path("recordings.json"), rec)
        return rec

    def album_override(self, c: Concert) -> dict | None:
        """Return one explicit per-concert advance-listening album input."""
        raw = (self.cfg.section("spotify").get("album_overrides") or {}).get(c.id)
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("album_override_invalid")
        album_id = raw.get("album_id")
        expected = raw.get("expected_track_count")
        purpose = raw.get("purpose")
        if (not isinstance(album_id, str) or not album_id or not isinstance(expected, int) or expected < 1
                or purpose != "prelisten_album"):
            raise ValueError("album_override_invalid")
        value = {"album_id": album_id, "expected_track_count": expected, "purpose": purpose,
                 "selection_policy": ALBUM_OVERRIDE_POLICY}
        value["fingerprint"] = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        return value

    def album_override_programme_changed(self, c: Concert) -> bool:
        current = read_json(c.path("recordings.json")) or {}
        applied = current.get("album_override") or {}
        return bool(applied) and applied.get("program_hash") != _program_hash(c.data)

    def album_override_needs_apply(self, c: Concert) -> bool:
        override = self.album_override(c)
        if not override:
            return False
        current = read_json(c.path("recordings.json")) or {}
        applied = current.get("album_override") or {}
        return (applied.get("fingerprint") != override["fingerprint"]
                or applied.get("program_hash") != _program_hash(c.data))

    def _apply_album_override(self, c: Concert, rec: dict | None, override: dict, program_hash: str) -> dict:
        """Apply a human-selected album without claiming live-programme equivalence."""
        program = c.data.get("program")
        if not isinstance(program, list) or len(program) != 1:
            raise RuntimeError("album_override_programme_not_single_work")
        if not rec or not isinstance(rec.get("works"), list) or len(rec["works"]) != 1:
            raise RuntimeError("album_override_requires_one_existing_programme_work")
        try:
            album = self.sp.album(override["album_id"]) or {}
            tracks = list(self.sp.album_tracks(override["album_id"]))
        except SpotifyRateLimited:
            raise
        except SpotifyError as error:
            code = "access_error" if error.status in (401, 403) else "album_unavailable"
            raise RuntimeError(f"album_override_{code}: http_{error.status}") from error
        if album.get("id") != override["album_id"]:
            raise RuntimeError("album_override_identity_mismatch")
        if (type(album.get("total_tracks")) is not int
                or album["total_tracks"] != override["expected_track_count"]):
            raise RuntimeError("album_override_total_track_count_mismatch")
        if len(tracks) != override["expected_track_count"]:
            raise RuntimeError("album_override_track_count_mismatch")
        previous_position = None
        for track in tracks:
            if not isinstance(track, dict):
                raise RuntimeError("album_override_track_metadata_incomplete")
            if track.get("is_playable") is False:
                raise RuntimeError("album_override_track_unplayable")
            uri, name = track.get("uri"), track.get("name")
            if (not isinstance(uri, str) or not uri.startswith("spotify:track:")
                    or not uri.removeprefix("spotify:track:").strip()
                    or not isinstance(name, str) or not name.strip()):
                raise RuntimeError("album_override_track_metadata_incomplete")
            artists = track.get("artists")
            if (not isinstance(artists, list) or not artists
                    or any(not isinstance(artist, dict) or not isinstance(artist.get("name"), str)
                           or not artist["name"].strip() for artist in artists)):
                raise RuntimeError("album_override_track_metadata_incomplete")
            numbers = tuple(track.get(key) for key in ("disc_number", "track_number", "duration_ms"))
            if any(type(value) is not int or value <= 0 for value in numbers):
                raise RuntimeError("album_override_track_metadata_incomplete")
            position = numbers[:2]
            if previous_position is not None and position <= previous_position:
                raise RuntimeError("album_override_track_order_invalid")
            previous_position = position
        work = rec["works"][0]
        rec.setdefault("selection_history", []).append({
            "kind": "album_override", "at": now_iso(), "fingerprint": override["fingerprint"],
            "previous": {"chosen": work.get("chosen"), "attempts": work.get("attempts", [])},
        })
        selected_tracks = [{"uri": track["uri"], "name": track["name"], "disc": track["disc_number"],
                            "track": track["track_number"], "duration_ms": track["duration_ms"],
                            "artists": [artist["name"] for artist in track.get("artists") or []]}
                           for track in tracks]
        album_view = {"id": album["id"], "name": album.get("name"), "release_date": album.get("release_date"),
                      "artists": [artist["name"] for artist in album.get("artists") or []],
                      "url": (album.get("external_urls") or {}).get("spotify")}
        work["chosen"] = {"status": "pass", "selection_source": "user_specified_album",
                           "purpose": "prelisten_album", "programme_equivalence": "unconfirmed",
                           "recording": album_view["name"], "why": "Human-selected advance-listening album.",
                           "sources": [], "album": album_view, "tracks": selected_tracks, "coverage": None,
                           "total_min": round(sum(track["duration_ms"] for track in selected_tracks) / 60000, 1),
                           "warnings": ["This pre-listening album is not verified as the complete live film score."]}
        rec["album_override"] = {**override, "program_hash": program_hash,
                                 "applied_at": now_iso(), "programme_equivalence": "unconfirmed"}
        rec["matched_at"] = now_iso()
        write_json(c.path("recordings.json"), rec)
        return rec

    def _search_albums(self, spec: dict, cand: dict, *, expand: bool = False) -> dict[str, dict]:
        queries = list(cand.get("spotify_queries") or [])
        composer = (_norm(spec.get("composer", "")).split() or [""])[-1]
        queries.append(" ".join([composer, _text(spec.get("work"))[:40]] + _surnames(cand)[:1]))
        albums: dict[str, dict] = {}
        if expand:
            # A work title often names a track, not its containing album.
            # Discover releases through tracks; verify the whole release below.
            work = _text(spec.get("work"))
            track_queries = [f"{composer} {work}", " ".join([work] + _surnames(cand)[:1])]
            for q in dict.fromkeys(track_queries):
                res = self.sp.search(q, "track") or {}
                for track in ((res.get("tracks") or {}).get("items") or []):
                    a = (track or {}).get("album") or {}
                    if a.get("id") and a["id"] not in albums:
                        albums[a["id"]] = a
            title = _text(cand.get("release_title"))
            if title:
                queries = [f"{composer} {title}"] + queries
        for q in queries[:4]:
            res = self.sp.search(q, "album") or {}
            for a in ((res.get("albums") or {}).get("items") or []):
                if a and a.get("id") and a["id"] not in albums:
                    albums[a["id"]] = a
        return albums

    def _try_candidate(self, spec: dict, cand: dict, require_evidence: bool = False, *, expand_search: bool = False) -> dict:
        albums = self._search_albums(spec, cand, expand=True) if expand_search else self._search_albums(spec, cand)
        if not albums:
            if not expand_search:
                return self._try_candidate(spec, cand, require_evidence, expand_search=True)
            return {"status": "reject", "failures": ["no Spotify results in bounded album and track searches"], "search_expanded": True}
        wanted = _surnames(cand)
        ranked = sorted(albums.values(), key=lambda a: -sum(x in _norm(a.get("name", "") + " " + " ".join(y["name"] for y in a.get("artists") or [])) for x in wanted))[:6]
        listing, tracks_by_album = [], {}
        for a in ranked:
            ts = [t for t in self.sp.album_tracks(a["id"]) if t]
            tracks_by_album[a["id"]] = (a, ts)
            listing.append(_compact_tracks(a, ts))
        res = self.llm.ask(MATCH_PROMPT.format(spec=json.dumps(spec, ensure_ascii=False), cand=json.dumps(cand, ensure_ascii=False),
                                               albums="\n\n".join(listing)), kind="spotify_match", research=False) or {}
        m = res.get("match")
        if not m or m.get("album_id") not in tracks_by_album:
            if not expand_search:
                return self._try_candidate(spec, cand, require_evidence, expand_search=True)
            return {"status": "reject", "failures": ["this recording was not found among the expanded Spotify results"], "search_expanded": True}
        album, ts = tracks_by_album[m["album_id"]]
        index = {(t["disc_number"], t["track_number"]): t for t in ts}
        picked = [index.get(tuple(k)) for k in m.get("tracks") or []]
        if not picked or None in picked:
            return {"status": "reject", "failures": ["selected tracks do not exist on the release"]}
        fails, warns = check_selection(spec, cand, album, picked, m.get("coverage"))
        if m.get("performers_not_shown"):
            warns.append(f"matcher: performers not shown on release: {m['performers_not_shown']}")
        if require_evidence:
            warns.append(f"unverified lead ({cand.get('what_is_unverified') or 'identity'}): must be confirmed from a cited source")
        out = {"failures": fails, "warnings": warns, "search_expanded": expand_search}
        if fails:
            return {"status": "reject", **out}
        selection = {
            "album": {"id": album["id"], "name": album.get("name"), "release_date": album.get("release_date"),
                      "artists": [a["name"] for a in album.get("artists") or []], "url": (album.get("external_urls") or {}).get("spotify")},
            "tracks": [{"uri": t["uri"], "name": t["name"], "disc": t["disc_number"], "track": t["track_number"],
                        "duration_ms": t["duration_ms"], "artists": [a["name"] for a in t.get("artists") or []]} for t in picked],
            "coverage": m.get("coverage"), "total_min": round(sum(t["duration_ms"] for t in picked) / 60000, 1),
            "match_reason": m.get("reason"), "warnings": warns,
        }
        if warns:
            ev = self.llm.ask(EVIDENCE_PROMPT.format(
                spec=json.dumps(spec, ensure_ascii=False), cand=json.dumps(cand, ensure_ascii=False),
                album=json.dumps(selection["album"], ensure_ascii=False),
                tracks=json.dumps([[t["disc"], t["track"], t["name"], round(t["duration_ms"] / 60000, 1)] for t in selection["tracks"]], ensure_ascii=False),
                warnings=json.dumps(warns, ensure_ascii=False)), kind="recording_evidence", research=True) or {}
            verdict = ev.get("verdict")
            cited = [x for x in ev.get("sources") or [] if isinstance(x, dict) and str(x.get("url", "")).startswith("http")]
            if verdict in ("confirmed", "conflict") and not cited:
                ev["verdict_given"], ev["verdict"] = verdict, "unknown"
                ev["note"] = "no source cited: inference from metadata does not count as evidence"
                verdict = "unknown"
            out["evidence"] = ev
            if verdict == "conflict":
                return {"status": "reject", **out}
            if verdict != "confirmed":
                return {"status": "insufficient", **out}
            selection["evidence"] = ev
        return {"status": "pass", "selection": selection, **out}

    # ---- step 3: playlist ------------------------------------------------------
    def playlist_name(self, c: Concert, existing_seq: int | None = None) -> tuple[str, int]:
        s = self.cfg.section("spotify")
        tpl = s.get("name_template") or DEFAULT_NAME_TEMPLATE
        if is_demo(self.cfg, c):
            tpl = DEMO_NAME_TEMPLATE
        year = c.date.year
        seq = existing_seq or int((s.get("seq_base") or {}).get(str(year), 0)) + self.archive.rank_in_year(c)
        taken = {read_json(o.path("playlist.json"), {}).get("seq") for o in self.archive.concerts(year) if o.id != c.id}
        while existing_seq is None and seq in taken:
            seq += 1
        name = tpl.format(year=year, date=c.date.isoformat(), ymd=c.date.strftime("%Y.%m.%d"),
                          dd=c.date.strftime("%d"), mm=c.date.strftime("%m"),
                          yyyymmdd=c.date.strftime("%Y%m%d"),
                          mmdd=c.date.strftime("%m%d"), name=c.title, seq=f"{seq:02d}", criteria_v=CRITERIA_VERSION - 1)
        return name, seq

    def _reference_preference_from_raw(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("reference_preference_invalid")
        queries = raw.get("queries") or []
        name_terms = raw.get("name_terms") or []
        if (not isinstance(queries, list) or not queries or not isinstance(name_terms, list) or not name_terms
                or any(not isinstance(query, str) or not query.strip() for query in queries)
                or any(not isinstance(group, list) or not group
                       or any(not isinstance(term, str) or not term.strip() for term in group)
                       for group in name_terms)):
            raise ValueError("reference_preference_invalid")
        availability_revision = raw.get("availability_revision")
        playlist_ids = raw.get("playlist_ids")
        confirmation = raw.get("user_confirmation")
        if availability_revision is not None and (not isinstance(availability_revision, str)
                                                  or not availability_revision.strip()):
            raise ValueError("reference_preference_invalid")
        if playlist_ids is not None and (not isinstance(playlist_ids, list) or not playlist_ids
                                         or any(not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9]{22}", pid)
                                                for pid in playlist_ids)):
            raise ValueError("reference_preference_invalid")
        if confirmation is not None:
            required = ("record_id", "playlist_id", "repertoire_confirmed", "order_confirmed",
                        "order_matches_25th_budokan", "recording_is_budokan_live",
                        "recording_versions_may_differ")
            if (not isinstance(confirmation, dict)
                    or not all(isinstance(confirmation.get(key), str) and confirmation[key].strip()
                               for key in ("record_id", "playlist_id"))
                    or not re.fullmatch(r"[A-Za-z0-9]{22}", str(confirmation.get("playlist_id") or ""))
                    or any(confirmation.get(key) is not expected for key, expected in {
                        "repertoire_confirmed": True, "order_confirmed": True,
                        "order_matches_25th_budokan": True, "recording_is_budokan_live": False,
                        "recording_versions_may_differ": True,
                    }.items())
                    or playlist_ids is None or confirmation["playlist_id"] not in playlist_ids):
                raise ValueError("reference_preference_invalid")
        value = {"queries": list(queries), "name_terms": [list(group) for group in name_terms],
                 "preference_policy": REFERENCE_PREFERENCE_POLICY}
        fingerprint_input = {"queries": value["queries"], "name_terms": value["name_terms"]}
        # Omission preserves the legacy fingerprint exactly; a declared new library
        # availability becomes a bounded, auditable new discovery input.
        if availability_revision is not None:
            value["availability_revision"] = availability_revision.strip()
            fingerprint_input["availability_revision"] = value["availability_revision"]
        if playlist_ids is not None:
            value["playlist_ids"] = list(dict.fromkeys(playlist_ids))
            fingerprint_input["playlist_ids"] = value["playlist_ids"]
        if confirmation is not None:
            value["user_confirmation"] = {key: confirmation[key].strip() if isinstance(confirmation[key], str)
                                          else confirmation[key] for key in required}
            fingerprint_input["user_confirmation"] = value["user_confirmation"]
        value["preference_fingerprint"] = hashlib.sha256(
            json.dumps(fingerprint_input, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        return value

    def reference_preference(self, c: Concert) -> dict | None:
        raw = self.cfg.section("listening_references").get(c.data.get("url"))
        if raw is None:
            return None
        # Legacy callers may supply only a display name and replace discovery in
        # a test or adapter.  They remain consumable, but cannot trigger the new
        # fingerprint-based retry policy without concrete search constraints.
        if isinstance(raw, dict) and not raw.get("queries") and not raw.get("name_terms"):
            return raw
        return self._reference_preference_from_raw(raw)

    def reference_playlist(self, c: Concert, preference: dict) -> dict:
        """Attach a named listening reference; never rebuild it as the official programme."""
        # A caller may pass a preference directly in tests, but production config is
        # normalized so the same input has one stable, persisted review identity.
        if "preference_fingerprint" not in preference:
            raw = {key: preference.get(key) for key in ("queries", "name_terms", "availability_revision", "playlist_ids", "user_confirmation")}
            preference = self._reference_preference_from_raw(raw)
        def matches(p):
            title = str(p.get("name") or "").casefold()
            return all(any(term.casefold() in title for term in group) for group in preference["name_terms"])

        diagnostic = {
            "reference_only": True,
            "checked_at": now_iso(),
            "status": "discovering",
            "limits": {"query_limit": REFERENCE_QUERY_LIMIT, "candidate_limit": REFERENCE_CANDIDATE_LIMIT},
            "queries": [],
            "candidates": [],
            "source_errors": [],
            "preference_policy": preference["preference_policy"],
            "preference_fingerprint": preference["preference_fingerprint"],
        }
        if preference.get("user_confirmation"):
            diagnostic["human_confirmation_record"] = preference["user_confirmation"]["record_id"]
        seen = set()
        def error_result(error: SpotifyError) -> str:
            if error.status == 403:
                return "access_forbidden"
            if error.status == 404:
                return "not_found"
            if error.status == 401:
                return "unauthorized"
            if error.status and error.status >= 500:
                return "service_error"
            return "access_error"

        def note_source_error(source: str, error: SpotifyError) -> None:
            diagnostic["source_errors"].append({"source": source, "result": error_result(error), "http_status": error.status})

        def success(pid: str, name: str, tracks: list[dict], attempt: dict, *, source_provenance: str | None = None):
            attempt.update({"result": "verified", "track_count": len(tracks)})
            out = {"id": pid, "url": f"https://open.spotify.com/playlist/{pid}", "name": name,
                   "criteria": CRITERIA_VERSION, "track_count": len(tracks), "verified": True,
                   "verified_at": now_iso(), "missing_works": [], "reference_only": True,
                   "reference_note": "听前参考歌单；不是本场已确认的演出曲目。",
                   "reference_preference_fingerprint": preference["preference_fingerprint"]}
            if source_provenance:
                out["reference_source"] = {"selector": source_provenance,
                    "playlist": {"id": pid, "name": name},
                    "order": "Spotify playlist order, read back unchanged",
                    "official_status": "not_verified_official"}
            diagnostic["status"] = "verified"
            diagnostic.pop("block_reason", None)
            write_json(c.path("reference-discovery.json"), diagnostic)
            write_json(c.path("playlist.json"), out)
            plan = read_json(c.path("listening-plan.json"), {})
            if plan.get("source") == "selected_by_you" and plan.get("playlist_id") == pid:
                c.path("listening-plan.json").unlink(missing_ok=True)
            return out

        def save_human_plan(pid: str, metadata: dict, attempt: dict, confirmation: dict) -> dict:
            """Persist the listener's confirmed order without claiming Spotify item read-back.

            Spotify metadata establishes that the supplied public playlist exists.  The
            repertoire/order confirmation is human-supplied and deliberately distinct
            from API verification, because Development Mode may forbid item reads.
            """
            name = str(metadata["name"])
            plan = {
                "schema": "listening-plan-v1", "source": "selected_by_you",
                "confirmation_record": confirmation["record_id"],
                "preference_fingerprint": preference["preference_fingerprint"],
                "playlist_id": pid, "url": f"https://open.spotify.com/playlist/{pid}", "name": name,
                "repertoire_confirmed_by_you": True, "order_confirmed_by_you": True,
                "order_matches_25th_budokan": True, "recording_is_budokan_live": False,
                "recording_versions_may_differ": True, "official_programme": "not_announced",
                "api_verified": False, "items_readback": "not_requested_for_prelistening",
            }
            attempt.update({"result": "user_confirmed_plan_saved",
                            "items_readback": "not_requested_for_prelistening"})
            diagnostic.update({"status": "user_confirmed_plan_saved", "api_verified": False,
                               "items_readback": "not_requested_for_prelistening",
                               "confirmation_record": confirmation["record_id"]})
            write_json(c.path("reference-discovery.json"), diagnostic)
            write_json(c.path("listening-plan.json"), plan)
            return {"reference_only": True, "human_confirmed_prelistening": True,
                    "preference_fingerprint": preference["preference_fingerprint"],
                    "confirmation_record": confirmation["record_id"]}

        def block() -> None:
            results = [row.get("result") for row in diagnostic["candidates"]]
            errors = [row.get("result") for row in diagnostic["source_errors"]]
            if results and all(result == "access_forbidden" for result in results):
                reason = "permission_blocked"
            elif errors or any(result in {"unauthorized", "service_error", "access_error"} for result in results):
                reason = "access_error"
            elif not results or all(result == "not_found" for result in results):
                reason = "not_found"
            elif all(result in {"empty", "unplayable", "identity_mismatch"} for result in results):
                reason = "unplayable"
            else:
                reason = "unresolved"
            diagnostic.update({"status": "blocked", "block_reason": reason})
            write_json(c.path("reference-discovery.json"), diagnostic)
            raise ReferencePlaylistBlocked(reason, diagnostic)

        def try_explicit_ids():
            for pid in preference.get("playlist_ids") or []:
                attempt = {"id": pid, "source": "explicit:user_supplied_link", "selector": "user_supplied_link"}
                diagnostic["candidates"].append(attempt)
                try:
                    metadata = self.sp.playlist(pid) or {}
                    if metadata.get("id") != pid:
                        attempt["result"] = "identity_mismatch"
                        continue
                    attempt["metadata"] = {key: metadata.get(key) for key in ("id", "name")}
                    for key in ("public", "collaborative"):
                        if key in metadata:
                            attempt["metadata"][key] = metadata[key]
                    confirmation = preference.get("user_confirmation")
                    if confirmation and confirmation["playlist_id"] == pid:
                        if (metadata.get("public") is not True or metadata.get("collaborative") is not False
                                or not isinstance(metadata.get("name"), str) or not metadata["name"].strip()):
                            attempt["result"] = "not_public"
                            continue
                        return save_human_plan(pid, metadata, attempt, confirmation)
                    tracks = self.sp.playlist_items(pid)
                except SpotifyRateLimited:
                    # Keep the confirmation visible without exposing an unverified URL.
                    diagnostic.update({"status": "deferred", "api_verified": False,
                                       "items_readback": "not_requested_for_prelistening"})
                    write_json(c.path("reference-discovery.json"), diagnostic)
                    raise
                except SpotifyError as error:
                    attempt.update({"result": error_result(error), "http_status": error.status})
                    continue
                if not tracks:
                    attempt["result"] = "empty"
                    continue
                if any(t.get("is_playable") is False for t in tracks):
                    attempt["result"] = "unplayable"
                    continue
                return success(pid, str(metadata.get("name") or ""), tracks, attempt,
                               source_provenance="user_supplied_link")
            return None

        def try_candidates(rows, source: str):
            for p in rows:
                if len(diagnostic["candidates"]) >= REFERENCE_CANDIDATE_LIMIT:
                    return None
                if not p or not matches(p):
                    continue
                pid = p.get("id")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                attempt = {"id": pid, "name": p.get("name"), "source": source}
                diagnostic["candidates"].append(attempt)
                try:
                    tracks = self.sp.playlist_items(pid)
                except SpotifyRateLimited:
                    raise
                except SpotifyError as error:
                    attempt.update({"result": error_result(error), "http_status": error.status})
                    continue
                if not tracks:
                    attempt["result"] = "empty"
                    continue
                if any(t.get("is_playable") is False for t in tracks):
                    attempt["result"] = "unplayable"
                    continue
                return success(pid, p["name"], tracks, attempt)
            return None

        if preference.get("playlist_ids"):
            found = try_explicit_ids()
            if found:
                return found
            # Exact human-supplied IDs are an explicit selector.  Never fall back
            # to same-name search results or an alternative version on failure.
            block()

        try:
            found = try_candidates(self.sp.my_playlists(), "library")
        except SpotifyRateLimited:
            raise
        except SpotifyError as error:
            note_source_error("library", error)
            found = None
        if found:
            return found
        for query in (preference.get("queries") or [])[:REFERENCE_QUERY_LIMIT]:
            if len(diagnostic["candidates"]) >= REFERENCE_CANDIDATE_LIMIT:
                break
            diagnostic["queries"].append(query)
            try:
                rows = (self.sp.search(query, "playlist").get("playlists") or {}).get("items", [])
                found = try_candidates(rows, f"search:{query}")
            except SpotifyRateLimited:
                raise
            except SpotifyError as error:
                note_source_error(f"search:{query}", error)
                found = None
            if found:
                return found
            if len(diagnostic["candidates"]) >= REFERENCE_CANDIDATE_LIMIT:
                break

        block()

    def build_playlist(self, c: Concert) -> dict:
        rec = read_json(c.path("recordings.json"))
        unchosen = [w["spec"].get("work") for w in rec["works"] if not w.get("chosen")]
        uris = [t["uri"] for w in sorted(rec["works"], key=lambda w: w["order"]) if w.get("chosen") for t in w["chosen"]["tracks"]]
        pl = read_json(c.path("playlist.json"), {})
        # Works the owner also could not find stay "not on the playlist", not gaps again.
        unavailable = [work for work in pl.get("unavailable_works") or [] if work in unchosen]
        missing = [work for work in unchosen if work not in unavailable]
        name, seq = self.playlist_name(c, pl.get("seq"))
        desc = f"{self.cfg.orchestra['name']} · {c.title} · {c.date.isoformat()} · program order; recording choices in the concert archive"
        if pl.get("id") and is_demo(self.cfg, c) and pl.get("criteria") != CRITERIA_VERSION:
            pl = {}  # new selection criteria: the demo gets its own playlist; the old one stays (playlist.v*.json)
        if pl.get("id") and missing and not pl.get("missing_works"):
            raise RuntimeError(f"not updating playlist: it would drop {missing}; existing playlist kept as is")
        pid = pl.get("id")
        if not pid:
            same = [p for p in self.sp.my_playlists() if p.get("name") == name and p.get("owner", {}).get("id") == self.sp.me()["id"]]
            pid = same[0]["id"] if same else self.sp.create_playlist(name, desc)["id"]
        else:
            self.sp.update_details(pid, name, desc)
        self.sp.replace_items(pid, uris)
        expected = [t for w in sorted(rec["works"], key=lambda w: w["order"]) if w.get("chosen") for t in w["chosen"]["tracks"]]
        back = self.sp.playlist_items(pid)
        problems, relinked = [], []
        if len(back) != len(expected):
            problems.append(f"playlist has {len(back)} tracks, expected {len(expected)}")
        for i, (want, got) in enumerate(zip(expected, back), 1):
            got_view = {"name": got.get("name"), "duration_ms": got.get("duration_ms"), "artists": got.get("artists") or []}
            want_view = {"name": want["name"], "duration_ms": want["duration_ms"], "artists": [{"name": x} for x in want.get("artists", [])]}
            if got.get("uri") != want["uri"]:
                if same_recording(want_view, got_view):
                    relinked.append({"position": i, "expected": want["uri"], "got": got.get("uri")})
                else:
                    problems.append(f"position {i}: expected '{want['name']}', got '{got.get('name')}'")
            if got.get("is_playable") is False:
                problems.append(f"position {i}: '{got.get('name')}' not playable on this account")
        verified = not problems
        if not verified and rec.get("album_override"):
            # Spotify may already have accepted the replacement, but never
            # replace a previously verified local receipt with an unverified
            # success-shaped one.  Preserve a small diagnostic for recovery.
            write_json(c.path("playlist-readback-diagnostic.json"), {
                "state": "blocked", "at": now_iso(), "playlist_id": pid,
                "album_override_fingerprint": rec["album_override"].get("fingerprint"),
                "problems": problems,
            })
            raise RuntimeError("album_override_playlist_readback_failed")
        out = {"id": pid, "url": f"https://open.spotify.com/playlist/{pid}", "name": name, "seq": seq, "criteria": CRITERIA_VERSION,
               "track_count": len(uris), "verified": verified, "verified_at": now_iso(),
               "missing_works": missing, "relinked": relinked, "readback_problems": problems,
               **({"unavailable_works": unavailable} if unavailable else {})}
        write_json(c.path("playlist.json"), out)
        return out


def is_demo(cfg: Config, c: Concert) -> bool:
    return c.date.isoformat() in (cfg.section("spotify").get("demo_concerts") or [])


def wants_playlist(cfg: Config, c: Concert) -> bool:
    """Playlists are created from `create_playlists_from` on, plus explicit demo concerts."""
    start = cfg.section("spotify").get("create_playlists_from") or ""
    return is_demo(cfg, c) or c.date.isoformat() >= start


def _cand_label(c: dict) -> str:
    parts = [c.get("conductor"), c.get("orchestra"), ", ".join(c.get("soloists") or []), c.get("label"), str(c.get("recorded_year") or "")]
    return " / ".join(p for p in parts if p)


def _program_hash(d: dict) -> str:
    import hashlib
    key = json.dumps([[w.get("composer"), w.get("work"), w.get("version"), w.get("orchestrator_or_arranger")] for w in d.get("program", [])], ensure_ascii=False)
    return hashlib.sha256(key.lower().encode()).hexdigest()[:16]
