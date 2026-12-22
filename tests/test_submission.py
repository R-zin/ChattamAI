"""Fee estimate and submission readiness (app/rules/submission.py).

Expected amounts are worked out by hand from Schedules I and II of the October
2025 amendments, whose cells tests/test_rule_data.py checks against the gazette.
"""

from __future__ import annotations

import pytest

from app.rules.models import OccupancyGroup, PlanFacts
from app.rules.submission import estimate_fees, submission_readiness


def facts(**kw) -> PlanFacts:
    base = dict(
        jurisdiction="panchayat",
        occupancy="A1",
        plot_area_sqm=400.0,
        built_up_area_sqm=180.0,
    )
    base.update(kw)
    return PlanFacts(**base)


# -- fees ----------------------------------------------------------------------------------
def test_panchayat_house():
    est = estimate_fees(facts())
    (s,) = est["scenarios"]
    assert s["application_fee"] == 500
    assert s["permit_rate_per_sqm"] == 50 and s["permit_fee"] == 9000
    assert est["total_min"] == est["total_max"] == s["total"] == 9500
    assert est["missing_facts"] == []
    assert "p.95" in est["sources"][1]["citation"]
    assert "r.Schedule" not in est["sources"][1]["citation"]


def test_municipality_shows_corporation_and_council():
    est = estimate_fees(facts(jurisdiction="municipality", occupancy="F"))
    by = {s["id"]: s for s in est["scenarios"]}
    assert by["municipal_corporation"]["total"] == 500 + 100 * 180
    assert by["municipal_council"]["total"] == 500 + 80 * 180
    assert (est["total_min"], est["total_max"]) == (14900, 18500)
    assert any("37/2026" in n for n in est["not_applied"])


@pytest.mark.parametrize(
    "area,application,rate",
    [(80, 150, 3.5), (80.5, 150, 25), (100, 150, 25), (100.5, 500, 25)]
    + [(150, 500, 25), (300, 500, 50), (300.5, 2000, 100)],
)
def test_slab_limits_belong_to_the_lower_slab(area, application, rate):
    # Category I, so the small-house exemption does not come into it.
    est = estimate_fees(facts(built_up_area_sqm=area, panchayat_category="I"))
    (s,) = est["scenarios"]
    assert (s["application_fee"], s["permit_rate_per_sqm"]) == (application, rate)


SMALL = dict(
    built_up_area_sqm=95.0,
    panchayat_category="II",
    dwelling_units=1,
    number_of_floors=2,
)


def test_small_category_two_house_is_exempt():
    est = estimate_fees(facts(**SMALL))
    assert [s["exempt"] for s in est["scenarios"]] == [True]
    assert est["total_max"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"panchayat_category": "I"},
        {"dwelling_units": 3},
        {"number_of_floors": 3},
        {"built_up_area_sqm": 101.0},
        {"occupancy": "A2", "dwelling_units": None},
        {"jurisdiction": "municipality"},
    ],
)
def test_exemption_needs_every_condition(change):
    est = estimate_fees(facts(**{**SMALL, **change}))
    assert not any(s["exempt"] for s in est["scenarios"])


def test_unstated_exemption_facts_give_a_range_not_a_guess():
    est = estimate_fees(facts(**{**SMALL, "panchayat_category": None}))
    assert est["missing_facts"] == ["panchayat_category"]
    assert est["total_min"] == 0
    assert est["total_max"] == 150 + 25 * 95


@pytest.mark.parametrize("jurisdiction", ["panchayat", "municipality"])
@pytest.mark.parametrize("occupancy", [o.value for o in OccupancyGroup])
def test_every_occupancy_can_be_estimated(jurisdiction, occupancy):
    f = facts(jurisdiction=jurisdiction, occupancy=occupancy)
    assert estimate_fees(f)["total_max"] > 0
    assert submission_readiness(f)["documents"]


# -- route ----------------------------------------------------------------------------------
def test_low_risk_house_can_self_certify_with_conditions():
    route = submission_readiness(facts())["route"]
    assert route["id"] == "self_certified" and route["basis"] == "low_risk"
    assert "it has at most 2 storeys" in route["conditions"]
    assert any("1.5 m" in c for c in route["conditions"])


def test_large_or_tall_house_needs_a_permit():
    for change in ({"built_up_area_sqm": 300.0}, {"number_of_floors": 3}):
        ready = submission_readiness(facts(**change))
        assert ready["route"]["id"] == "permit"
        assert all(s["route"] != "self_certified" for s in ready["steps"])


def test_small_industry_depends_on_the_pollution_category():
    f = dict(occupancy="G1", built_up_area_sqm=150.0)
    unknown = submission_readiness(facts(**f))["route"]
    assert any("white" in c and " or " in c for c in unknown["conditions"])
    other = submission_readiness(facts(occupancy_subtype="other_industry", **f))
    assert other["route"]["basis"] == "medium_risk_industrial"
    assert any("green" in c for c in other["route"]["conditions"])
    white = submission_readiness(facts(occupancy_subtype="pcb_white_category", **f))
    assert white["route"]["basis"] == "low_risk"
    assert not any("green" in c for c in white["route"]["conditions"])


# -- documents ------------------------------------------------------------------------------
def fire(**kw):
    docs = submission_readiness(facts(**kw))["documents"]
    return next((d for d in docs if d["id"].startswith("fire")), None)


def test_fire_clearance_cases():
    assert fire(built_up_area_sqm=1000.5)["id"] == "fire_noc"
    assert fire(building_height_m=15.5)["id"] == "fire_noc"
    assert fire(occupancy="D")["id"] == "fire_noc"
    assert fire(built_up_area_sqm=500, building_height_m=9)["id"] == "fire_declaration"
    assert fire(building_height_m=9) is None
    # Height not stated: both outcomes stay open.
    either = fire(built_up_area_sqm=500)
    assert either["id"] == "fire_declaration_or_noc"
    assert either["missing_facts"] == ["building_height_m"]
    assert "15 m" in fire()["only_if"]
    # Table A does not name these groups.
    assert fire(occupancy="D1", built_up_area_sqm=2000) is None
    assert fire(occupancy="G3", built_up_area_sqm=2000) is None


def test_municipality_says_which_procedure_is_not_sourced():
    ready = submission_readiness(facts(jurisdiction="municipality"))
    assert ready["steps"] == [] and "19A to 19F" in ready["gap"]
    assert ready["site_verification"]["sources"][0]["citation"].startswith("KMBR")
    assert submission_readiness(facts())["gap"] is None


def test_every_item_cites_a_page():
    for jurisdiction in ("panchayat", "municipality"):
        ready = submission_readiness(facts(jurisdiction=jurisdiction))
        entries = ready["documents"] + ready["clearances"] + ready["steps"]
        for entry in entries + [ready["site_verification"]]:
            assert entry["sources"], entry
            assert all(" p." in s["citation"] for s in entry["sources"])
