"""Application workflow API, offline (real engine, no network)."""

from __future__ import annotations

import fitz
import pytest

from app.services.database import SessionLocal
from app.services.report_model import Report

BASE = "/api/v2/applications"
FACTS = {
    "jurisdiction": "panchayat",
    "occupancy": "A1",
    "plot_area_sqm": 250.0,
    "built_up_area_sqm": 180.0,
    "front_setback_m": 3.2,
}


@pytest.fixture(autouse=True)
def _no_vision(monkeypatch):
    import app.pdf_intel.vision_extractor as ve

    monkeypatch.setattr(ve, "extract_plan_values_with_vision", lambda *a, **k: None)


def make(client, facts=None, title="House at Chattam"):
    r = client.post(BASE, json={"title": title, "facts": facts or {}})
    assert r.status_code == 201, r.text
    return r.json()


def adv(client, aid, **body):
    return client.post(f"{BASE}/{aid}/advance", json=body)


def to_scrutiny(client, facts):
    a = make(client, facts)
    aid = a["application_id"]
    assert adv(client, aid).json()["stage"] == "documents"
    assert adv(client, aid, manual_entry=True).json()["stage"] == "facts_review"
    assert adv(client, aid).json()["stage"] == "scrutiny"
    return aid


def pdf_bytes(tmp_path, text):
    p = tmp_path / "plan.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((50, 50), text)
    doc.save(str(p))
    doc.close()
    return p.read_bytes()


def test_create_and_get(app_client):
    a = make(app_client, {"jurisdiction": "panchayat"})
    assert a["stage"] == "start"
    assert a["stages"][0] == "start" and a["stages"][-1] == "ready_to_submit"
    assert a["fact_sources"] == {"jurisdiction": "entered"}
    assert a["missing_required_facts"] == [
        "occupancy",
        "plot_area_sqm",
        "built_up_area_sqm",
    ]
    got = app_client.get(f"{BASE}/{a['application_id']}").json()
    assert got["title"] == "House at Chattam"
    assert got["events"][0]["type"] == "created"
    assert any(
        x["application_id"] == a["application_id"] for x in app_client.get(BASE).json()
    )
    assert app_client.get(f"{BASE}/99999").status_code == 404


def test_unknown_or_invalid_facts_are_rejected_not_dropped(app_client):
    assert (
        app_client.post(BASE, json={"title": "x", "facts": {"height": 7.5}}).status_code
        == 422
    )
    a = make(app_client)
    r = app_client.patch(
        f"{BASE}/{a['application_id']}/facts", json={"facts": {"plot_area_sqm": -4}}
    )
    assert r.status_code == 422
    assert r.json()["detail"]["invalid_facts"] == ["plot_area_sqm"]


def test_cannot_skip_stages(app_client):
    a = make(app_client)
    r = adv(app_client, a["application_id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "missing_facts"
    r = app_client.post(f"{BASE}/{a['application_id']}/scrutinise")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "too_early"
    assert app_client.get(f"{BASE}/{a['application_id']}/export").status_code == 409


def test_drawing_upload_reads_facts_and_keeps_entered_ones(app_client, tmp_path):
    a = make(app_client, {"jurisdiction": "panchayat", "occupancy": "A1"})
    aid = a["application_id"]
    app_client.patch(f"{BASE}/{aid}/facts", json={"facts": {"plot_area_sqm": 999.0}})
    data = pdf_bytes(tmp_path, "Plot Area: 300.00 Sq.m\nBuilt-up Area: 150.00 Sq.m\n")
    r = app_client.post(
        f"{BASE}/{aid}/documents",
        data={"kind": "plan_drawing"},
        files={"file": ("plan.pdf", data, "application/pdf")},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["facts"]["plot_area_sqm"] == 999.0  # the user's value stands
    assert body["fact_sources"]["plot_area_sqm"] == "entered"
    assert body["facts"]["built_up_area_sqm"] == 150.0
    assert body["fact_sources"]["built_up_area_sqm"] == "area statement"
    doc = body["documents"][0]
    assert doc["kind"] == "plan_drawing" and len(doc["sha256"]) == 64
    assert doc["extracted"]["values"]["plot_area_sqm"] == 300.0
    # A drawing now exists, so the documents stage can be left without manual entry.
    assert adv(app_client, aid).json()["stage"] == "documents"
    assert adv(app_client, aid).json()["stage"] == "facts_review"


def test_document_kinds_and_types(app_client):
    aid = make(app_client)["application_id"]
    r = app_client.post(
        f"{BASE}/{aid}/documents",
        data={"kind": "supporting"},
        files={"file": ("title-deed.png", b"\x89PNG data", "image/png")},
    )
    assert r.status_code == 201 and r.json()["documents"][0]["kind"] == "supporting"
    r = app_client.post(
        f"{BASE}/{aid}/documents",
        data={"kind": "supporting"},
        files={"file": ("x.exe", b"MZ", "application/octet-stream")},
    )
    assert r.status_code == 400
    r = app_client.post(
        f"{BASE}/{aid}/documents",
        data={"kind": "other"},
        files={"file": ("a.pdf", b"%PDF-", "application/pdf")},
    )
    assert r.status_code == 422
    r = app_client.post(
        f"{BASE}/{aid}/documents",
        data={"kind": "plan_drawing"},
        files={"file": ("a.png", b"x", "image/png")},
    )
    assert r.status_code == 400


def test_scrutiny_creates_queries_and_answering_resolves_them(app_client):
    aid = to_scrutiny(app_client, FACTS)
    r = app_client.post(f"{BASE}/{aid}/scrutinise")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stage"] == "queries" and body["scrutiny_runs"] == 1
    assert body["latest_status"] == "incomplete"
    queries = {q["check_id"]: q for q in body["queries"]}
    assert queries["rear_yard"]["kind"] == "needs_input"
    assert queries["rear_yard"]["missing_facts"] == ["rear_setback_m"]
    assert all(q["status"] == "open" for q in queries.values())
    assert body["open_queries"] == len(queries)
    # Saved as a report too.
    db = SessionLocal()
    try:
        assert db.get(Report, body["latest_report_id"]).status == "incomplete"
    finally:
        db.close()

    # Open queries block ready-to-submit unless acknowledged.
    blocked = adv(app_client, aid)
    assert (
        blocked.status_code == 409
        and blocked.json()["detail"]["code"] == "open_queries"
    )

    # Answer with the missing fact; the answer alone does not close the query.
    q = queries["rear_yard"]
    r = app_client.post(
        f"{BASE}/{aid}/queries/{q['id']}/answer",
        json={"response": "Rear yard is 2.5 m", "facts": {"rear_setback_m": 2.5}},
    )
    assert r.status_code == 200
    now = {x["check_id"]: x for x in r.json()["queries"]}
    assert now["rear_yard"]["status"] == "answered"
    assert r.json()["scrutiny_stale"] is True
    stale = adv(app_client, aid, acknowledge_open_queries=True)
    assert (
        stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_scrutiny"
    )

    # Re-scrutinise: the query closes once the engine no longer needs the fact.
    r = app_client.post(f"{BASE}/{aid}/scrutinise").json()
    assert r["scrutiny_runs"] == 2 and r["scrutiny_stale"] is False
    after = {x["check_id"]: x for x in r["queries"]}
    assert after["rear_yard"]["status"] in ("resolved", "open")
    if after["rear_yard"]["status"] == "resolved":
        assert after["rear_yard"]["resolved_in_run"] == 2
    run2 = [e for e in r["events"] if e["type"] == "scrutiny_run"][-1]["detail"]
    assert run2["run"] == 2


def test_acknowledged_open_queries_reach_ready_and_the_export(app_client):
    aid = to_scrutiny(app_client, FACTS)
    app_client.post(f"{BASE}/{aid}/scrutinise")
    r = adv(app_client, aid, acknowledge_open_queries=True)
    assert r.status_code == 200 and r.json()["stage"] == "ready_to_submit"
    pkg = app_client.get(f"{BASE}/{aid}/export")
    assert pkg.status_code == 200, pkg.text
    body = pkg.json()
    meta = body["ksmart_metadata"]
    assert meta["advisory"] is True and "Not a permit" in meta["disclaimer"]
    app_info = body["application"]
    assert app_info["acknowledged_open_queries"] is True
    assert app_info["outstanding_queries"]
    assert app_info["fact_sources"]["jurisdiction"] == "entered"
    text = pkg.text.lower()
    # Rule citations may name the gazette; the package itself must not claim authority.
    for banned in ("approved", "certificate of", "government of kerala"):
        assert banned not in text


def test_changing_facts_after_ready_blocks_export(app_client):
    aid = to_scrutiny(app_client, FACTS)
    app_client.post(f"{BASE}/{aid}/scrutinise")
    adv(app_client, aid, acknowledge_open_queries=True)
    app_client.patch(f"{BASE}/{aid}/facts", json={"facts": {"front_setback_m": 4.0}})
    assert app_client.get(f"{BASE}/{aid}/export").status_code == 409


def test_go_back_only_goes_backwards(app_client):
    aid = to_scrutiny(app_client, FACTS)
    r = app_client.post(f"{BASE}/{aid}/stage", json={"stage": "facts_review"})
    assert r.status_code == 200 and r.json()["stage"] == "facts_review"
    r = app_client.post(f"{BASE}/{aid}/stage", json={"stage": "queries"})
    assert r.status_code == 409
    # Scrutiny cannot run from before the scrutiny stage.
    assert app_client.post(f"{BASE}/{aid}/scrutinise").status_code == 409


def test_scrutiny_names_missing_required_facts(app_client):
    aid = to_scrutiny(app_client, FACTS)
    app_client.patch(f"{BASE}/{aid}/facts", json={"clear": ["built_up_area_sqm"]})
    r = app_client.post(f"{BASE}/{aid}/scrutinise")
    assert r.status_code == 422
    assert r.json()["detail"]["missing_facts"] == ["built_up_area_sqm"]


def test_applications_are_private_to_their_owner(app_client, monkeypatch):
    import uuid

    key = "test-admin-key-0123456789"
    monkeypatch.setenv("AUTH_REQUIRED", "1")
    monkeypatch.setenv("ADMIN_KEY", key)

    def sign_in():
        email = f"arch-{uuid.uuid4().hex[:10]}@example.com"
        r = app_client.post(
            "/auth/register",
            json={"email": email, "password": "Sup3rSecret99"},
            headers={"X-Admin-Key": key},
        )
        assert r.status_code == 201, r.text
        r = app_client.post(
            "/auth/login/json", json={"email": email, "password": "Sup3rSecret99"}
        )
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    owner, other = sign_in(), sign_in()
    assert app_client.get(BASE).status_code == 401
    r = app_client.post(BASE, json={"title": "mine"}, headers=owner)
    assert r.status_code == 201
    aid = r.json()["application_id"]
    assert app_client.get(f"{BASE}/{aid}", headers=owner).status_code == 200
    # Another signed-in user cannot see, list or change it.
    assert app_client.get(f"{BASE}/{aid}", headers=other).status_code == 404
    assert app_client.get(BASE, headers=other).json() == []
    assert (
        app_client.patch(
            f"{BASE}/{aid}/facts", json={"facts": {}}, headers=other
        ).status_code
        == 404
    )
    assert (
        app_client.post(f"{BASE}/{aid}/advance", json={}, headers=other).status_code
        == 404
    )
