"""Symbolic KPBR / KMBR engine (app/rules) and the /api/v2 routes.

Expected values below are worked out by hand from the gazette tables
(G.O.(P) No.54/2025/LSGD for panchayats, No.53/2025/LSGD for municipalities);
tests/test_rule_data.py checks the data file against the gazette text itself.
"""

from typing import Dict

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.rules.evaluator import evaluate_plan_facts
from app.rules.models import ComplianceEvaluation, PlanFacts, RuleCheck

client = TestClient(app)

HOUSE = dict(
    jurisdiction="panchayat",
    occupancy="A1",
    plot_area_sqm=250.0,
    built_up_area_sqm=180.0,
    ground_coverage_sqm=100.0,
    building_height_m=8.0,
    number_of_floors=2,
    road_width_m=4.0,
    front_setback_m=3.2,
    rear_setback_m=1.6,
    side_setback_1_m=1.1,
    side_setback_2_m=1.0,
    dwelling_units=1,
)


def evaluate(**overrides) -> ComplianceEvaluation:
    facts = dict(HOUSE)
    facts.update(overrides)
    return evaluate_plan_facts(PlanFacts(**facts))


def checks(ev: ComplianceEvaluation) -> Dict[str, RuleCheck]:
    return {c.id: c for c in ev.checks}


# -- overall ------------------------------------------------------------------------------
def test_house_that_meets_every_limit_passes_with_sourced_citations():
    ev = evaluate()
    assert ev.status == "pass" and ev.is_compliant
    assert ev.violations == [] and ev.missing_facts == []
    assert ev.rules_version == "KPBR 2019 as amended to 2025-10-29"
    assert ev.summary_verdict.startswith("No issues found in the 6 checks run")
    by_id = checks(ev)
    assert by_id["parking"].status == "not_applicable"  # one house is not an apartment
    assert "G.O.(P) No.54/2025/LSGD p.43-44" in by_id["coverage"].rule_reference
    assert "Table 4" in by_id["front_yard"].rule_reference
    for check in ev.checks:
        assert check.sources, check.id
        assert all(s.url.startswith("https://") for s in check.sources)
    assert any("Rule 23" in item for item in ev.not_checked)


def test_verdict_never_claims_approval():
    for ev in (
        evaluate(),
        evaluate(ground_coverage_sqm=200.0),
        evaluate(dwelling_units=None),
    ):
        text = ev.summary_verdict.lower()
        assert (
            "approved" not in text and "certif" not in text and "compliant" not in text
        )


def test_status_is_incomplete_when_a_needed_fact_is_missing():
    ev = evaluate(dwelling_units=None)
    assert ev.status == "incomplete" and not ev.is_compliant
    assert ev.violations == []
    assert ev.missing_facts == ["dwelling_units"]
    assert checks(ev)["parking"].status == "needs_input"
    assert ev.summary_verdict.startswith("Incomplete: 1 check needs more information")


# -- coverage (Table 6) ---------------------------------------------------------------------
def test_coverage_above_both_category_limits_fails_without_the_category():
    ev = evaluate(ground_coverage_sqm=170.0)  # 68 %: above 65 (Cat I) and 60 (Cat II)
    cov = checks(ev)["coverage"]
    assert cov.status == "fail" and ev.status == "fail"
    assert [v.parameter for v in ev.violations] == ["Ground Coverage"]
    assert (
        "Category I panchayat" in cov.detail and "Category II panchayat" in cov.detail
    )
    # The violation states the shortfall that holds in either category: against
    # the more lenient 65 %, never against a limit of 0.
    (violation,) = ev.violations
    assert cov.required_value == 65 and violation.required_value == 65
    assert violation.actual_value == 68 and violation.deficit == 3
    assert ev.max_coverage_percent is None  # the limit depends on the category


def test_parking_short_for_every_subtype_reports_the_smallest_shortfall():
    # Table 10: schools 1 space per 300 m², higher education 1 per 120 m².
    ev = evaluate(
        occupancy="B",
        panchayat_category="I",
        plot_area_sqm=2000.0,
        built_up_area_sqm=1300.0,
        total_floor_area_sqm=1200.0,
        ground_coverage_sqm=600.0,
        dwelling_units=None,
        parking_slots_provided=2,
    )
    park = checks(ev)["parking"]
    assert park.status == "fail"
    (violation,) = [v for v in ev.violations if v.parameter == "Car Parking Slots"]
    assert violation.required_value == 4 and violation.deficit == 2  # school: 4
    assert ev.parking_required is None  # 4 or 10 depending on the sub-type


def test_coverage_between_category_limits_needs_the_category():
    ev = evaluate(ground_coverage_sqm=155.0)  # 62 %
    cov = checks(ev)["coverage"]
    assert cov.status == "needs_input"
    assert cov.missing_facts == ["panchayat_category"]
    assert (
        checks(evaluate(ground_coverage_sqm=155.0, panchayat_category="I"))[
            "coverage"
        ].status
        == "pass"
    )
    cat2 = checks(evaluate(ground_coverage_sqm=155.0, panchayat_category="II"))[
        "coverage"
    ]
    assert cat2.status == "fail" and cat2.required_value == 60


def test_municipality_has_a_single_coverage_limit():
    ev = evaluate(jurisdiction="municipality", ground_coverage_sqm=165.0)  # 66 %
    cov = checks(ev)["coverage"]
    assert cov.status == "fail" and cov.required_value == 65
    assert ev.rules_version == "KMBR 2019 as amended to 2025-10-29"
    assert "G.O.(P) No.53/2025/LSGD" in cov.rule_reference
    assert any("G.O.(P) No.37/2026/LSGD" in item for item in ev.not_checked)


def test_worship_buildings_have_fifty_percent_coverage():
    ev = evaluate(
        occupancy="D",
        occupancy_subtype="worship",
        panchayat_category="I",
        plot_area_sqm=1000.0,
        built_up_area_sqm=450.0,
        ground_coverage_sqm=450.0,  # 45 %: above the 40 % D row, within 50 % for worship
        front_setback_m=6.0,
        rear_setback_m=2.0,
        side_setback_1_m=2.0,
        side_setback_2_m=2.0,
        parking_slots_provided=30,
    )
    cov = checks(ev)["coverage"]
    assert cov.status == "pass" and cov.required_value == 50
    assert any(s.rule == "27(2)(iii)" for s in cov.sources)


# -- FSI (Table 6) ----------------------------------------------------------------------------
def test_fsi_uses_total_floor_area_and_reports_the_fee_tier():
    ev = evaluate(
        panchayat_category="I",
        plot_area_sqm=200.0,
        built_up_area_sqm=760.0,
        total_floor_area_sqm=700.0,  # FSI 3.5: above 3 (no fee), within 4 (fee)
        ground_coverage_sqm=120.0,
        building_height_m=13.0,
        number_of_floors=4,
        front_setback_m=3.5,
        rear_setback_m=2.0,
        side_setback_1_m=1.5,
        side_setback_2_m=1.5,
    )
    fsi = checks(ev)["fsi"]
    assert fsi.status == "pass" and fsi.actual_value == 3.5 and fsi.required_value == 4
    assert any("Rs 5000 per m²" in n for n in fsi.notes)
    assert ev.fsi_basis == "total_floor_area"
    assert (ev.base_fsi, ev.max_fsi_permitted) == (3, 4)


def test_fsi_above_the_fee_tier_fails():
    ev = evaluate(
        panchayat_category="II",  # Category II A1: 2.5, no fee tier
        plot_area_sqm=200.0,
        built_up_area_sqm=600.0,
        total_floor_area_sqm=560.0,  # 2.8
        ground_coverage_sqm=110.0,
        building_height_m=10.0,
        number_of_floors=3,
    )
    fsi = checks(ev)["fsi"]
    assert fsi.status == "fail" and fsi.required_value == 2.5
    assert any(v.parameter.startswith("Floor Space Index") for v in ev.violations)


def test_fsi_without_total_floor_area_is_bounded_by_built_up_area():
    over = evaluate(
        panchayat_category="II",
        plot_area_sqm=200.0,
        built_up_area_sqm=560.0,  # 2.8 on built-up area; total floor area may be lower
        ground_coverage_sqm=110.0,
        building_height_m=10.0,
        number_of_floors=3,
    )
    fsi = checks(over)["fsi"]
    assert fsi.status == "needs_input"
    assert fsi.missing_facts == ["total_floor_area_sqm"]
    assert over.fsi_basis == "built_up_area"
    under = checks(evaluate(panchayat_category="II"))["fsi"]  # 0.72 on built-up area
    assert under.status == "pass"


def test_road_width_does_not_change_the_fsi_limit():
    narrow = evaluate(panchayat_category="I", road_width_m=3.0)
    wide = evaluate(panchayat_category="I", road_width_m=12.0)
    assert narrow.max_fsi_permitted == wide.max_fsi_permitted == 4


def test_it_parks_get_fsi_7_and_70_percent_coverage():
    ev = evaluate(
        jurisdiction="municipality",
        occupancy="E",
        occupancy_subtype="it_park",
        plot_area_sqm=2000.0,
        built_up_area_sqm=12000.0,
        total_floor_area_sqm=12000.0,  # FSI 6
        ground_coverage_sqm=1350.0,  # 67.5 %
        building_height_m=40.0,
        number_of_floors=10,
        front_setback_m=12.0,
        rear_setback_m=8.0,
        side_setback_1_m=8.0,
        side_setback_2_m=8.0,
        parking_slots_provided=120,
    )
    by_id = checks(ev)
    assert by_id["coverage"].status == "pass" and by_id["coverage"].required_value == 70
    assert by_id["fsi"].status == "pass" and by_id["fsi"].required_value == 7
    assert by_id["parking"].required_value == 120  # one space per 100 m²


# -- yards (Table 4, Rule 26) -------------------------------------------------------------------
def test_yards_rise_by_half_a_metre_per_three_metres_above_ten():
    resp = client.post(
        "/api/v2/rules/setbacks-lookup",
        json={
            "jurisdiction": "panchayat",
            "occupancy": "A1",
            "building_height_m": 16.0,  # 6 m above 10 m -> 2 steps -> +1.0 m
            "built_up_area_sqm": 900.0,
            "plot_area_sqm": 400.0,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["table_4_row"] == 1
    assert data["required_yards"] == {
        "front": {"minimum_m": 2.8, "average_m": 4.0},
        "rear": {"minimum_m": 2.0, "average_m": 2.5},
        "side": {"minimum_m": 2.0, "average_m": 2.0},
    }
    assert "G.O.(P) No.54/2025/LSGD" in data["citation"]


def test_height_increment_stops_when_the_minimum_reaches_16_m():
    resp = client.post(
        "/api/v2/rules/setbacks-lookup",
        json={
            "jurisdiction": "panchayat",
            "occupancy": "J",
            "building_height_m": 70.0,
            "built_up_area_sqm": 5000.0,
            "plot_area_sqm": 4000.0,
        },
    )
    front = resp.json()["required_yards"]["front"]
    assert front == {"minimum_m": 16.0, "average_m": 16.0}  # 10.5 + 5.5 (cap)


def test_lookup_without_a_matching_row_is_422():
    resp = client.post(
        "/api/v2/rules/setbacks-lookup",
        json={
            "jurisdiction": "panchayat",
            "occupancy": "G3",
            "occupancy_subtype": "livestock_birds",
            "building_height_m": 5.0,
            "built_up_area_sqm": 80.0,  # Table 4 starts above 100 m² for bird farms
            "plot_area_sqm": 1000.0,
        },
    )
    assert resp.status_code == 422
    assert "no row" in resp.json()["detail"]


def test_lookup_requires_jurisdiction_and_occupancy():
    body = {
        "building_height_m": 7.0,
        "built_up_area_sqm": 150.0,
        "plot_area_sqm": 300.0,
    }
    assert client.post("/api/v2/rules/setbacks-lookup", json=body).status_code == 422
    body["occupancy"] = "A1"
    assert client.post("/api/v2/rules/setbacks-lookup", json=body).status_code == 422


def test_front_yard_below_the_minimum_fails_with_deficit():
    ev = evaluate(front_setback_m=1.5)  # row 1 minimum 1.8 m
    front = checks(ev)["front_yard"]
    assert front.status == "fail" and front.required_value == 1.8
    (violation,) = ev.violations
    assert violation.parameter == "Front Setback"
    assert violation.deficit == 0.3 and violation.severity == "medium"


def test_average_yard_is_needed_when_only_the_minimum_is_met():
    ev = evaluate(front_setback_m=2.2)  # meets 1.8 minimum; average must be 3.0
    front = checks(ev)["front_yard"]
    assert front.status == "needs_input"
    assert front.missing_facts == ["front_setback_avg_m"]
    assert (
        checks(evaluate(front_setback_m=2.2, front_setback_avg_m=3.1))[
            "front_yard"
        ].status
        == "pass"
    )
    short = checks(evaluate(front_setback_m=2.2, front_setback_avg_m=2.6))["front_yard"]
    assert (
        short.status == "fail"
        and short.actual_value == 2.6
        and short.required_value == 3.0
    )


def test_one_side_yard_may_drop_to_half_a_metre_without_openings():
    ev = evaluate(side_setback_1_m=0.6)
    side = checks(ev)["side_yard_1"]
    assert side.status == "needs_input"
    assert side.missing_facts == ["yards_without_openings"]

    ev = evaluate(side_setback_1_m=0.6, yards_without_openings=["side_1"])
    side = checks(ev)["side_yard_1"]
    assert side.status == "pass" and side.required_value == 0.5
    assert any("26(4)" in a for a in ev.applied_concessions)

    ev = evaluate(side_setback_1_m=0.6, yards_without_openings=["side_2"])
    assert checks(ev)["side_yard_1"].status == "fail"


def test_only_one_side_yard_may_be_reduced():
    ev = evaluate(
        side_setback_1_m=0.6,
        side_setback_2_m=0.7,
        yards_without_openings=["side_1", "side_2"],
    )
    by_id = checks(ev)
    assert by_id["side_yard_1"].status == "pass"  # the narrower side is reduced
    assert by_id["side_yard_2"].status == "fail"
    assert "Only one side yard" in by_id["side_yard_2"].detail


def test_small_house_may_abut_the_boundary_with_written_consent():
    kwargs = dict(side_setback_1_m=0.0, yards_without_openings=["side_1"])
    assert checks(evaluate(**kwargs))["side_yard_1"].missing_facts == [
        "adjoining_owner_consent"
    ]
    assert (
        checks(evaluate(adjoining_owner_consent=True, **kwargs))["side_yard_1"].status
        == "pass"
    )
    assert (
        checks(evaluate(adjoining_owner_consent=False, **kwargs))["side_yard_1"].status
        == "fail"
    )
    # Over 8 m the abutting proviso does not apply.
    tall = checks(
        evaluate(building_height_m=9.0, adjoining_owner_consent=True, **kwargs)
    )
    assert tall["side_yard_1"].status == "fail"


# -- small plots (Rule 50) -------------------------------------------------------------------------
def test_small_plots_skip_coverage_fsi_and_parking_but_limit_floors_and_height():
    ev = evaluate(
        plot_area_sqm=110.0,
        built_up_area_sqm=190.0,
        ground_coverage_sqm=95.0,  # 86 %: coverage does not apply
        number_of_floors=4,
        building_height_m=11.0,
        front_setback_m=1.2,
        rear_setback_m=1.0,
        side_setback_1_m=0.6,
        side_setback_2_m=0.6,
        dwelling_units=None,
    )
    by_id = checks(ev)
    for cid in ("coverage", "fsi", "parking"):
        assert by_id[cid].status == "not_applicable", cid
    assert by_id["small_plot_floors"].status == "fail"
    assert by_id["small_plot_height"].status == "fail"
    # Table 4 row 2 (1.2 m), plus 0.5 m for the height above 10 m (Rule 26(6)).
    assert by_id["front_yard"].required_value == 1.7
    assert any("r.50" in e for e in ev.concessions_eligible)
    assert all(v.concession_applied == "Small plots (Rule 50)" for v in ev.violations)


# -- parking (Rule 29, Tables 9-10) ------------------------------------------------------------------
def test_apartment_parking_by_unit_size_plus_visitors():
    # Table 9: 0.5 + 0.5 + 1 + 1.5 = 3.5 -> 4; 15 % visitors -> +1 -> 5
    kwargs = dict(
        dwelling_units=4,
        dwelling_unit_floor_areas_sqm=[70.0, 70.0, 100.0, 200.0],
    )
    assert (
        checks(evaluate(parking_slots_provided=4, **kwargs))["parking"].status == "fail"
    )
    park = checks(evaluate(parking_slots_provided=5, **kwargs))["parking"]
    assert park.status == "pass" and park.required_value == 5


def test_apartment_parking_bounds_without_unit_areas():
    # 4 units need 2 + 1 = 3 (all small) to 8 + 2 = 10 (all large).
    assert (
        checks(evaluate(dwelling_units=4, parking_slots_provided=2))["parking"].status
        == "fail"
    )
    mid = checks(evaluate(dwelling_units=4, parking_slots_provided=5))["parking"]
    assert mid.status == "needs_input"
    assert mid.missing_facts == ["dwelling_unit_floor_areas_sqm"]
    assert (
        checks(evaluate(dwelling_units=4, parking_slots_provided=10))["parking"].status
        == "pass"
    )


def test_two_dwelling_units_are_not_an_apartment():
    park = checks(evaluate(dwelling_units=2))["parking"]
    assert park.status == "not_applicable"


SHOP = dict(
    jurisdiction="municipality",
    occupancy="F",
    plot_area_sqm=400.0,
    ground_coverage_sqm=200.0,
    building_height_m=10.0,
    number_of_floors=3,
    front_setback_m=3.5,
    rear_setback_m=1.6,
    side_setback_1_m=1.1,
    side_setback_2_m=1.1,
    dwelling_units=None,
)


@pytest.mark.parametrize(
    "tfa,required",
    [
        (90.0, 0),  # Group F up to 90 m² needs none
        (600.0, 7),  # 600 / 90 = 6.67
        (1500.0, 19),  # 1170 / 90 + 330 / 60 = 18.5
    ],
)
def test_commercial_parking_from_table_10(tfa, required):
    ev = evaluate(
        **{
            **SHOP,
            "built_up_area_sqm": tfa,
            "total_floor_area_sqm": tfa,
            "parking_slots_provided": required,
        }
    )
    park = checks(ev)["parking"]
    if required == 0:
        assert park.status == "not_applicable"
    else:
        assert park.status == "pass" and park.required_value == required
        short = evaluate(
            **{
                **SHOP,
                "built_up_area_sqm": tfa,
                "total_floor_area_sqm": tfa,
                "parking_slots_provided": required - 1,
            }
        )
        assert checks(short)["parking"].status == "fail"


def test_commercial_parking_shortfall_needs_total_floor_area():
    ev = evaluate(**{**SHOP, "built_up_area_sqm": 600.0, "parking_slots_provided": 5})
    park = checks(ev)["parking"]
    assert park.status == "needs_input" and park.missing_facts == [
        "total_floor_area_sqm"
    ]


def test_unknown_subtype_is_asked_for_only_when_it_changes_the_verdict():
    school_or_college = dict(
        occupancy="B",
        panchayat_category="I",
        plot_area_sqm=1000.0,
        built_up_area_sqm=900.0,
        total_floor_area_sqm=900.0,
        ground_coverage_sqm=300.0,  # 30 %: within both B rows
        building_height_m=10.0,
        number_of_floors=3,
        front_setback_m=6.0,
        rear_setback_m=3.0,
        side_setback_1_m=2.0,
        side_setback_2_m=2.0,
        dwelling_units=None,
    )
    ev = evaluate(parking_slots_provided=4, **school_or_college)  # school 3, college 8
    by_id = checks(ev)
    assert by_id["coverage"].status == "pass"
    assert by_id["parking"].status == "needs_input"
    assert by_id["parking"].missing_facts == ["occupancy_subtype"]
    ev = evaluate(
        parking_slots_provided=4, occupancy_subtype="school", **school_or_college
    )
    assert checks(ev)["parking"].status == "pass"


# -- low-risk and validation ---------------------------------------------------------------------
def test_low_risk_route_is_listed_for_small_houses():
    assert any("2(1)(bna)" in e for e in evaluate().concessions_eligible)
    big = evaluate(built_up_area_sqm=320.0, total_floor_area_sqm=300.0)
    assert not any("2(1)(bna)" in e for e in big.concessions_eligible)


@pytest.mark.parametrize(
    "overrides",
    [
        {"occupancy_subtype": "it_park"},  # not an A1 subtype
        {"total_floor_area_sqm": 200.0},  # above the 180 m² built-up area
        {"front_setback_avg_m": 3.0},  # below the 3.2 m narrowest distance
        {"dwelling_units": 2, "dwelling_unit_floor_areas_sqm": [80.0]},
    ],
)
def test_inconsistent_facts_are_rejected(overrides):
    with pytest.raises(ValidationError):
        evaluate(**overrides)


# -- API ------------------------------------------------------------------------------------------
def test_api_v2_evaluate_endpoint():
    payload = dict(HOUSE, front_setback_m=1.5, parking_slots_provided=1)
    resp = client.post("/api/v2/evaluate", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "fail" and data["is_compliant"] is False
    assert [v["parameter"] for v in data["violations"]] == ["Front Setback"]
    assert data["violations"][0]["deficit"] == 0.3
    assert data["coverage_percent"] == 40.0
    assert {c["id"] for c in data["checks"]} >= {
        "coverage",
        "fsi",
        "front_yard",
        "parking",
    }


def test_api_v2_rule_tables_are_the_sourced_data():
    resp = client.get("/api/v2/rules/tables")
    assert resp.status_code == 200
    tables = resp.json()
    kpbr = tables["rulebooks"]["kpbr"]
    a1 = next(r for r in kpbr["coverage_fsi"]["rows"] if r["occupancy"] == "A1")
    assert a1["coverage"] == {"I": 65, "II": 60}
    assert kpbr["coverage_fsi"]["source"]["doc"] == "kpbr_2025"


def test_api_v2_upload_size_limit_exceeded():
    from app.routes.rag_v2 import MAX_UPLOAD_SIZE

    oversized = b"%" + b"0" * (MAX_UPLOAD_SIZE + 10)
    resp = client.post(
        "/api/v2/check/pdf",
        files={"file": ("huge_blueprint.pdf", oversized, "application/pdf")},
    )
    assert resp.status_code == 413
    assert "File too large" in resp.json()["detail"]


def test_api_v2_export_report_sanitizes_filename():
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (50, 50),
        "PROPOSED RESIDENTIAL BUILDING IN KERALA PANCHAYAT\n"
        "Plot Area: 250.00 Sq.m\n"
        "Ground Floor Area: 100.00 Sq.m\n"
        "Total Built-up Area: 180.00 Sq.m\n"
        "Front Setback: 3.50 m\n",
    )
    valid_pdf_bytes = doc.tobytes()
    doc.close()

    malicious_filename = 'plan\r\nX-Injected-Header: evil\n"quote.pdf'
    resp = client.post(
        "/api/v2/check/pdf/export-report",
        files={"file": (malicious_filename, valid_pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 200
    cd = resp.headers.get("content-disposition", "")
    assert "\r" not in cd
    assert "\n" not in cd
    assert '"quote' not in cd
    assert "KBR_self_assessment_" in cd
    assert cd.endswith('.pdf"')


def test_api_v2_auth_enforced(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    resp = client.post("/api/v2/evaluate", json=HOUSE)
    assert resp.status_code == 401


def test_api_v2_evaluate_does_not_save_reports():
    """/api/v2/evaluate is the what-if path: it never adds to Reports."""
    before = client.get("/api/reports")
    assert before.status_code == 200
    assert client.post("/api/v2/evaluate", json=HOUSE).status_code == 200
    after = client.get("/api/reports")
    assert after.status_code == 200
    assert [r["report_id"] for r in after.json()] == [
        r["report_id"] for r in before.json()
    ]


def test_ksmart_export_reports_incomplete_checks():
    facts = dict(HOUSE, dwelling_units=None)
    ev = evaluate_plan_facts(PlanFacts(**facts))
    resp = client.post(
        "/api/v2/reports/ksmart",
        json={"facts": facts, "evaluation": ev.model_dump()},
    )
    assert resp.status_code == 200
    summary = resp.json()["compliance_summary"]
    assert summary["overall_status"] == "INCOMPLETE"
    assert summary["checks_needing_input"] == ["parking"]


def test_statutory_critic_passes_the_engine_findings_through():
    from app.rag.agents.statutory_critic import critique_violations

    ev = evaluate(front_setback_m=1.5)
    critic = critique_violations(ev.violations, ev.model_dump())
    assert critic["active_violations"] == ev.violations
    assert critic["exonerated_violations"] == []
    assert critic["status"] == "fail" and critic["is_compliant"] is False


# -- unstated facts are never filled in ---------------------------------------------------
MINIMAL = dict(
    jurisdiction="panchayat",
    occupancy="A1",
    plot_area_sqm=250.0,
    built_up_area_sqm=180.0,
)


def test_unstated_dimensions_are_reported_not_assumed():
    ev = evaluate_plan_facts(PlanFacts(**MINIMAL))
    by_id = checks(ev)
    assert ev.status == "incomplete" and ev.violations == []
    assert by_id["coverage"].missing_facts == ["ground_coverage_sqm"]
    for cid, fact in (
        ("front_yard", "front_setback_m"),
        ("rear_yard", "rear_setback_m"),
        ("side_yard_1", "side_setback_1_m"),
        ("side_yard_2", "side_setback_2_m"),
    ):
        assert by_id[cid].status == "needs_input" and by_id[cid].missing_facts == [fact]
    assert ev.coverage_percent is None and ev.parking_slots_provided is None


def test_jurisdiction_and_occupancy_have_no_defaults():
    for missing in ("jurisdiction", "occupancy"):
        facts = {k: v for k, v in MINIMAL.items() if k != missing}
        with pytest.raises(ValidationError):
            PlanFacts(**facts)


def test_unstated_height_fails_only_below_the_base_minimum():
    yards = dict(front_setback_m=3.2, rear_setback_m=1.6, side_setback_2_m=1.0)
    short = checks(evaluate(building_height_m=None, side_setback_1_m=0.8, **yards))
    assert short["side_yard_1"].status == "needs_input"  # a 0.5 m reduction may apply
    assert "building_height_m" in short["side_yard_1"].missing_facts
    below = checks(evaluate(building_height_m=None, front_setback_m=1.5))
    assert below["front_yard"].status == "fail"  # below 1.8 m at any height
    met = checks(evaluate(building_height_m=None))
    assert met["front_yard"].status == "needs_input"
    assert met["front_yard"].missing_facts[0] == "building_height_m"
    deep = checks(
        evaluate(building_height_m=None, rear_setback_m=16.0, rear_setback_avg_m=16.5)
    )
    assert deep["rear_yard"].status == "pass"  # meets the 16 m cap whatever the height


def test_unstated_parking_spaces_need_input_when_parking_applies():
    apartment = dict(
        dwelling_units=4, dwelling_unit_floor_areas_sqm=[70.0, 70.0, 100.0, 200.0]
    )
    park = checks(evaluate(parking_slots_provided=None, **apartment))["parking"]
    assert park.status == "needs_input"
    assert park.missing_facts == ["parking_slots_provided"]
    assert park.required_value == 5
    house = checks(evaluate(parking_slots_provided=None))["parking"]
    assert house.status == "not_applicable"


def test_small_plot_limits_need_floors_and_height():
    ev = evaluate(
        plot_area_sqm=110.0,
        built_up_area_sqm=150.0,
        ground_coverage_sqm=80.0,
        number_of_floors=None,
        building_height_m=None,
        front_setback_m=1.8,
        rear_setback_m=1.0,
        side_setback_1_m=0.6,
        side_setback_2_m=0.6,
    )
    by_id = checks(ev)
    assert by_id["small_plot_floors"].missing_facts == ["number_of_floors"]
    assert by_id["small_plot_height"].missing_facts == ["building_height_m"]
