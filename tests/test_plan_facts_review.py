"""Unstated plan facts: the 422 that names them, the reviewed-facts re-check,
the PDF built from reviewed facts, and honest report statuses. Offline."""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from app.services.database import SessionLocal
from app.services.report_model import Report, derive_status

FACTS = {
    "jurisdiction": "panchayat",
    "occupancy": "A1",
    "plot_area_sqm": 250.0,
    "built_up_area_sqm": 180.0,
    "front_setback_m": 3.2,
}


def _latest_report():
    db = SessionLocal()
    try:
        return db.query(Report).order_by(Report.report_id.desc()).first()
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _no_vision(monkeypatch):
    import app.pdf_intel.vision_extractor as ve

    monkeypatch.setattr(ve, "extract_plan_values_with_vision", lambda *a, **k: None)


def test_derive_status_keeps_engine_status_and_flags_missing_evidence():
    assert derive_status([], engine_status="incomplete") == "incomplete"
    assert derive_status([{"severity": "high"}], engine_status="fail") == "fail"
    assert derive_status([], evidence=False) == "insufficient"
    assert derive_status([{"severity": "high"}], evidence=False) == "fail"
    assert derive_status([], error="timeout", engine_status="pass") == "warning"


def test_no_retrieved_rules_is_saved_as_insufficient(app_client):
    from app.routes.rag import _persist_report

    result = {"summary": "No relevant rules", "violations": [], "retrieved_rules": []}
    _persist_report("plan", "check", result)
    assert _latest_report().status == "insufficient"


def test_pdf_without_required_facts_names_them(app_client, tmp_path: Path):
    pdf = tmp_path / "partial.pdf"
    doc = fitz.open()
    doc.new_page().insert_text(
        (50, 50), "Plot Area: 300.00 Sq.m\nFront Setback: 3.0 m\n"
    )
    doc.save(str(pdf))
    doc.close()
    with open(pdf, "rb") as f:
        resp = app_client.post(
            "/api/v2/check/pdf", files={"file": ("partial.pdf", f, "application/pdf")}
        )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["missing_facts"] == ["jurisdiction", "occupancy", "built_up_area_sqm"]
    assert detail["extracted"]["plot_area_sqm"] == 300.0
    assert detail["fact_sources"]["plot_area_sqm"] == "area statement"
    assert "Enter these facts" in detail["message"]


def test_out_of_range_values_are_treated_as_not_stated(app_client, tmp_path: Path):
    # An unfilled area-statement template: "0.00" is a misread, not a plot size.
    pdf = tmp_path / "template.pdf"
    doc = fitz.open()
    doc.new_page().insert_text(
        (50, 50),
        "Plot Area: 0.00 Sq.m\nBuilt-up Area: 180.00 Sq.m\nNo. of Floors: 0\n",
    )
    doc.save(str(pdf))
    doc.close()
    for path in ("/api/v2/check/pdf", "/api/v2/check/pdf/export-report"):
        with open(pdf, "rb") as f:
            resp = app_client.post(
                path, files={"file": ("template.pdf", f, "application/pdf")}
            )
        assert resp.status_code == 422, (path, resp.text)
        detail = resp.json()["detail"]
        assert "plot_area_sqm" in detail["missing_facts"]
        assert "plot_area_sqm" not in detail["extracted"]
        assert "number_of_floors" not in detail["extracted"]
        assert detail["extracted"]["built_up_area_sqm"] == 180.0
        assert "plot_area_sqm" not in detail["fact_sources"]


def test_reviewed_facts_are_checked_and_saved(app_client):
    resp = app_client.post(
        "/api/v2/check/facts",
        json={
            "facts": FACTS,
            "fact_sources": {
                "plot_area_sqm": "area statement",
                "occupancy": "entered",
                "front_setback_m": "made up",  # not a known source: dropped
                "rear_setback_m": "entered",  # not stated: dropped
            },
            "document_name": "house.pdf",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "incomplete" and body["is_compliant"] is False
    assert body["fact_sources"] == {
        "plot_area_sqm": "area statement",
        "occupancy": "entered",
    }
    assert body["plan_facts"]["rear_setback_m"] is None
    checks = {c["id"]: c for c in body["evaluation"]["checks"]}
    assert checks["rear_yard"]["missing_facts"] == ["rear_setback_m"]

    row = _latest_report()
    assert row.report_id == body["report_id"]
    assert row.status == "incomplete"
    assert row.source == "facts_v2"
    assert row.plan_text == "Reviewed facts: house.pdf"
    assert "occupancy: A1 (entered)" in row.extracted_facts
    assert not any(line.startswith("rear_setback_m") for line in row.extracted_facts)


def test_reviewed_facts_need_the_required_ones(app_client):
    facts = {k: v for k, v in FACTS.items() if k != "occupancy"}
    resp = app_client.post("/api/v2/check/facts", json={"facts": facts})
    assert resp.status_code == 422


def test_pdf_from_reviewed_facts_lists_sources(app_client):
    resp = app_client.post(
        "/api/v2/reports/pdf",
        json={"facts": FACTS, "fact_sources": {"front_setback_m": "entered"}},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-1.4")
    assert b"PLAN FACTS USED" in resp.content
    assert b"Front yard distance: 3.2 m \\(entered by the applicant\\)" in resp.content
    assert b"Rear yard distance: not stated" in resp.content


@pytest.mark.asyncio
async def test_graph_refuses_to_run_without_facts_or_drawing():
    from app.rag.multi_agent_graph import node_intake_and_extract

    with pytest.raises(ValueError, match="needs plan facts or a drawing"):
        await node_intake_and_extract({})
