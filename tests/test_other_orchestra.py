"""Another orchestra needs settings only: nothing in the program or the page may stay APO's."""
import datetime as dt
import json
import re
import shutil
import tomllib

import pytest

from concert_master import setup_orchestra, site
from concert_master.archive import Archive
from concert_master.config import REPO_ROOT, load_config
from concert_master.orchestra import ConcertPages, Monitor

APO = re.compile(r"\bAPO\b|auckland|aucklandphil|乐理大师|奥克兰", re.I)
LISTING = "https://www.lakeside.example/calendar"
PAGE = """<html><head><title>Mahler 1</title></head><body><header>Lakeside</header><main><h1>Mahler 1</h1>
<p>February 12 &amp; 13, 2027 at 7:30 PM, Lakeside Hall. Masterworks</p><p>MAHLER Symphony No. 1</p>""" + "<p>word </p>" * 90 + "</main></body></html>"
FACTS = {"title": "Mahler 1", "title_zh": "马勒第一", "series": "Masterworks",
         "performances": [{"date": "2027-02-12", "time": "19:30", "venue": "Lakeside Hall"},
                          {"date": "2027-02-13", "time": "19:30", "venue": "Lakeside Hall"}],
         "artists": [], "program": [{"order": 1, "composer": "Mahler", "work": "Symphony No. 1"}], "notes": []}


class Model:
    def __init__(self, **changes):
        self.facts, self.prompts = {**FACTS, **changes}, []

    def ask(self, prompt, **_):
        self.prompts.append(prompt)
        return json.loads(json.dumps(self.facts))


@pytest.fixture
def lakeside(tmp_path, monkeypatch):
    """A copy of the repository's data, pointed at a made-up orchestra with the real command."""
    monkeypatch.delenv("CM_ORCHESTRA")
    monkeypatch.setenv("CM_CONFIG", str(tmp_path / "none.toml"))
    shutil.copy(REPO_ROOT / "tests/fixtures/apo.toml", tmp_path / "orchestra.toml")
    shutil.copytree(REPO_ROOT / "chatgpt", tmp_path / "chatgpt")
    (tmp_path / "concerts/2027/2027-01-01-old").mkdir(parents=True)
    (tmp_path / "content/en").mkdir(parents=True)
    (tmp_path / "content/en/2027-01-01-old.json").write_text("{}")
    setup_orchestra.new_orchestra(load_config(tmp_path), name="Lakeside Symphony", short_name="LSO", timezone="America/Chicago",
                                  listing=[LISTING], concert=["https://www.lakeside.example/concerts/2627/mahler-1"])
    return load_config(tmp_path)


def test_concert_addresses_of_different_sites():
    pages = ConcertPages(["/concerts/{season}/*", "https://tickets.other.example/e/*/"], "https://www.x.example/")
    assert pages.match("https://x.example/concerts/2627/mahler-1/?d=1#top") == "https://x.example/concerts/2627/mahler-1"
    assert pages.match("http://tickets.other.example/e/55") == "https://tickets.other.example/e/55/"
    assert pages.match("https://x.example/concerts/visit/parking") is None
    assert pages.match("https://x.example/concerts/2627") is None
    assert pages.match("https://x.example/concerts/2627/mahler-1/tickets") is None
    assert pages.match("https://evilx.example/concerts/2627/mahler-1") is None
    assert setup_orchestra.pattern_from_example("https://x.example/productions/2627/mahler-1/") == "/productions/{season}/*/"


def test_new_orchestra_moves_the_old_one_aside_and_writes_valid_settings(lakeside):
    root = lakeside.root
    assert not (root / "concerts/2027").exists()
    assert list((root / "local/previous-orchestra").glob("*/concerts/2027/2027-01-01-old"))
    assert list((root / "local/previous-orchestra").glob("*/orchestra.toml"))
    assert str(lakeside.tz) == "America/Chicago"
    assert tomllib.loads((root / "orchestra.toml").read_text())["orchestra"]["concert_pages"] == ["/concerts/{season}/*"]
    # Nothing chosen for APO concerts is inherited.
    assert not lakeside.section("listening_references") and not lakeside.section("performance_preferences")
    assert not lakeside.section("spotify").get("album_overrides") and not lakeside.section("spotify").get("demo_concerts")


def test_bad_answers_change_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("CM_ORCHESTRA")
    (tmp_path / "concerts").mkdir()
    with pytest.raises(SystemExit, match="timezone"):
        setup_orchestra.new_orchestra(load_config(tmp_path), name="X", short_name="X", timezone="Chicago",
                                      listing=[LISTING], concert=[LISTING + "/a"])
    with pytest.raises(SystemExit, match="full address"):
        setup_orchestra.new_orchestra(load_config(tmp_path), name="X", short_name="X", timezone="America/Chicago",
                                      listing=[LISTING], concert=["mahler"])
    assert (tmp_path / "concerts").exists() and not (tmp_path / "orchestra.toml").exists()


def test_a_season_is_read_from_settings_alone(lakeside, monkeypatch):
    pages = {LISTING: '<a href="/concerts/2627/mahler-1">a</a><a href="/concerts/2627/gala">b</a><a href="/about/us">c</a>'}
    monkeypatch.setattr("concert_master.orchestra.http_get", lambda url: pages.get(url, PAGE))
    archive, model = Archive(lakeside), Model()
    out = Monitor(lakeside, archive, model, log=lambda *_: None).run(dt.date(2026, 12, 24), limit=1)
    assert out["new"] == ["2027-02-12-gala"] and out["stopped_after"] == 1
    out = Monitor(lakeside, archive, model, log=lambda *_: None).run(dt.date(2026, 12, 24))
    assert out["new"] == ["2027-02-12-mahler-1"]
    assert "Lakeside Symphony" in model.prompts[0] and "America/Chicago" in model.prompts[0]
    assert not APO.search(model.prompts[0])
    assert archive.get("2027-02-12-mahler-1").data["series"] == "Masterworks"


def test_pages_without_works_are_left_out_and_said_so(lakeside, monkeypatch):
    monkeypatch.setattr("concert_master.orchestra.http_get", lambda url: '<a href="/concerts/2627/gala">b</a>' if url == LISTING else PAGE)
    out = Monitor(lakeside, Archive(lakeside), Model(program=[]), log=lambda *_: None).run(dt.date(2026, 12, 24))
    assert out["new"] == [] and "no works named" in out["why_not"][0]


def test_a_saved_page_replaces_a_site_that_refuses_programs(lakeside, monkeypatch):
    def refuse(url):
        raise AssertionError("the site must not be opened")
    monkeypatch.setattr("concert_master.orchestra.http_get", refuse)
    out = Monitor(lakeside, Archive(lakeside), Model(series="Invented"), log=lambda *_: None).run(
        dt.date(2026, 12, 24), only_url="https://www.lakeside.example/concerts/2627/mahler-1", saved_page=PAGE)
    assert out["new"] == ["2027-02-12-mahler-1"]
    assert Archive(lakeside).get("2027-02-12-mahler-1").data["series"] is None  # not on the page, so not kept


def test_the_page_and_the_chatgpt_files_carry_the_new_name_only(lakeside):
    html = site.web_page(lakeside)
    assert '"name": "Lakeside Symphony"' in html and "<title>LSO Concert Companion</title>" in html
    assert not APO.search(html)
    for path in (lakeside.root / "chatgpt").glob("*.md"):
        assert not re.search(r"\bAPO\b|Auckland Philharmonia", path.read_text()), path.name


def test_a_name_cannot_break_out_of_the_page(lakeside):
    lakeside.raw["orchestra"]["name"] = "</script><script>alert(1)</script>"
    assert "<script>alert(1)" not in site.web_page(lakeside)


def test_check_site_names_the_problem(lakeside, monkeypatch):
    class Reply:
        def __init__(self, text, status=200, url=LISTING):
            self.text, self.status_code, self.url = text, status, url
    said = []
    def check(reply):
        said.clear()
        monkeypatch.setattr("requests.get", lambda *a, **k: reply)
        monkeypatch.setattr("concert_master.orchestra.http_get", lambda url: PAGE)
        return setup_orchestra.check_site(lakeside, dt.date(2026, 12, 24), say=said.append), "\n".join(said)
    ok, text = check(Reply('<a href="/concerts/2627/mahler-1">a</a>'))
    assert ok and "1 concert pages" in text and "readable" in text
    ok, text = check(Reply("", 403))
    assert not ok and "refuses programs" in text and "Fix the" not in text
    ok, text = check(Reply("x", url="https://waitingroom.lakeside.example/?c=1"))
    assert not ok and "waiting room" in text
    ok, text = check(Reply('<a href="/events/one">a</a><a href="/events/two">b</a>'))
    assert not ok and "2 links like /events/one" in text


def test_no_orchestra_is_named_in_the_program():
    for path in (REPO_ROOT / "src").rglob("*"):
        if path.suffix in (".py", ".html", ".mjs"):
            hits = [line for line in path.read_text().splitlines() if APO.search(line) and "as the APO does" not in line]
            assert not hits, f"{path.name}: {hits[:3]}"


def test_a_page_without_a_declared_charset_keeps_its_accents():
    import requests
    from concert_master.orchestra import decoded
    reply = requests.Response()
    reply._content, reply.encoding = "Dvořák “New World”".encode(), "ISO-8859-1"
    reply.headers["Content-Type"] = "text/html"
    assert decoded(reply) == "Dvořák “New World”"


def test_a_talk_is_shown_only_when_its_time_or_speaker_is_known():
    from concert_master.orchestra import talk_facts
    assert talk_facts({"speaker": None, "time": {"2027-04-04": "13:10", "2027-04-02": "18:40"}})["time"] == "18:40"
    assert talk_facts({"speaker": None, "time": None, "venue": "Orchestra Hall"}) is None
    assert talk_facts(None) is None
    assert talk_facts({"speaker": "A. Speaker", "time": None})["speaker"] == "A. Speaker"


def test_dates_are_recognised_in_the_ways_orchestras_write_them():
    from concert_master.setup_orchestra import DATE
    assert all(DATE.search(t) for t in ("Fri, Apr 2, 2027", "April 8 – 13", "Thu 12 February", "2027-04-02", "4/2/2027"))
    assert not any(DATE.search(t) for t in ("2026/27 season", "Symphony No. 5", "May we suggest", "Op. 64", "first heard on December 22, 1808, in Vienna"))


def test_dates_in_the_article_header_or_ticket_form_are_read():
    from concert_master.orchestra import page_text
    text = page_text("<body><header>Site menu</header><main><article><header><p>January 30 &amp; 31, 2027</p></header>"
                     "<form><option>Sat, Jan 30, 2027, 7:30 PM</option></form><form>Join our mailing list</form></article></main></body>")
    assert "January 30 & 31, 2027" in text and "7:30 PM" in text
    assert "Site menu" not in text and "mailing list" not in text
