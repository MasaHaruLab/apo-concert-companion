from concert_master.recordings import (
    EVIDENCE_PROMPT,
    SELECTION_POLICY,
    check_selection,
    needs_policy_research_refresh,
    normalize_research_structure,
)


def _track(minutes=22):
    return {
        "disc_number": 1,
        "track_number": 1,
        "duration_ms": minutes * 60_000,
        "name": "Continuous work",
        "artists": [],
        "is_playable": True,
    }


def test_policy_requires_cited_evidence_without_source_backed_structure():
    # No sourced structure is checked before it rejects: the cited-evidence step must confirm completeness.
    spec = {"movements": [], "structure_required": True, "structure": {"kind": "continuous"}}
    fails, warns = check_selection(spec, {}, {"name": "release", "artists": []}, [_track()], [])
    assert not fails
    assert any("confirm from a cited source" in warning for warning in warns)


def test_continuous_work_without_sourced_duration_needs_cited_completeness():
    spec = {"movements": [], "structure_required": True,
            "structure": {"kind": "continuous", "source": {"url": "https://example.org/structure", "verified": True}},
            "typical_duration_min": [16, 20]}
    fails, warns = check_selection(spec, {}, {"name": "release", "artists": []}, [_track(17)], [])
    assert not fails
    assert any("without a sourced duration range" in warning for warning in warns)


def test_unknown_live_version_does_not_require_equivalence_to_selected_recording():
    spec = {
        "movements": [],
        "structure_required": True,
        "structure": {"kind": "continuous", "source": {"url": "https://example.org/structure", "verified": True}},
        "duration_evidence": {"range_min": 20, "range_max": 25, "source": {"url": "https://example.org/duration", "verified": True}},
        "live_version": {"status": "unknown"},
    }
    fails, warns = check_selection(spec, {}, {"name": "release", "artists": []}, [_track()], [])
    assert not fails
    assert not any("no reliable section list" in warning for warning in warns)
    assert not any("live version" in warning for warning in warns)


def test_evidence_prompt_keeps_unknown_live_edition_out_of_identity_conflicts():
    assert 'live_version.status`` is "unknown"' in EVIDENCE_PROMPT
    assert "do not call that absence a conflict" in EVIDENCE_PROMPT
    assert "missing required section is a conflict" in EVIDENCE_PROMPT


def test_sectioned_work_still_rejects_a_missing_section():
    spec = {"movements": ["I. Opening", "II. Finale"]}
    fails, _ = check_selection(spec, {}, {"name": "release", "artists": []}, [_track()], [
        {"section": "I. Opening", "tracks": [[1, 1]]},
    ])
    assert any("sections not covered" in failure for failure in fails)


def test_unchecked_or_dead_structure_sources_cannot_pass_as_continuous():
    works = [{"order": 1, "spec": {
        "movements": [],
        "structure": {"kind": "continuous", "source": {"url": "https://example.org/structure"}},
        "duration_evidence": {"range_min": 20, "range_max": 25,
                              "source": {"url": "https://example.org/duration"}},
    }}]
    normalize_research_structure(works, [{"order": 1, "version": "as_listed"}], check_url=lambda _url: False)
    fails, warns = check_selection(works[0]["spec"], {}, {"name": "release", "artists": []}, [_track()], [])
    assert works[0]["spec"]["structure"]["source"]["verified"] is False
    assert works[0]["spec"]["duration_evidence"]["source"]["verified"] is False
    assert not any("continuous" in failure for failure in fails)
    assert any("confirm from a cited source" in warning for warning in warns)


def test_normalization_marks_checked_sources_and_unknown_live_version():
    works = [{"order": 1, "spec": {
        "movements": [],
        "structure": {"kind": "continuous", "source": {"url": "https://example.org/structure"}},
        "duration_evidence": {"range_min": 20, "range_max": 25,
                              "source": {"url": "https://example.org/duration"}},
    }}]
    normalize_research_structure(works, [{"order": 1, "version": "as_listed"}], check_url=lambda _url: True)
    spec = works[0]["spec"]
    assert spec["live_version"]["status"] == "unknown"
    assert spec["selection_policy"] == SELECTION_POLICY
    assert spec["structure"]["source"]["verified"] is True
    assert spec["duration_evidence"]["source"]["verified"] is True


def test_policy_research_refresh_is_bounded_to_unresolved_missing_candidates():
    assert needs_policy_research_refresh({"chosen": None, "spec": {}, "candidates": [{"release_title": "legacy"}]})
    assert needs_policy_research_refresh({"chosen": None, "candidates": []})
    assert needs_policy_research_refresh({"chosen": None, "candidates": [{"release_title": "x"}], "attempts": [
        {"status": "reject", "failures": ["no Spotify results in bounded album and track searches"]}
    ]})
    assert not needs_policy_research_refresh({"chosen": {"status": "pass"}, "candidates": []})
    assert needs_policy_research_refresh({"chosen": {"status": "reject"}, "candidates": []})
    assert not needs_policy_research_refresh({"chosen": None, "candidates": [], "policy_research": {"policy": SELECTION_POLICY}})
    assert not needs_policy_research_refresh({"chosen": None, "spec": {"selection_policy": SELECTION_POLICY, "structure_required": True}, "candidates": [{"release_title": "x"}], "attempts": [
        {"status": "insufficient", "failures": []}
    ]})
