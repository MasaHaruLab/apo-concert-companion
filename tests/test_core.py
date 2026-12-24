import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from concert_master import indexer, notify
from concert_master.orchestra import ConcertPages, Monitor, concert_links, page_text
from concert_master.archive import Archive, write_json
from concert_master.config import Config, load_config
from concert_master.github_channel import import_export
from concert_master.llm import extract_json
from concert_master.recordings import CRITERIA_VERSION, RecordingPipeline, check_selection, same_recording

FACTS = {
    "url": "https://aucklandphil.nz/concert/beethovens-piano-no-4/",
    "title": "Beethoven's Piano No.4",
    "series": "The New Zealand Herald Premier Series",
    "series_evidence": "The New Zealand Herald Premier Series",
    "performances": [{"date": "2026-10-15", "time": "19:30", "venue": "Great Hall, Auckland Town Hall"}],
    "artists": [{"name": "Karl-Heinz Steffens", "role": "Conductor"}, {"name": "Sophia Liu", "role": "Piano"}],
    "program": [
        {"order": 1, "composer": "Beethoven", "work": "Piano Concerto No.4", "version": "as_listed"},
        {"order": 2, "composer": "Bartók", "work": "The Wooden Prince (complete ballet)", "version": "complete"},
    ],
    "pre_concert_talk": {"speaker": "Robert Johnson", "time": "18:45", "venue": "Concert Chamber"},
}


class NoLLM:
    def ask(self, *a, **k):
        raise AssertionError("model must not be called here")


@pytest.fixture
def env(tmp_path, monkeypatch):
    # Music-stage fixtures isolate the independently tested English model boundary.
    from concert_master import pipeline
    monkeypatch.setattr(pipeline.Pipeline, "refresh_english", lambda self, c: {})
    base = load_config()
    raw = json.loads(json.dumps(base.raw))
    # Tests use only their temporary archive, never live machine integrations.
    raw["site"] = {}
    raw["writing"] = {}
    raw["github"] = {"repo": "your-name/concert-master", "branch": "", "discussion_issues": False}
    raw["spotify"]["name_template"] = ""
    raw["spotify"]["seq_base"] = {"2026": 9}
    raw["reminders"]["channels"] = ["stdout"]
    cfg = Config(raw=raw, root=tmp_path)
    (tmp_path / "local").mkdir()
    a = Archive(cfg)
    m = Monitor(cfg, a, NoLLM(), log=lambda *_: None)
    m.upsert(FACTS["url"], FACTS, "h1", None)
    return cfg, a, m


def test_extract_json_prefers_last_block():
    assert extract_json('x ```json {"a":1}``` y ```json {"a":2}```') == {"a": 2}


def test_page_text_and_links():
    html = """<html><body><nav>Classic Series menu</nav><main><h1>Mahler 1</h1>
    <a href="/concert/mahler-1/">x</a><a href="https://aucklandphil.nz/concert/grieg/?a=1">y</a>
    <a href="/news/">n</a></main><footer>f</footer></body></html>"""
    assert "Classic Series menu" not in page_text(html)
    assert concert_links(html, "https://aucklandphil.nz", ConcertPages(["/concert/*/"], "https://aucklandphil.nz")) == {
        "https://aucklandphil.nz/concert/mahler-1/", "https://aucklandphil.nz/concert/grieg/"}


def test_upsert_change_detection_invalidates_downstream(env):
    cfg, a, m = env
    c = a.concerts()[0]
    assert c.id == "2026-10-15-beethovens-piano-no-4"
    c.set_stage("recordings", "done")
    same = json.loads(json.dumps(FACTS))
    assert m.upsert(FACTS["url"], same, "h2", c) is None  # no material change
    changed = json.loads(json.dumps(FACTS))
    changed["program"][1]["work"] = "The Wooden Prince Suite"
    assert m.upsert(FACTS["url"], changed, "h3", c) == ("changed", c.id)
    assert c.stage("recordings")["state"] == "stale"
    assert "program" in c.data["history"][-1]["change"]
    assert len(a.concerts()) == 1  # updated in place, not duplicated


def _t(disc, n, ms, name="t", artists=("Pierre Boulez",)):
    return {"disc_number": disc, "track_number": n, "duration_ms": ms, "name": name,
            "artists": [{"name": x} for x in artists], "is_playable": True}


def test_check_selection_hard_rules_vs_warnings():
    spec = {"movements": ["I", "II", "III"], "typical_duration_min": [32, 40]}
    cand = {"conductor": "George Szell", "orchestra": "Cleveland Orchestra", "soloists": ["Emil Gilels"]}
    album = {"name": "Beethoven Concertos", "artists": [{"name": "Emil Gilels"}, {"name": "George Szell"}, {"name": "The Cleveland Orchestra"}]}
    ok = [_t(1, 4, 18 * 60000), _t(1, 5, 5 * 60000), _t(1, 6, 11 * 60000)]
    cov = [{"section": "I", "tracks": [[1, 4]]}, {"section": "II", "tracks": [[1, 5]]}, {"section": "III", "tracks": [[1, 6]]}]
    assert check_selection(spec, cand, album, ok, cov) == ([], [])
    # Movement split over two tracks: not a failure, the coverage map decides completeness.
    split = [_t(1, 4, 9 * 60000), _t(1, 5, 9 * 60000), _t(1, 6, 5 * 60000), _t(1, 7, 11 * 60000)]
    cov_split = [{"section": "I", "tracks": [[1, 4], [1, 5]]}, {"section": "II", "tracks": [[1, 6]]}, {"section": "III", "tracks": [[1, 7]]}]
    assert check_selection(spec, cand, album, split, cov_split) == ([], [])
    # Cross-disc order is valid playback order (disc 1 last track -> disc 2 track 1).
    cross = [_t(1, 9, 18 * 60000), _t(2, 1, 5 * 60000), _t(2, 2, 11 * 60000)]
    cov_cross = [{"section": "I", "tracks": [[1, 9]]}, {"section": "II", "tracks": [[2, 1]]}, {"section": "III", "tracks": [[2, 2]]}]
    assert check_selection(spec, cand, album, cross, cov_cross)[0] == []
    # Missing section is a failure; unusual length only a warning (could be another authorised version).
    assert any("not covered" in f for f in check_selection(spec, cand, album, ok[:2], cov[:2])[0])
    short = [_t(1, 4, 9 * 60000), _t(1, 5, 4 * 60000), _t(1, 6, 6 * 60000)]
    fails, warns = check_selection(spec, cand, album, short, cov)
    assert not fails and any("outside typical" in w for w in warns)
    # Only the soloist shown: the conductor/orchestra pairing is unproven -> warning, never a silent pass.
    solo_only = {"name": "Gilels plays Beethoven", "artists": [{"name": "Emil Gilels"}]}
    solo_tracks = [_t(1, 4, 18 * 60000, artists=("Emil Gilels",)), _t(1, 5, 5 * 60000, artists=("Emil Gilels",)), _t(1, 6, 11 * 60000, artists=("Emil Gilels",))]
    fails, warns = check_selection(spec, cand, solo_only, solo_tracks, cov)
    assert not fails and any("George Szell" in w and "Cleveland Orchestra" in w for w in warns)
    # Unplayable track is a hard failure.
    assert any("not playable" in f for f in check_selection(spec, cand, album, [dict(ok[0], is_playable=False)] + ok[1:], cov)[0])


def test_same_recording_for_relinking():
    a = {"name": "II. Andante con moto", "duration_ms": 300000, "artists": [{"name": "Emil Gilels"}]}
    assert same_recording(a, dict(a, duration_ms=301500))
    assert not same_recording(a, dict(a, artists=[{"name": "Murray Perahia"}]))
    assert not same_recording(a, dict(a, duration_ms=330000))


def test_playlist_name_and_frozen_seq(env):
    cfg, a, m = env
    c = a.concerts()[0]
    rp = RecordingPipeline(cfg, a, NoLLM(), sp=object())
    assert rp.playlist_name(c) == ("2026.10.15 Beethoven's Piano No.4 test demo v1", 10)  # demo concert
    cfg.raw["spotify"]["demo_concerts"] = []
    assert rp.playlist_name(c) == ("2026.10.15 Beethoven's Piano No.4 No.10", 10)
    from concert_master.recordings import wants_playlist
    assert not wants_playlist(cfg, c)  # 2026 concerts: no playlist unless demo
    assert rp.playlist_name(c, existing_seq=7)[1] == 7


def test_reminder_plan_and_dedupe(env, capsys):
    cfg, a, m = env
    c = a.concerts()[0]
    plan = {p["kind"]: p["at"] for p in notify.reminder_plan(cfg, c)}
    assert plan["prep"].isoformat() == "2026-09-24T09:00:00+12:00"  # NZDT
    assert plan["review"].isoformat() == "2026-10-16T09:00:00+13:00"
    now = dt.datetime(2026, 10, 16, 9, 5, tzinfo=cfg.tz)
    first = notify.process(cfg, a, now, log=lambda *_: None)
    assert any("Look back" in x for x in first)
    assert not any("Start preparing" in x for x in first)  # prep window long missed: recorded as skipped, never faked
    assert notify.process(cfg, a, now, log=lambda *_: None) == []  # no duplicates
    assert "skipped" in json.dumps(c.status["notifications"])


def test_daily_exits_nonzero_when_sync_fails(env, monkeypatch):
    from concert_master import cli, pipeline
    cfg, _, _ = env
    monkeypatch.setattr(pipeline.Pipeline, "daily", lambda self, push=True: {"sync": "failed: git pull --rebase failed"})
    with pytest.raises(SystemExit) as stop:
        cli.cmd_daily(cfg, SimpleNamespace(no_push=False), lambda *_: None)
    assert stop.value.code == 1


def test_publication_refuses_a_checkout_behind_its_branch(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace as NS
    from concert_master import gitsync
    origin = tmp_path / "origin.git"; work = tmp_path / "work"; stale = tmp_path / "stale"
    run = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True)
    run("git", "init", "-q", "--bare", "-b", "main", str(origin))
    run("git", "clone", "-q", str(origin), str(work))
    run("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "one", cwd=work)
    run("git", "push", "-q", "origin", "HEAD:main", cwd=work)
    run("git", "clone", "-q", str(origin), str(stale))
    run("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "two", cwd=work)
    run("git", "push", "-q", "origin", "HEAD:main", cwd=work)
    monkeypatch.delenv("CM_GIT_BRANCH", raising=False); monkeypatch.delenv("CM_GIT_REMOTE", raising=False)
    cfg = lambda root: NS(root=root, section=lambda name: {"branch": "main"} if name == "github" else {})
    assert gitsync.ensure_current(cfg(work)) == "current with main"
    with pytest.raises(RuntimeError, match="behind main"):
        gitsync.ensure_current(cfg(stale))


def test_index_and_export_import(env, tmp_path):
    cfg, a, m = env
    indexer.build(a)
    idx = json.loads((cfg.concerts_dir / "index.json").read_text())
    assert idx["concerts"][0]["program"][1].startswith("Bartók")
    assert "2026/2026-10-15-beethovens-piano-no-4/README.md" in (cfg.concerts_dir / "INDEX.md").read_text()
    english, chinese = (cfg.concerts_dir / "INDEX.md").read_text(), (cfg.concerts_dir / "INDEX.zh-CN.md").read_text()
    assert english.startswith("# APO concerts") and "(INDEX.zh-CN.md)" in english
    assert chinese.startswith("# APO 音乐会总索引") and "2026/2026-10-15-beethovens-piano-no-4/README.zh-CN.md" in chinese
    conv = [{"id": "abc", "title": "Beethoven's Piano No.4 prep", "current_node": "2", "mapping": {
        "1": {"message": {"author": {"role": "user"}, "content": {"parts": ["这首曲子为什么由独奏先开口？"]}, "create_time": 1.0}, "parent": None},
        "2": {"message": {"author": {"role": "assistant"}, "content": {"parts": ["因为……"]}, "create_time": 2.0}, "parent": "1"}}}]
    p = tmp_path / "conversations.json"
    p.write_text(json.dumps(conv, ensure_ascii=False))
    out = import_export(a, p)
    assert len(out) == 1 and "由独奏先开口" in Path(out[0]).read_text() and "因为" in Path(out[0]).read_text()


class FakeSpotify:
    """Catalogue with a suite-only album (must be rejected) and a complete-ballet album."""

    def __init__(self):
        self.playlists, self.created = {}, 0
        a = [{"name": "Pierre Boulez"}, {"name": "Chicago Symphony Orchestra"}]
        self.albums = {
            "suite": {"id": "suite", "name": "Bartók: Wooden Prince Suite", "artists": a, "release_date": "1990", "external_urls": {"spotify": "u"}},
            "full": {"id": "full", "name": "Bartók: The Wooden Prince (complete)", "artists": a, "release_date": "1992", "external_urls": {"spotify": "u"}},
        }
        self.tracks = {
            "suite": [dict(_t(1, i, 5 * 60000, f"Suite {i}"), uri=f"spotify:track:s{i}") for i in range(1, 5)],
            "full": [dict(_t(1, i, 6 * 60000, f"Part {i}"), uri=f"spotify:track:f{i}") for i in range(1, 10)],
        }

    def search(self, q, types="album", limit=10):
        return {"albums": {"items": list(self.albums.values())}}

    def album_tracks(self, aid):
        return self.tracks[aid]

    def me(self):
        return {"id": "me"}

    def my_playlists(self):
        return [{"id": k, "name": v["name"], "owner": {"id": "me"}} for k, v in self.playlists.items()]

    def create_playlist(self, name, desc):
        self.created += 1
        self.playlists["p1"] = {"name": name, "uris": []}
        return {"id": "p1"}

    def update_details(self, pid, name, desc):
        self.playlists[pid]["name"] = name

    def replace_items(self, pid, uris):
        self.playlists[pid]["uris"] = list(uris)

    def playlist_items(self, pid):
        return [{"uri": u} for u in self.playlists[pid]["uris"]]


class MatchLLM:
    """Proposes the suite first (length warning -> evidence says conflict), then the complete album."""

    def __init__(self):
        self.calls = []

    def ask(self, prompt, **k):
        self.calls.append(k.get("kind"))
        if k.get("kind") == "recording_evidence":
            return {"verdict": "conflict", "findings": "This release is the 1921 suite, not the complete ballet.",
                    "sources": [{"title": "label page", "url": "https://example.org/suite"}]}
        if self.calls.count("spotify_match") == 1:
            return {"match": {"album_id": "suite", "tracks": [[1, i] for i in range(1, 5)],
                              "coverage": [{"section": "Ballet", "tracks": [[1, i] for i in range(1, 5)]}], "reason": "suite"}}
        return {"match": {"album_id": "full", "tracks": [[1, i] for i in range(1, 10)],
                          "coverage": [{"section": "Ballet", "tracks": [[1, i] for i in range(1, 10)]}], "reason": "complete"}}


def test_match_rejects_suite_and_playlist_is_idempotent(env):
    cfg, a, m = env
    c = a.concerts()[0]
    from concert_master.recordings import _program_hash
    rec = {"program_hash": _program_hash(c.data), "criteria": CRITERIA_VERSION, "works": [{"order": 2, "spec": {
        "composer": "Béla Bartók", "work": "The Wooden Prince", "movements": ["Ballet"], "typical_duration_min": [47, 56]},
        "candidates": [{"conductor": "Pierre Boulez", "orchestra": "Chicago Symphony Orchestra", "spotify_queries": ["Bartok Wooden Prince Boulez"]},
                       {"conductor": "Pierre Boulez", "orchestra": "Chicago Symphony Orchestra", "spotify_queries": ["Bartok Wooden Prince Boulez complete"]}]}]}
    from concert_master.archive import write_json
    write_json(c.path("recordings.json"), rec)
    sp = FakeSpotify()
    llm = MatchLLM()
    rp = RecordingPipeline(cfg, a, llm, sp=sp, log=lambda *_: None)
    out = rp.match(c)
    w = out["works"][0]
    first = w["attempts"][0]
    assert first["status"] == "reject" and "outside typical" in str(first["warnings"])  # 20-min suite: evidence -> conflict
    assert w["chosen"]["status"] == "pass" and w["chosen"]["album"]["id"] == "full" and len(w["chosen"]["tracks"]) == 9
    pl = rp.build_playlist(c)
    assert pl["verified"] and pl["name"].endswith(" test demo v1") and sp.created == 1
    pl2 = rp.build_playlist(c)  # rerun updates the same playlist
    assert pl2["id"] == pl["id"] and sp.created == 1


def test_unknown_evidence_is_insufficient_not_pass(env):
    cfg, a, m = env
    c = a.concerts()[0]
    from concert_master.recordings import _program_hash
    from concert_master.archive import write_json
    write_json(c.path("recordings.json"), {"program_hash": _program_hash(c.data), "criteria": CRITERIA_VERSION, "works": [{"order": 2,
        "spec": {"composer": "Bartók", "work": "The Wooden Prince", "movements": ["Ballet"], "typical_duration_min": [47, 56]},
        "candidates": [{"conductor": "Pierre Boulez", "orchestra": "Chicago Symphony Orchestra"}]}]})

    class UnsureLLM:
        def ask(self, prompt, **k):
            if k.get("kind") == "recording_evidence":
                return {"verdict": "unknown", "findings": "no track list found"}
            return {"match": {"album_id": "suite", "tracks": [[1, i] for i in range(1, 5)],
                              "coverage": [{"section": "Ballet", "tracks": [[1, i] for i in range(1, 5)]}]}}

    out = RecordingPipeline(cfg, a, UnsureLLM(), sp=FakeSpotify(), log=lambda *_: None).match(c)
    w = out["works"][0]
    assert w["chosen"] is None and w["attempts"][0]["status"] == "insufficient"


def test_series_matching_tolerates_page_wording():
    from concert_master.orchestra import match_series
    labels = ["Classic Series", "The New Zealand Herald Premier Series"]
    assert match_series("NZ Herald Premier Series", labels) == "The New Zealand Herald Premier Series"
    assert match_series("Premier Series", labels) == "The New Zealand Herald Premier Series"
    assert match_series("Classic Series", labels) == "Classic Series"
    assert match_series("Family Series", labels) is None and match_series(None, labels) is None


def test_criteria_upgrade_keeps_v0_and_demo_gets_new_playlist(env):
    cfg, a, m = env
    c = a.concerts()[0]
    from concert_master.archive import write_json
    from concert_master.recordings import archive_previous_selection
    write_json(c.path("recordings.json"), {"works": []})  # made under criteria 1 (unversioned)
    write_json(c.path("playlist.json"), {"id": "old", "name": "2026.10.15 Beethoven's Piano No.4 test demo", "seq": 1})
    c.path("listening-guide.md").write_text("old guide")
    assert archive_previous_selection(c) == "v0"
    assert c.path("playlist.v0.json").exists() and c.path("recordings.v0.json").exists()
    assert c.path("listening-guide.v0.md").read_text() == "old guide"
    sp = FakeSpotify()
    rp = RecordingPipeline(cfg, a, NoLLM(), sp=sp, log=lambda *_: None)
    write_json(c.path("recordings.json"), {"criteria": CRITERIA_VERSION, "works": []})
    pl = rp.build_playlist(c)
    assert pl["id"] != "old" and sp.created == 1 and pl["name"].endswith("test demo v1")
    assert archive_previous_selection(c) is None  # already on current criteria


def test_repeated_section_names_like_promenade():
    spec = {"movements": ["Promenade", "Gnomus", "Promenade", "Il vecchio castello"]}
    cand = {}
    album = {"name": "Pictures", "artists": []}
    tr = [_t(1, i, 60000) for i in range(1, 5)]
    cov = [{"section": n, "tracks": [[1, i]]} for i, n in enumerate(spec["movements"], 1)]
    assert check_selection(spec, cand, album, tr, cov)[0] == []
    swapped = [cov[1], cov[0], cov[2], cov[3]]
    assert check_selection(spec, cand, album, tr, swapped)[0]  # Gnomus before the first Promenade
    assert any("not covered" in f for f in check_selection(spec, cand, album, tr[:3], cov[:3])[0])


PAGE = """<html><body>
<header class="site-header"><nav class="main-menu"><a>Classic Series</a><a>The New Zealand Herald Premier Series</a></nav></header>
<main><article><header class="event-header"><span class="event-series">NZ Herald Premier Series</span><h1>Mahler 1</h1></header>
<p>Thursday 26 November 2026, 7:30pm</p></article>
<section class="related"><div class="card"><span class="tag">Classic Series</span><a>Pictures at an Exhibition</a></div></section></main>
<footer><a>Classic Series</a></footer></body></html>"""


def test_series_contexts_skip_navigation_and_find_event_header():
    from concert_master.orchestra import page_text, series_contexts
    labels = ["Classic Series", "The New Zealand Herald Premier Series"]
    ctx = series_contexts(PAGE, labels)
    assert {c["label"] for c in ctx} == set(labels)  # event header + related teaser, not menu/footer
    assert any("event-header" in c["where"] and "Premier" in c["text"] for c in ctx)
    assert "NZ Herald Premier Series" in page_text(PAGE)  # the header inside the article is read; the site's own menu is not


def test_extract_uses_page_markers(env):
    cfg, a, m = env
    from concert_master.orchestra import Monitor

    class SaysClassic:
        def ask(self, prompt, **k):
            assert "event-header" in prompt  # model sees where the labels are
            return {"series": "NZ Herald Premier Series", "performances": [{"date": "2026-11-26"}]}

    mon = Monitor(cfg, a, SaysClassic(), log=lambda *_: None)
    facts = mon.extract("https://aucklandphil.nz/concert/mahler-1/", PAGE, "", "")
    assert facts["series"] == "The New Zealand Herald Premier Series"
    only = PAGE.replace('<section class="related"><div class="card"><span class="tag">Classic Series</span><a>Pictures at an Exhibition</a></div></section>', "")

    class Wrong:
        def ask(self, prompt, **k):
            return {"series": None, "performances": [{"date": "2026-11-26"}]}

    assert Monitor(cfg, a, Wrong(), log=lambda *_: None).extract("u", only, "", "")["series"] == "The New Zealand Herald Premier Series"


def test_evidence_without_source_is_insufficient(env):
    cfg, a, m = env
    c = a.concerts()[0]
    from concert_master.recordings import _program_hash
    from concert_master.archive import write_json
    write_json(c.path("recordings.json"), {"program_hash": _program_hash(c.data), "criteria": CRITERIA_VERSION, "works": [{"order": 2,
        "spec": {"composer": "Bartók", "work": "The Wooden Prince", "movements": ["Ballet"], "typical_duration_min": [47, 56]},
        "candidates": [{"conductor": "Pierre Boulez", "orchestra": "Chicago Symphony Orchestra", "soloists": ["John Aler"]}]}]})

    class Unsourced:
        def ask(self, prompt, **k):
            if k.get("kind") == "recording_evidence":
                return {"verdict": "confirmed", "findings": "metadata looks right", "sources": []}
            return {"match": {"album_id": "full", "tracks": [[1, i] for i in range(1, 10)],
                              "coverage": [{"section": "Ballet", "tracks": [[1, i] for i in range(1, 10)]}]}}

    w = RecordingPipeline(cfg, a, Unsourced(), sp=FakeSpotify(), log=lambda *_: None).match(c)["works"][0]
    assert w["chosen"] is None and w["attempts"][0]["status"] == "insufficient"
    assert w["attempts"][0]["evidence"]["verdict_given"] == "confirmed"


def test_wording_only_change_keeps_downstream(env):
    cfg, a, m = env
    c = a.concerts()[0]
    c.set_stage("recordings", "done")

    class NotMaterial:
        def ask(self, prompt, **k):
            return {"material_change": False, "summary": "same works, wording only"}

    m.llm = NotMaterial()
    reworded = json.loads(json.dumps(FACTS))
    reworded["program"][0]["composer"] = "Ludwig van Beethoven"
    assert m.upsert(FACTS["url"], reworded, "h9", c) == ("changed", c.id)
    assert c.stage("recordings")["state"] == "done" and "program_changed_at" not in c.status
    assert "wording" in c.data["history"][-1]["change"]


def test_prose_section_list_is_not_a_checklist():
    spec = {"movements": ["Continuous one-act ballet in three tableaux, played without breaks; numbering differs between editions, so no fixed list is given here."]}
    fails, warns = check_selection(spec, {}, {"name": "x", "artists": []}, [_t(1, 1, 60000)], [])
    assert not fails and any("no reliable section list" in w for w in warns)


def test_existing_playlist_is_never_shrunk(env):
    cfg, a, m = env
    c = a.concerts()[0]
    from concert_master.archive import write_json
    write_json(c.path("playlist.json"), {"id": "p1", "name": "x", "seq": 1, "criteria": CRITERIA_VERSION, "missing_works": []})
    write_json(c.path("recordings.json"), {"criteria": CRITERIA_VERSION, "works": [
        {"order": 1, "spec": {"work": "Concerto"}, "chosen": {"tracks": [{"uri": "u1", "name": "I", "duration_ms": 1}]}},
        {"order": 2, "spec": {"work": "Ballet"}, "chosen": None}]})
    sp = FakeSpotify()
    sp.playlists["p1"] = {"name": "x", "uris": ["u1", "u2"]}
    with pytest.raises(RuntimeError, match="would drop"):
        RecordingPipeline(cfg, a, NoLLM(), sp=sp, log=lambda *_: None).build_playlist(c)
    assert sp.playlists["p1"]["uris"] == ["u1", "u2"]


def test_leads_are_second_tier_and_need_sourced_evidence(env):
    cfg, a, m = env
    c = a.concerts()[0]
    from concert_master.archive import write_json
    write_json(c.path("recordings.json"), {"criteria": CRITERIA_VERSION, "works": [{"order": 2,
        "spec": {"composer": "Bartók", "work": "The Wooden Prince", "movements": ["Ballet"], "typical_duration_min": [47, 56]},
        "candidates": [], "leads": [{"conductor": "Pierre Boulez", "orchestra": "Chicago Symphony Orchestra", "what_is_unverified": "catalogue no."}]}]})
    seen = []

    class LeadLLM:
        def ask(self, prompt, **k):
            seen.append(k.get("kind"))
            if k.get("kind") == "recording_evidence":
                assert "unverified lead" in prompt
                return {"verdict": "confirmed", "findings": "DG 435 863-2", "sources": [{"title": "DG", "url": "https://example.org/dg"}]}
            return {"match": {"album_id": "full", "tracks": [[1, i] for i in range(1, 10)],
                              "coverage": [{"section": "Ballet", "tracks": [[1, i] for i in range(1, 10)]}]}}

    rp = RecordingPipeline(cfg, a, LeadLLM(), sp=FakeSpotify(), log=lambda *_: None)
    w = rp.match(c)["works"][0]
    assert w["chosen"]["tier"] == "lead" and "recording_evidence" in seen
    # An unresolved work is not retried on every scheduled run.
    w["chosen"] = None
    write_json(c.path("recordings.json"), {"criteria": CRITERIA_VERSION, "works": [w]})
    seen.clear()
    rp.retry_now = False
    rp.match(c)
    assert seen == []


def test_candidates_need_a_checked_review_under_the_owner_standard():
    # MusicWeb and Presto count; label pages, dead links and retail copy do not.
    from concert_master.recordings import enforce_professional_sources, publication_of
    assert publication_of("https://www.gramophone.co.uk/reviews/x") == "Gramophone"
    assert publication_of("https://www.musicweb-international.com/x") == "MusicWeb International"
    assert publication_of("https://www.prestomusic.com/classical/products/1") == "Presto Music"
    assert publication_of("https://someblog.example/x") is None
    works = [{"candidates": [
        {"conductor": "Kubelik", "sources": [{"url": "https://www.musicweb-international.com/a", "kind": "review"}]},
        {"conductor": "Bernstein", "sources": [{"url": "https://www.gramophone.co.uk/c", "kind": "review"},
                                               {"url": "https://www.bbc.co.uk/programmes/d", "kind": "comparative survey"}]},
        {"conductor": "Walter", "sources": [{"url": "https://www.gramophone.co.uk/dead", "kind": "review"}]},
        {"conductor": "Label page only", "sources": [{"url": "https://www.gramophone.co.uk/f", "kind": "identity"},
                                                     {"url": "https://someblog.example/g", "kind": "review"}]}]}]
    enforce_professional_sources(works, check_url=lambda u: not u.endswith("/dead"))
    w = works[0]
    assert [c["conductor"] for c in w["candidates"]] == ["Kubelik", "Bernstein"]
    demoted = {c["conductor"]: c for c in w["leads"]}
    assert set(demoted) == {"Walter", "Label page only"}
    assert demoted["Walter"]["dead_links"] == ["https://www.gramophone.co.uk/dead"]


SAMPLE_NAME = "2026-10-06-sample-discussion.md"
SAMPLE_DISCUSSION = """# 2026-10-06 · 示例讨论 · 双方对话原文

关联场次：2026-10-15-beethovens-piano-no-4
附件说明：这是为测试编的示例，不是真实对话。

---

## 消息 1 · 用户原文

开头那几个和弦要听什么？

---

## 消息 2 · ChatGPT 原文

可以先听三件事：

- 和弦的**音量**有多轻
- 乐队接进来时换到了哪个调
- 钢琴隔了多久才再次开口

---

## 消息 3 · 用户原文

好，我到时候数一数。
"""


def _concert_with_discussion(env, files: dict[str, str]):
    cfg, a, m = env
    c = a.concerts()[0]
    d = c.path("discussion")
    d.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (d / name).write_text(text)
    return cfg, c


def test_chatgpt_file_reaches_writing_bundle_complete(env):
    from concert_master import discussions
    from concert_master.handoff import build_bundle
    real = SAMPLE_DISCUSSION
    cfg, c = _concert_with_discussion(env, {SAMPLE_NAME: real})
    merged = discussions.merge(c)
    assert merged["counts"] == {"user": 2, "assistant": 1}
    assert [x.role for x in merged["messages"]] == ["user", "assistant", "user"]
    bundle, manifest = build_bundle(cfg, c)
    out = (Path(bundle) / "discussion-full.md").read_text()
    body = real.split("\n---\n", 1)[1]
    for line in body.splitlines():  # every line of both sides' messages is in the bundle
        if line.strip() and line.strip() != "---" and not line.startswith("## 消息"):
            assert line in out, line
    assert "附件说明" in out  # archive note travels with the source
    assert c.path("discussion", SAMPLE_NAME).read_text() == real  # original untouched
    assert manifest["discussion"]["counts"] == {"user": 2, "assistant": 1}


def test_same_discussion_in_file_and_issue_log_counted_once(env):
    from concert_master import discussions
    direct = ("# t\n\n---\n\n## 消息 1 · 用户原文\n\n第二乐章为什么弦乐那么强硬？\n\n---\n\n"
              "## 消息 2 · ChatGPT 原文\n\n因为弦乐齐奏代表复仇女神，钢琴代表俄耳甫斯。\n")
    issue_log = ("# 讨论全文\n\n---\n<!-- comment 1 -->\n## 演前 · 2026-10-07T08:00:00Z · bot\n\n"
                 "**ChatGPT（上一轮回复）**：\n（对话开始）\n\n**用户**：\n第二乐章为什么弦乐那么强硬？\n\n"
                 "---\n<!-- comment 2 -->\n## 演前 · 2026-10-07T08:05:00Z · bot\n\n"
                 "**ChatGPT（上一轮回复）**：\n因为弦乐齐奏代表复仇女神，钢琴代表俄耳甫斯。\n\n**用户**：\n那钢琴最后赢了吗？\n")
    cfg, c = _concert_with_discussion(env, {"2026-10-07-orpheus.md": direct, "chatgpt-log.md": issue_log})
    merged = discussions.merge(c)
    assert merged["counts"] == {"user": 2, "assistant": 1}  # the new question from the issue log is kept
    assert len(merged["duplicates"]) == 2
    assert all(x.source.endswith("2026-10-07-orpheus.md") for x in merged["messages"][:2])


def test_unmarked_discussion_file_is_kept_whole(env):
    from concert_master import discussions
    cfg, c = _concert_with_discussion(env, {"2026-10-08-notes.md": "我：现场比录音更轻。\nChatGPT：大厅混响会吃掉弱音。\n"})
    merged = discussions.merge(c)
    assert merged["messages"] == [] and len(merged["whole_files"]) == 1
    assert "大厅混响会吃掉弱音" in discussions.render(c, merged)


def test_empty_generated_issue_log_is_ignored(env):
    from concert_master import discussions
    cfg, c = _concert_with_discussion(env, {"chatgpt-log.md": "# 讨论全文\n\n> 来源：GitHub issue #1 的全部评论\n"})
    assert discussions.sources(c) == [] and discussions.merge(c)["whole_files"] == []


def test_export_import_for_named_concert_skips_unrelated_history(env, tmp_path):
    cfg, a, m = env
    c = a.concerts()[0]
    t0 = dt.datetime(2026, 10, 10, tzinfo=dt.timezone.utc).timestamp()

    def conv(cid, title, text, ts):
        return {"id": cid, "title": title, "create_time": ts, "current_node": "1",
                "mapping": {"1": {"message": {"author": {"role": "user"}, "content": {"parts": [text]}, "create_time": ts}, "parent": None}}}

    convs = [conv("a", "prep", "Sophia Liu 的贝多芬第四，Steffens 会怎么处理？", t0),
             conv("b", "recipe", "how long to bake bread", t0),
             conv("c", "old", "Beethoven Liu Steffens", t0 - 400 * 86400)]
    p = tmp_path / "conversations.json"
    p.write_text(json.dumps(convs, ensure_ascii=False))
    out = import_export(a, p, concert_id=c.id)
    assert len(out) == 1 and out[0].endswith("export-a.md")


def test_serve_read_only_api(env):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from concert_master.serve import make_handler
    cfg, a, m = env
    indexer.build(a)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cfg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        idx = json.loads(urllib.request.urlopen(base + "/concerts/index.json").read())
        assert idx["concerts"][0]["id"] == "2026-10-15-beethovens-piano-no-4"
        one = json.loads(urllib.request.urlopen(base + "/api/concert/2026-10-15").read())
        assert "README.md" in one["files"]
        r = urllib.request.urlopen(base + "/concerts/2026/2026-10-15-beethovens-piano-no-4/concert.json")
        assert r.headers.get("Access-Control-Allow-Origin") is None
        import urllib.error
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/concerts/../config.example.toml")
    finally:
        srv.shutdown()


def test_cjk_punctuation_normalised():
    from concert_master.research import cjk_punct, split_meta
    s = '贝多芬(Ludwig van Beethoven,1770–1827)出生在波恩,后来写下"英雄"。见 https://example.org/a,b [1]'
    out = cjk_punct(s)
    assert out.startswith("贝多芬（Ludwig van Beethoven,1770–1827）出生在波恩，后来写下“英雄”。")
    assert "https://example.org/a,b" in out
    body, meta = split_meta('# t\n正文\n```json\n{"tagline_en": "x", "people": []}\n```')
    assert body == "# t\n正文" and meta["tagline_en"] == "x"


def test_meta_punctuation_keeps_json_valid():
    from concert_master.research import punct_values
    m = punct_values({"tagline_zh": '一首"轻声"开场,遇上巴托克', "people": [{"name": "A", "bio_zh": "曾任首席(柏林),后转行"}]})
    assert m["tagline_zh"] == "一首“轻声”开场，遇上巴托克" and m["people"][0]["bio_zh"] == "曾任首席（柏林），后转行"


def test_codex_backend_invocation(tmp_path):
    import stat
    from concert_master.llm import LLM
    fake = tmp_path / "codex"
    log = tmp_path / "args.txt"
    fake.write_text(f"""#!/usr/bin/env python3
import sys
args = sys.argv[1:]
open({str(log)!r}, "w").write(" ".join(args) + "\\n" + sys.stdin.read())
out = args[args.index("--output-last-message") + 1]
open(out, "w").write('done ```json {{"ok": true}}```')
""")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    raw = json.loads(json.dumps(load_config().raw))
    raw["llm"].update(backend="codex", codex_bin=str(fake))
    cfg = Config(raw=raw, root=tmp_path)
    (tmp_path / "local").mkdir()
    assert LLM(cfg).ask("hello prompt", kind="t", research=True) == {"ok": True}
    args, stdin = log.read_text().split("\n", 1)
    assert args.startswith("--search exec --skip-git-repo-check --sandbox read-only") and args.endswith(" -")
    assert stdin == "hello prompt"


def test_daily_does_not_visit_apo_by_default(env, monkeypatch):
    cfg, a, m = env
    from concert_master import pipeline
    seen = {}

    monkeypatch.setattr(pipeline.Pipeline, "run", lambda self, **k: seen.update(k) or {"concerts": {}})
    monkeypatch.setattr(pipeline.Pipeline, "pull_discussions", lambda self: {})
    monkeypatch.setattr(pipeline.gitsync, "sync", lambda *a, **k: "ok")
    pipeline.Pipeline(cfg, log=lambda *_: None).daily(push=False)
    assert seen["monitor"] is False


def test_strip_persona_drops_codex_self_intro_only():
    from concert_master.llm import strip_persona
    assert strip_persona("我是 GPT-6，穿着黑色大衣。\n\n这场音乐会的选版……") == "这场音乐会的选版……"
    assert strip_persona("## 1. 贝多芬\n我是谁并不重要。") == "## 1. 贝多芬\n我是谁并不重要。"


def test_private_reaction_quote_stays_out_of_index(env):
    cfg, a, m = env
    c = a.concerts()[0]
    d = json.loads(c.path("concert.json").read_text())
    d.update(reaction_quote="私下的原话", reaction_quote_private=True)
    c.path("concert.json").write_text(json.dumps(d, ensure_ascii=False))
    indexer.build(a)
    assert json.loads((cfg.concerts_dir / "index.json").read_text())["concerts"][0]["reaction_quote"] is None
    assert json.loads(c.path("concert.json").read_text())["reaction_quote"] == "私下的原话"


def test_site_export_is_static_and_public_only(env, tmp_path):
    from concert_master import site
    cfg, a, m = env
    c = a.concerts()[0]
    d = json.loads(c.path("concert.json").read_text())
    d.update(reaction_quote="私下的原话", reaction_quote_private=True)
    c.path("concert.json").write_text(json.dumps(d, ensure_ascii=False))
    (c.path("discussion")).mkdir(exist_ok=True)
    (c.path("discussion") / "chat.md").write_text("私下讨论")
    out = tmp_path / "site"
    assert site.export(cfg, out)["concerts"] == 1
    assert "window.CM_STATIC = true" in (out / "index.html").read_text()
    assert (out / "static" / "marked.min.js").exists()
    one = json.loads((out / "concerts" / f"{c.id}.json").read_text())
    assert set(one) == {"concert", "files", "meta", "english"} and not any(k.startswith("discussion") for k in one["files"])
    blob = "".join(p.read_text() for p in out.rglob("*.json"))
    assert "私下" not in blob


def test_season_check_records_new_concerts_and_publishes_safely(env, monkeypatch, tmp_path):
    from concert_master import season, site
    cfg, a, m = env

    class FakePipeline:  # stands in for `cm run`: the APO check finds one new concert
        def __init__(self, cfg, log):
            pass

        def run(self, **kwargs):
            facts = json.loads(json.dumps(FACTS))
            facts.update(url="https://aucklandphil.nz/concert/new-season-opener/", title="New Season Opener")
            facts["performances"][0]["date"] = "2027-03-04"
            m.upsert(facts["url"], facts, "h2", None)
            return {"monitor": {"new": 1}}

    monkeypatch.setattr("concert_master.pipeline.Pipeline", FakePipeline)
    rec = season.run(cfg, lambda *x: None, trigger="online")
    assert rec["state"] == "done" and rec["trigger"] == "online"
    assert len(rec["new_concerts"]) == 1 and rec["new_concerts"][0].startswith("2027-03-04-")
    pub = season.public(season.last(cfg))
    assert "report" not in pub and pub["new_concerts"] == rec["new_concerts"]

    monkeypatch.setattr(site, "chatgpt_project_url", lambda cfg: "https://chatgpt.com/g/g-p-example/project")
    out = tmp_path / "site"
    site.export(cfg, out)
    assert json.loads((out / "season-check.json").read_text())["new_concerts"] == rec["new_concerts"]
    assert 'CM_CHATGPT_PROJECT_URL' not in (out / 'index.html').read_text()
    assert 'chatgpt.com' not in (out / 'index.html').read_text()
    assert 'https://chatgpt.com/g/g-p-example/project' in (out / 'api/action.mjs').read_text()
    assert (out / "api" / "action.mjs").exists()
    assert not (out / "api" / "concert").exists()
    assert 'window.CM_SEASON_URL' not in (out / "index.html").read_text()


def test_season_check_failure_is_recorded(env, monkeypatch):
    from concert_master import season

    class Broken:
        def __init__(self, cfg, log):
            pass

        def run(self, **kwargs):
            raise RuntimeError("APO site unreachable")

    monkeypatch.setattr("concert_master.pipeline.Pipeline", Broken)
    with pytest.raises(RuntimeError):
        season.run(env[0], lambda *x: None)
    rec = season.last(env[0])
    assert rec["state"] == "failed" and "unreachable" in rec["error"] and rec["finished_at"]


def test_season_monitor_skips_existing_before_fetch(env, monkeypatch):
    cfg, archive, monitor = env
    concert = archive.concerts()[0]
    before = {p.name: p.read_bytes() for p in concert.dir.iterdir() if p.is_file()}
    monkeypatch.setattr(monitor, "discover", lambda: [concert.data["url"]])
    def unexpected_fetch(url):
        raise AssertionError("existing concert must not be fetched or re-extracted")
    monkeypatch.setattr("concert_master.orchestra.http_get", unexpected_fetch)
    result = monitor.run(dt.date(2026, 10, 10), new_only=True)
    assert result["new"] == result["changed"] == []
    assert result["skipped"] == 1
    assert before == {p.name: p.read_bytes() for p in concert.dir.iterdir() if p.is_file()}


def test_season_pipeline_processes_only_new_concerts(env, monkeypatch):
    from concert_master.pipeline import Pipeline
    cfg, archive, monitor = env
    existing = archive.concerts()[0]
    pipe = Pipeline(cfg, log=lambda *a: None)
    monkeypatch.setattr(pipe, "today", lambda: dt.date(2026, 10, 10))
    processed = []
    monkeypatch.setattr(pipe, "process", lambda c, *args: processed.append(c.id) or {})
    def discover_new(self, today, **kwargs):
        assert kwargs["new_only"] is True
        facts = json.loads(json.dumps(FACTS))
        facts["performances"][0]["date"] = "2027-03-04"
        url = "https://aucklandphil.nz/concert/new-season/"
        self.upsert(url, facts, "new", None)
        return {"new": [c.id for c in archive.concerts() if c.id != existing.id], "errors": []}
    monkeypatch.setattr(Monitor, "run", discover_new)
    result = pipe.run(new_only=True, push=False)
    assert len(processed) == 1 and existing.id not in processed
    assert set(result["concerts"]) == set(processed)


def test_season_deployment_failure_cannot_report_success(env, monkeypatch):
    from concert_master import season
    class Empty:
        def __init__(self, cfg, log):
            pass
        def run(self, **kwargs):
            return {}
    monkeypatch.setattr("concert_master.pipeline.Pipeline", Empty)
    def fail(cfg):
        raise RuntimeError("private provider diagnostic")
    monkeypatch.setattr("concert_master.site.deploy", fail)
    with pytest.raises(RuntimeError, match="season check deployment failed"):
        season.run(env[0], lambda *x: None, deploy=True)
    rec = season.last(env[0])
    assert rec["state"] == "failed" and rec["deploy"] == "failed"
    assert "private" not in str(rec)


def test_deploy_uses_isolated_snapshot(env, tmp_path, monkeypatch):
    from concert_master import site
    from types import SimpleNamespace
    cfg, archive, _ = env
    cfg.raw["site"] = {"out_dir": str(tmp_path / "shared-preview"), "deploy_command": "fixture-deploy"}
    c = archive.concerts()[0]
    c.set_stage("guide", "done")
    def fake_deploy(command, **kwargs):
        snapshot = Path(kwargs["cwd"])
        assert snapshot != site.out_dir(cfg)
        site.out_dir(cfg).mkdir()
        (site.out_dir(cfg) / "index.html").write_text("synthetic concurrent preview")
        data = json.loads((snapshot / "concerts" / f"{c.id}.json").read_text())
        assert data["concert"]["stages"]["guide"] == "done"
        assert "synthetic concurrent preview" not in (snapshot / "index.html").read_text()
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(site.subprocess, "run", fake_deploy)
    assert site.deploy(cfg) == "deployed isolated public snapshot"


def test_background_git_uses_explicit_remote(env, monkeypatch):
    from concert_master import gitsync
    from types import SimpleNamespace
    cfg, _, _ = env
    calls=[]
    monkeypatch.setenv("CM_GIT_REMOTE", "git@github.com:your-name/concert-master.git")
    def fake_git(cfg,*args,**kwargs):
        calls.append(args)
        if args[:3] == ("rev-parse","--abbrev-ref","HEAD"):
            return SimpleNamespace(stdout="HEAD\n",returncode=0,stderr="")
        return SimpleNamespace(stdout="fixture ref\n",returncode=0,stderr="")
    monkeypatch.setattr(gitsync,"_git",fake_git)
    gitsync.pull(cfg)
    assert any(args[0]=="pull" and "git@github.com:your-name/concert-master.git" in args for args in calls)
    assert all("origin" not in args for args in calls)


def test_human_confirmed_prelistening_plan_exports_without_tracks_and_only_before_programme(env):
    cfg, archive, _ = env
    concert = archive.concerts()[0]
    data = dict(concert.data); data["program"] = []; concert.save_data(data)
    playlist_id = "6YTNAKQAaLxWYcPElpIA4H"
    write_json(concert.path("listening-plan.json"), {
        "schema": "listening-plan-v1", "source": "selected_by_you",
        "confirmation_record": "decl-hisaishi-human-curation-20261016",
        "preference_fingerprint": "fixture", "playlist_id": playlist_id,
        "url": f"https://open.spotify.com/playlist/{playlist_id}", "name": "久石讓 in 武道館",
        "repertoire_confirmed_by_you": True, "order_confirmed_by_you": True,
        "order_matches_25th_budokan": True, "recording_is_budokan_live": False,
        "recording_versions_may_differ": True, "official_programme": "not_announced",
        "api_verified": False, "items_readback": "not_requested_for_prelistening",
    })
    concert.set_stage("spotify", "partial")
    status = concert.status
    status["partial_reviews"] = {"spotify": {"state": "programme_pending", "attempts": 1}}
    concert.save_status(status)
    public = indexer._summary(concert)
    assert public["playlist"] is None
    assert public["prelistening_playlist"] == {
        "url": f"https://open.spotify.com/playlist/{playlist_id}", "name": "久石讓 in 武道館",
        "verified": False, "items_state": "not_requested_for_prelistening",
        "reference_only": True, "label": "human_confirmed_prelistening",
    }
    assert public["partial_reviews"]["spotify"].get("reason") == "programme_pending"
    assert all(key not in json.dumps(public) for key in ("track_count", "tracks", "owner", "api_verified"))
    data = dict(concert.data); data["program"] = [{"composer": "Composer", "work": "Now published"}]; concert.save_data(data)
    assert indexer._summary(concert)["prelistening_playlist"] is None
    data = dict(concert.data); data["program"] = []; concert.save_data(data)
    concert.path("listening-plan.json").unlink()
    write_json(concert.path("reference-discovery.json"), {
        "status": "deferred", "human_confirmation_record": "decl-hisaishi-human-curation-20261016",
        "candidates": [{"id": playlist_id, "result": "not_public"}],
    })
    pending = indexer._summary(concert)
    assert pending["prelistening_playlist"] is None
    assert pending["prelistening_pending"] == {"label": "human_confirmed_prelistening_pending"}
    assert playlist_id not in json.dumps(pending)
