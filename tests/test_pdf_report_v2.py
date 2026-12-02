"""Unit tests for the advisory self-assessment PDF (V2) and the JSON export."""

from pathlib import Path
import fitz  # PyMuPDF
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.rules.evaluator import evaluate_plan_facts
from app.rules.models import (
    Jurisdiction,
    OccupancyGroup,
    PlanFacts,
)
from app.services.pdf_report_v2 import generate_compliance_pdf_report_v2

client = TestClient(app)


@pytest.fixture
def test_plan_facts() -> PlanFacts:
    return PlanFacts(
        jurisdiction=Jurisdiction.PANCHAYAT,
        occupancy=OccupancyGroup.A1_RESIDENTIAL,
        plot_area_sqm=250.0,
        ground_coverage_sqm=100.0,
        built_up_area_sqm=180.0,
        building_height_m=8.0,
        number_of_floors=2,
        road_width_m=4.5,
        front_setback_m=3.5,
        rear_setback_m=2.0,
        side_setback_1_m=1.5,
        side_setback_2_m=1.2,
        parking_slots_provided=1,
        dwelling_units=1,
    )


def test_generate_compliance_pdf_report_bytes(test_plan_facts: PlanFacts):
    """Verify that PDFReportCanvas produces valid, readable PDF bytes."""
    evaluation = evaluate_plan_facts(test_plan_facts)
    pdf_bytes = generate_compliance_pdf_report_v2(
        facts=test_plan_facts,
        evaluation=evaluation,
        remediations=[],
        document_title="Sample Villa Permit Plan",
    )
    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_bytes

    # Assert that PyMuPDF can parse and open the generated PDF
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    assert len(doc) >= 1
    text = doc[0].get_text("text")
    assert "SELF-ASSESSMENT (ADVISORY)" in text
    assert "Not a permit, approval or certificate" in text
    assert "NO ISSUES FOUND" in text
    assert "KPBR 2019 as amended to 2025-10-29" in text
    assert "G.O.(P) No.54/2025/LSGD" in text
    # It must never pass itself off as a government document or approval.
    for banned in (
        "GOVERNMENT OF KERALA",
        "LOCAL SELF GOVERNMENT DEPARTMENT",
        "CERTIFICATE (",
        "LSGD Verification Officer",
        "Assistant Engineer",
        "permit issuance",
        "COMPLIANT",
    ):
        assert banned not in text, banned
    doc.close()


def test_pdf_report_with_violations():
    """Verify PDF report generation when violations and remediations are present."""
    bad_facts = PlanFacts(
        jurisdiction=Jurisdiction.MUNICIPALITY,
        occupancy=OccupancyGroup.A1_RESIDENTIAL,
        plot_area_sqm=200.0,
        ground_coverage_sqm=160.0,  # 80% coverage -> above the 65% limit
        built_up_area_sqm=220.0,
        building_height_m=8.0,
        number_of_floors=2,
        road_width_m=4.0,
        front_setback_m=1.5,  # below the 1.8 m minimum (Table 4 row 1)
        rear_setback_m=1.8,
        side_setback_1_m=1.4,
        side_setback_2_m=1.1,
        parking_slots_provided=1,
    )
    evaluation = evaluate_plan_facts(bad_facts)
    assert evaluation.is_compliant is False

    remediations = [
        {
            "parameter": "Front Setback",
            "deficit_summary": "Short by 0.3 m",
            "action": "Move the front wall back by 0.3 m so the yard meets Table 4 (Rule 26).",
        }
    ]

    pdf_bytes = generate_compliance_pdf_report_v2(
        facts=bad_facts,
        evaluation=evaluation,
        remediations=remediations,
        document_title="Non-Compliant Plan",
    )
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    text = doc[0].get_text("text")
    assert "2 ISSUES FOUND" in text
    assert "ISSUE" in text and "COMPLIANT" not in text
    assert "SUGGESTED CHANGES" in text
    assert "KMBR 2019 as amended to 2025-10-29" in text
    doc.close()


def test_pdf_report_lists_missing_information(test_plan_facts: PlanFacts):
    facts = test_plan_facts.model_copy(update={"dwelling_units": None})
    evaluation = evaluate_plan_facts(facts)
    assert evaluation.status == "incomplete"
    pdf_bytes = generate_compliance_pdf_report_v2(facts=facts, evaluation=evaluation)
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    text = "".join(page.get_text("text") for page in doc)
    assert "INCOMPLETE - 1 CHECK NEEDS MORE INFORMATION" in text
    assert "NEEDS INPUT" in text
    assert "number of dwelling units" in text
    assert "?" not in text.replace("(?", "")  # symbols are spelt out, not dropped
    doc.close()


def test_api_check_pdf_and_export_report_endpoint(tmp_path: Path):
    """Test POST /api/v2/check/pdf/export-report endpoint returns PDF stream."""
    pdf_path = tmp_path / "plan_to_export.pdf"
    doc = fitz.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text(
        (50, 50),
        "PROPOSED RESIDENTIAL BUILDING IN KERALA PANCHAYAT\n"
        "Plot Area: 260.00 Sq.m\n"
        "Ground Floor Area: 100.00 Sq.m\n"
        "Total Built-up Area: 180.00 Sq.m\n"
        "Building Height: 7.50 m\n"
        "No. of Floors: 2\n"
        "Road Width: 4.00 m\n"
        "Front Setback: 3.50 m\n"
        "Rear Setback: 2.00 m\n"
        "Side Setback 1: 1.50 m\n"
        "Side Setback 2: 1.20 m\n"
        "Car Parking: 1\n",
        fontsize=11,
    )
    doc.save(str(pdf_path))
    doc.close()

    with open(pdf_path, "rb") as f:
        resp = client.post(
            "/api/v2/check/pdf/export-report",
            files={"file": ("plan_to_export.pdf", f, "application/pdf")},
        )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"%PDF-1.4")


def test_api_ksmart_export_endpoint(test_plan_facts: PlanFacts):
    """Test POST /api/v2/reports/ksmart endpoint produces standard schema."""
    evaluation = evaluate_plan_facts(test_plan_facts)
    payload = {
        "facts": test_plan_facts.model_dump(),
        "evaluation": evaluation.model_dump(),
        "remediations": [],
    }
    resp = client.post("/api/v2/reports/ksmart", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ksmart_metadata"]["statutory_rules"] == "KPBR_2019"
    assert data["ksmart_metadata"]["jurisdiction_type"] == "PANCHAYAT"
    assert data["compliance_summary"]["overall_status"] == "NO_ISSUES_FOUND"
    assert data["ksmart_metadata"]["advisory"] is True
    assert "Not a permit" in data["ksmart_metadata"]["disclaimer"]
    assert "violations_ledger" in data
    assert "statutory_concessions" in data
