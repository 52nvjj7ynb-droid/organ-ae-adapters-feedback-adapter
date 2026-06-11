#!/usr/bin/env python3
"""Tests for the feedback-adapter pure organ.

Runs under pytest (CI) and as a plain ``python test_organ.py`` script (no
pytest required) so the organ is verifiable on any box.

Covers: the pure-organ contract shape, fail-safe behaviour, the per-interview
skip paths (actioned / anonymous / no-description), bug-vs-product routing and
the keyword classifier, description fallback to the bug_description fact, the
``.internal`` email suppression quirk, correlation-id shape, newest-first
ranking, determinism, and the connection-standard port declaration.
"""
from __future__ import annotations

import json
from pathlib import Path

from organ import (
    DATA_GAP_KEYWORDS,
    DEV_PERSONA_PROJECT_ID,
    SAM_PERSONA_PROJECT_ID,
    build_bug_directive,
    classify_feedback,
    decide,
    get_candidates,
    has_action_taken,
)

CONTRACT_KEYS = {"output", "rationale", "self_metric"}


# --------------------------------------------------------------------------- #
# Contract shape & fail-safe
# --------------------------------------------------------------------------- #

def test_contract_shape_on_empty():
    r = decide({}, {})
    assert set(r) == CONTRACT_KEYS
    assert r["output"]["candidates"] == []
    assert r["output"]["skipped"] == []
    c = r["self_metric"]["confidence"]
    assert isinstance(c, float) and 0.0 <= c <= 1.0


def test_output_keys_are_exactly_candidates_and_skipped():
    # The ports.json contract asserts decide() writes EXACTLY these keys.
    for state in ({}, {"interviews": []}, {"interviews": [{"id": 1}]}):
        assert set(decide(state, {})["output"]) == {"candidates", "skipped"}


def test_none_state_and_context_do_not_raise():
    r = decide(None, None)
    assert set(r) == CONTRACT_KEYS
    assert r["output"]["candidates"] == []


def test_non_dict_state_is_tolerated():
    r = decide("garbage", {})
    assert r["output"]["candidates"] == []


def test_non_list_interviews_is_tolerated():
    r = decide({"interviews": "nope"}, {})
    assert r["output"]["candidates"] == []
    assert r["self_metric"]["decision"] == "hold_no_rows"


def test_get_candidates_alias_is_decide():
    assert get_candidates is decide


# --------------------------------------------------------------------------- #
# Skip paths
# --------------------------------------------------------------------------- #

def test_actioned_interview_is_skipped():
    state = {"interviews": [{
        "id": 1, "summary": "broken thing",
        "key_facts": [{"theme": "action_taken", "fact": "done"}],
        "has_user": True, "user_email": "a@b.com",
    }]}
    r = decide(state, {})
    assert r["output"]["candidates"] == []
    assert r["output"]["skipped"] == [{"interview_id": 1, "reason": "already_actioned"}]


def test_anonymous_interview_is_skipped():
    state = {"interviews": [{
        "id": 2, "summary": "broken thing", "has_user": False, "user_email": None,
    }]}
    r = decide(state, {})
    assert r["output"]["candidates"] == []
    assert r["output"]["skipped"] == [{"interview_id": 2, "reason": "anonymous"}]


def test_no_description_is_skipped():
    state = {"interviews": [{
        "id": 3, "summary": "", "key_facts": [], "has_user": True, "user_email": "a@b.com",
    }]}
    r = decide(state, {})
    assert r["output"]["candidates"] == []
    assert r["output"]["skipped"] == [{"interview_id": 3, "reason": "no_description"}]


def test_malformed_row_is_skipped():
    r = decide({"interviews": ["not a dict", 42, None]}, {})
    assert r["output"]["candidates"] == []
    assert all(s["reason"] == "malformed_row" for s in r["output"]["skipped"])
    assert len(r["output"]["skipped"]) == 3


def test_email_present_without_user_is_not_anonymous():
    # has_user False but user_email present (iv.user_email path) -> not skipped.
    state = {"interviews": [{
        "id": 4, "summary": "the feature would be nice",
        "has_user": False, "user_email": "x@y.com",
    }]}
    r = decide(state, {})
    assert len(r["output"]["candidates"]) == 1


# --------------------------------------------------------------------------- #
# Classification & routing
# --------------------------------------------------------------------------- #

def test_bug_routes_to_dev():
    state = {"interviews": [{
        "id": 10, "tenant_id": 6, "summary": "the page crashes with an error",
        "has_user": True, "user_email": "a@b.com",
    }]}
    cand = decide(state, {})["output"]["candidates"][0]
    assert cand["persona_project_id"] == DEV_PERSONA_PROJECT_ID
    assert cand["directive"].startswith("Engineering — Dev:")


def test_feature_routes_to_sam():
    state = {"interviews": [{
        "id": 11, "tenant_id": 6, "summary": "please make the colours prettier",
        "has_user": True, "user_email": "a@b.com",
    }]}
    cand = decide(state, {})["output"]["candidates"][0]
    assert cand["persona_project_id"] == SAM_PERSONA_PROJECT_ID
    assert cand["directive"].startswith("Product — Sam:")


def test_data_gap_routes_to_sam():
    state = {"interviews": [{
        "id": 12, "tenant_id": 6, "summary": "I can't find the export button anywhere",
        "has_user": True, "user_email": "a@b.com",
    }]}
    cand = decide(state, {})["output"]["candidates"][0]
    assert cand["persona_project_id"] == SAM_PERSONA_PROJECT_ID


def test_bug_keyword_wins_over_data_gap():
    # contains both "missing" (data_gap) and "error" (bug) -> bug wins.
    assert classify_feedback("there is a missing field error") == "bug"


def test_classifier_buckets():
    assert classify_feedback("it crashed") == "bug"
    assert classify_feedback("how do i reset") == "data_gap"
    assert classify_feedback("just a thought") == "feature"
    assert classify_feedback("") == "feature"
    assert classify_feedback(None) == "feature"


def test_data_gap_keywords_constant_intact():
    assert "missing" in DATA_GAP_KEYWORDS


# --------------------------------------------------------------------------- #
# Description fallback & email resolution
# --------------------------------------------------------------------------- #

def test_description_falls_back_to_bug_description_fact():
    state = {"interviews": [{
        "id": 20, "tenant_id": 6, "summary": None,
        "key_facts": [{"theme": "bug_description", "fact": "Traceback on save"}],
        "has_user": True, "user_email": "a@b.com",
    }]}
    cand = decide(state, {})["output"]["candidates"][0]
    assert "Traceback on save" in cand["directive"]
    assert cand["persona_project_id"] == DEV_PERSONA_PROJECT_ID  # "traceback" is a bug kw


def test_internal_email_is_suppressed_in_bug_directive():
    state = {"interviews": [{
        "id": 21, "tenant_id": 6, "summary": "an exception is thrown",
        "has_user": True, "user_email": "svc@dataflow.internal",
    }]}
    cand = decide(state, {})["output"]["candidates"][0]
    assert "User email: (anonymous)" in cand["directive"]


def test_internal_email_does_not_skip_when_has_user():
    # .internal email with has_user True is NOT anonymous -> still fed.
    state = {"interviews": [{
        "id": 22, "summary": "crash", "has_user": True, "user_email": "x@a.internal",
    }]}
    assert len(decide(state, {})["output"]["candidates"]) == 1


def test_bug_directive_keeps_literal_interview_id_placeholder():
    # Faithful to the live wire quirk: the PATCH-URL sentence is a plain string
    # literal, so {interview_id} is emitted literally, not interpolated.
    d = build_bug_directive("boom", "a@b.com", 999)
    assert "PATCH /api/v1/feedback/{interview_id}/status" in d
    assert "Interview ID: 999" in d  # this one IS interpolated


# --------------------------------------------------------------------------- #
# correlation_id, ranking, determinism
# --------------------------------------------------------------------------- #

def test_correlation_id_shape():
    state = {"interviews": [{
        "id": 77, "summary": "broken", "has_user": True, "user_email": "a@b.com",
    }]}
    assert decide(state, {})["output"]["candidates"][0]["correlation_id"] == "feedback-77"


def test_requires_worker_type_is_none():
    state = {"interviews": [{
        "id": 78, "summary": "broken", "has_user": True, "user_email": "a@b.com",
    }]}
    assert decide(state, {})["output"]["candidates"][0]["requires_worker_type"] is None


def test_ranking_newest_first():
    state = {"interviews": [
        {"id": 1, "summary": "older bug crash", "has_user": True, "user_email": "a@b.com",
         "started_at": "2026-06-01T00:00:00"},
        {"id": 2, "summary": "newer bug crash", "has_user": True, "user_email": "a@b.com",
         "started_at": "2026-06-10T00:00:00"},
    ]}
    ids = [c["correlation_id"] for c in decide(state, {})["output"]["candidates"]]
    assert ids == ["feedback-2", "feedback-1"]


def test_missing_started_at_sorts_last():
    state = {"interviews": [
        {"id": 1, "summary": "bug crash", "has_user": True, "user_email": "a@b.com"},
        {"id": 2, "summary": "bug crash", "has_user": True, "user_email": "a@b.com",
         "started_at": "2026-06-10T00:00:00"},
    ]}
    ids = [c["correlation_id"] for c in decide(state, {})["output"]["candidates"]]
    assert ids == ["feedback-2", "feedback-1"]


def test_determinism():
    state = {"interviews": [
        {"id": 1, "summary": "crash error", "has_user": True, "user_email": "a@b.com",
         "started_at": "2026-06-01T00:00:00"},
        {"id": 2, "summary": "feature idea", "has_user": True, "user_email": "b@b.com",
         "started_at": "2026-06-02T00:00:00"},
    ]}
    assert decide(state, {}) == decide(state, {})


def test_self_metric_counts():
    state = {"interviews": [
        {"id": 1, "summary": "crash", "has_user": True, "user_email": "a@b.com"},
        {"id": 2, "summary": "", "has_user": True, "user_email": "b@b.com"},
    ]}
    m = decide(state, {})["self_metric"]
    assert m["rows_considered"] == 2
    assert m["candidates_fed"] == 1
    assert m["rows_skipped"] == 1
    assert m["decision"] == "feed"


def test_has_action_taken_helper():
    assert has_action_taken([{"theme": "action_taken"}]) is True
    assert has_action_taken([{"theme": "other"}]) is False
    assert has_action_taken(None) is False
    assert has_action_taken("nope") is False


# --------------------------------------------------------------------------- #
# Samples parse and conform
# --------------------------------------------------------------------------- #

def test_samples_conform():
    for sample in sorted(Path("samples").glob("*.json")):
        payload = json.loads(sample.read_text())
        r = decide(payload.get("state") or {}, payload.get("context") or {})
        assert set(r) == CONTRACT_KEYS, sample.name
        assert isinstance(r["output"]["candidates"], list), sample.name
        assert set(r["output"]) == {"candidates", "skipped"}, sample.name
        c = r["self_metric"]["confidence"]
        assert 0.0 <= c <= 1.0, sample.name


# --------------------------------------------------------------------------- #
# Plain-script runner (no pytest needed)
# --------------------------------------------------------------------------- #

if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        fn()
        passed += 1
        print(f"  ok  {fn.__name__}")
    print(f"\n{passed}/{len(fns)} tests passed.")
