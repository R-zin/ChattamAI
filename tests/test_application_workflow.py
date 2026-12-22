"""Application workflow: stage rules, query generation and reconciliation."""

from __future__ import annotations

import pytest

from app.applications import workflow as w

FULL = {
    "jurisdiction": "panchayat",
    "occupancy": "A1",
    "plot_area_sqm": 250.0,
    "built_up_area_sqm": 180.0,
}


def advance(**kw):
    base = dict(
        stage="start",
        facts={},
        has_plan_drawing=False,
        manual_entry=False,
        scrutinised_version=None,
        facts_version=1,
        open_queries=0,
        acknowledge_open_queries=False,
    )
    base.update(kw)
    return w.check_advance(**base)


def test_stages_are_in_order():
    assert w.STAGES == (
        "start",
        "documents",
        "facts_review",
        "scrutiny",
        "queries",
        "fee_estimate",
        "inspection_readiness",
        "ready_to_submit",
    )


def test_start_needs_jurisdiction_and_occupancy():
    with pytest.raises(w.WorkflowError) as e:
        advance(facts={"jurisdiction": "panchayat"})
    assert e.value.code == "missing_facts" and "occupancy" in e.value.message
    assert (
        advance(facts={"jurisdiction": "panchayat", "occupancy": "A1"}) == "documents"
    )


def test_documents_need_a_drawing_or_manual_entry():
    with pytest.raises(w.WorkflowError) as e:
        advance(stage="documents")
    assert e.value.code == "no_drawing"
    assert advance(stage="documents", has_plan_drawing=True) == "facts_review"
    assert advance(stage="documents", manual_entry=True) == "facts_review"


def test_facts_review_needs_every_required_fact():
    with pytest.raises(w.WorkflowError) as e:
        advance(stage="facts_review", facts={"jurisdiction": "panchayat"})
    assert "plot_area_sqm" in e.value.message
    assert advance(stage="facts_review", facts=FULL) == "scrutiny"


def test_scrutiny_must_have_run():
    with pytest.raises(w.WorkflowError) as e:
        advance(stage="scrutiny", facts=FULL)
    assert e.value.code == "no_scrutiny"


def test_queries_stage_guards():
    with pytest.raises(w.WorkflowError) as e:
        advance(stage="queries", scrutinised_version=1, facts_version=2)
    assert e.value.code == "stale_scrutiny"
    with pytest.raises(w.WorkflowError) as e:
        advance(stage="queries", scrutinised_version=2, facts_version=2, open_queries=2)
    assert e.value.code == "open_queries"
    assert (
        advance(
            stage="queries",
            scrutinised_version=2,
            facts_version=2,
            open_queries=2,
            acknowledge_open_queries=True,
        )
        == "fee_estimate"
    )
    assert (
        advance(stage="queries", scrutinised_version=2, facts_version=2)
        == "fee_estimate"
    )


def test_stages_after_queries_need_fresh_scrutiny_and_confirmed_documents():
    done = dict(scrutinised_version=2, facts_version=2)
    assert advance(stage="fee_estimate", **done) == "inspection_readiness"
    for stage in ("fee_estimate", "inspection_readiness"):
        with pytest.raises(w.WorkflowError) as e:
            advance(stage=stage, scrutinised_version=1, facts_version=2)
        assert e.value.code == "stale_scrutiny"
    with pytest.raises(w.WorkflowError) as e:
        advance(stage="inspection_readiness", unconfirmed_items=1, **done)
    assert e.value.code == "unconfirmed_items"
    assert advance(stage="inspection_readiness", **done) == "ready_to_submit"
    assert (
        advance(
            stage="inspection_readiness",
            unconfirmed_items=3,
            acknowledge_unconfirmed_items=True,
            **done,
        )
        == "ready_to_submit"
    )


def test_last_stage_cannot_advance_and_back_moves_only_backwards():
    with pytest.raises(w.WorkflowError):
        advance(stage="ready_to_submit")
    assert w.can_go_back("queries", "facts_review")
    assert not w.can_go_back("queries", "queries")
    assert not w.can_go_back("start", "queries")
    assert not w.can_go_back("queries", "nonsense")


CHECKS = [
    {"id": "coverage", "parameter": "Ground coverage", "status": "pass"},
    {
        "id": "rear_yard",
        "parameter": "Rear yard",
        "status": "needs_input",
        "missing_facts": ["rear_setback_m"],
        "rule_reference": "KPBR 2019 Table 6",
    },
    {
        "id": "front_yard",
        "parameter": "Front yard",
        "status": "fail",
        "detail": "Front yard is 2.0 m; 3.0 m is required.",
        "rule_reference": "KPBR 2019 Table 6",
    },
    {"id": "parking", "parameter": "Parking", "status": "not_applicable"},
]


def test_queries_come_only_from_failed_or_unanswerable_checks():
    qs = w.queries_from_checks(CHECKS)
    assert [(q["check_id"], q["kind"]) for q in qs] == [
        ("rear_yard", "needs_input"),
        ("front_yard", "fail"),
    ]
    assert qs[0]["missing_facts"] == ["rear_setback_m"]
    assert "rear setback m" in qs[0]["message"]
    assert qs[1]["message"] == "Front yard is 2.0 m; 3.0 m is required."


def test_reconcile_opens_resolves_and_reopens():
    current = w.queries_from_checks(CHECKS)
    up, opened, resolved, reopened = w.reconcile({}, current, run=1)
    assert opened == ["rear_yard", "front_yard"] and not resolved and not reopened
    assert all(u["status"] == "open" and u["opened_in_run"] == 1 for u in up)

    existing = {
        "rear_yard": {"status": "answered"},  # answered but still failing
        "front_yard": {"status": "resolved"},  # fixed earlier, fails again
        "gone": {"status": "open"},  # no longer a problem
        "old": {"status": "resolved"},  # stays resolved, not touched again
    }
    up, opened, resolved, reopened = w.reconcile(existing, current, run=3)
    assert sorted(reopened) == ["front_yard", "rear_yard"]
    assert resolved == ["gone"] and not opened
    by = {u["check_id"]: u for u in up}
    assert by["front_yard"]["opened_in_run"] == 3
    assert all(u["status"] == "open" for u in up)


def test_run_diff_and_changed_facts():
    current = [{"check_id": c} for c in ("a", "b", "c")]
    assert w.run_diff(current, opened=["a"], reopened=["c"]) == ["b"]
    assert w.changed_facts(None, {"x": 1}) == []
    assert w.changed_facts({"x": 1, "y": 2}, {"x": 1, "y": 3, "z": 4}) == [
        {"fact": "y", "from": 2, "to": 3},
        {"fact": "z", "from": None, "to": 4},
    ]
