import json

from concert_master.archive import write_json
from concert_master.recordings import RecordingPipeline
from test_core import env

STANDARD = "owner-standard-20261006"
CURRENT = {"status": "pass", "tier": "lead", "recording": "Old / Orch / Label", "why": "值得进一步核查，不能排名。",
           "album": {"id": "old-album"}, "tracks": [{"uri": "spotify:track:old"}]}


class Research:
    def __init__(self, candidates):
        self.candidates, self.calls = candidates, 0

    def ask(self, prompt, kind, research):
        self.calls += 1
        assert kind == "recording_research" and research
        return {"works": [{"order": 1, "spec": {"work": "Piano Concerto No.4"}, "candidates": self.candidates, "leads": []}]}


def setup(env, candidates, results):
    cfg, archive, _ = env
    c = archive.concerts()[0]
    write_json(c.path("recordings.json"), {"works": [{"order": 1, "spec": {"composer": "Beethoven", "work": "Piano Concerto No.4"},
                                                      "chosen": dict(CURRENT)}]})
    rec = RecordingPipeline(cfg, archive, Research(candidates), sp=object(), log=lambda *_: None)
    tried = []
    def attempt(spec, cand, require_evidence=False, **_):
        tried.append(cand["conductor"])
        return results[cand["conductor"]]
    rec._try_candidate = attempt
    return c, rec, tried


def offline(monkeypatch):
    from concert_master import recordings
    original = recordings.enforce_professional_sources
    monkeypatch.setattr(recordings, "enforce_professional_sources", lambda works: original(works, check_url=lambda url: True))


def cand(name):
    return {"conductor": name, "orchestra": "Orch", "label": "Label", "why": f"{name} 更清楚地呈现声部。",
            "sources": [{"url": "https://www.musicweb-international.com/x", "kind": "review"}]}


def passing(album, uri):
    return {"status": "pass", "selection": {"album": {"id": album}, "tracks": [{"uri": uri}]}}


def test_no_passing_alternative_keeps_the_current_pick(env, monkeypatch):
    offline(monkeypatch)
    c, rec, tried = setup(env, [cand("New")], {"New": {"status": "reject", "failures": ["not on Spotify"]}})
    out = rec.recompare(c, ["Piano Concerto No.4"], STANDARD)
    work = json.loads(c.path("recordings.json").read_text())["works"][0]
    assert out == [{"work": "Piano Concerto No.4", "outcome": "kept_no_alternative"}]
    assert work["chosen"]["recording"] == CURRENT["recording"]
    assert rec.recompare(c, ["Piano Concerto No.4"], STANDARD)[0]["outcome"] == "already_recompared"
    assert rec.llm.calls == 1


def test_same_recording_is_confirmed_with_listener_facing_reasons(env, monkeypatch):
    offline(monkeypatch)
    c, rec, _ = setup(env, [cand("Old")], {"Old": passing("old-album", "spotify:track:old")})
    assert rec.recompare(c, ["Piano Concerto No.4"], STANDARD)[0]["outcome"] == "confirmed"
    chosen = json.loads(c.path("recordings.json").read_text())["works"][0]["chosen"]
    assert chosen["tier"] == "candidate" and chosen["accepted_under"] == STANDARD
    assert "核查" not in chosen["why"] and chosen["album"]["id"] == "old-album"


def test_better_ranked_recording_replaces_the_pick_and_keeps_the_previous_on_record(env, monkeypatch):
    offline(monkeypatch)
    c, rec, tried = setup(env, [cand("Better"), cand("Old")],
                          {"Better": passing("new-album", "spotify:track:new"), "Old": passing("old-album", "spotify:track:old")})
    assert rec.recompare(c, ["Piano Concerto No.4"], STANDARD)[0]["outcome"] == "replaced"
    work = json.loads(c.path("recordings.json").read_text())["works"][0]
    assert tried == ["Better"]
    assert work["chosen"]["album"]["id"] == "new-album"
    assert work["recompare"]["previous"]["recording"] == CURRENT["recording"]


def test_performers_named_as_objects_are_compared_as_names(env, monkeypatch):
    # Research once returned soloists as {"name": ...} objects and the label join crashed.
    offline(monkeypatch)
    soloist = {**cand("Soloist"), "orchestra": {"name": "Orch"}, "soloists": [{"name": "Lewis", "role": "piano"}]}
    c, rec, tried = setup(env, [soloist], {"Soloist": passing("new-album", "spotify:track:new")})
    assert rec.recompare(c, ["Piano Concerto No.4"], STANDARD)[0]["outcome"] == "replaced"
    work = json.loads(c.path("recordings.json").read_text())["works"][0]
    assert work["chosen"]["recording"] == "Soloist / Orch / Lewis / Label"
    assert work["candidates"][0]["soloists"] == ["Lewis"]


def test_accepting_a_pick_marks_it_without_any_model_call(env):
    c, rec, _ = setup(env, [], {})
    assert rec.accept_under_standard(c, ["Piano Concerto No.4"], STANDARD) == ["Piano Concerto No.4"]
    assert json.loads(c.path("recordings.json").read_text())["works"][0]["chosen"]["accepted_under"] == STANDARD
    assert rec.llm.calls == 0
