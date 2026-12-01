"""Official KBR amendment sync: parser, fetcher, check/approve flow, API (offline)."""

from __future__ import annotations

import fitz  # PyMuPDF
import httpx
import pytest
import respx

from app.amendments import service
from app.amendments.fetcher import FetchError, fetch_pdf
from app.amendments.parser import parse_notification_text
from app.amendments.sources import RULES_BASE, candidate_urls, is_allowed_url
from app.services.amendment_model import (
    STATUS_APPROVED,
    STATUS_PENDING,
    STATUS_PRESENT,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    AmendmentDocument,
)

KMBR_2025 = RULES_BASE + "KBR2025.pdf"

NOTIFICATION = (
    "GOVERNMENT OF KERALA NOTIFICATION\n"
    "G.O. (P) No. 53/2025/LSGD.   Dated, Thiruvananthapuram, 29th October, 2025\n"
    "In exercise of the powers conferred under section 381 of the Kerala Municipality "
    "Act, 1994 and in supersession of the Kerala Municipality Building (Amendment) "
    "Rules, 2025 issued under G.O.(P) No.16/2025/LSGD dated 19th March, 2025 and "
    "published as S.R.O. No.297/2025, the Government hereby makes the Kerala "
    "Municipality Building (Amendment) Rules, 2025."
)


def make_pdf(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_textbox(fitz.Rect(40, 40, 560, 800), text, fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated KBR dir + clean amendment table."""
    from app.config import get_settings
    from app.services.database import Base, SessionLocal, engine

    kbr = tmp_path / "kbr"
    kbr.mkdir()
    monkeypatch.setenv("KBR_DATA_DIR", str(kbr))
    get_settings.cache_clear()
    Base.metadata.create_all(bind=engine, tables=[AmendmentDocument.__table__])
    db = SessionLocal()
    db.query(AmendmentDocument).delete()
    db.commit()
    yield db, kbr
    db.query(AmendmentDocument).delete()
    db.commit()
    db.close()
    get_settings.cache_clear()


def _mock_sources(router, pdf: bytes | None, url: str = KMBR_2025):
    # respx uses the first matching route, so register the specific one first.
    router.routes.clear()
    if pdf is not None:
        router.get(url).mock(
            return_value=httpx.Response(
                200,
                content=pdf,
                headers={"etag": '"v1"', "content-type": "application/pdf"},
            )
        )
    router.get(url__regex=r".*").mock(return_value=httpx.Response(404))


# -- parser -------------------------------------------------------------------
def test_parser_reads_go_date_title_and_supersession():
    meta = parse_notification_text(NOTIFICATION)
    assert meta.go_number == "53/2025/LSGD"
    assert meta.notification_date == "29th October, 2025"
    assert meta.rulebook == "kmbr"
    assert "Municipality Building" in meta.title
    assert "16/2025/LSGD" in meta.supersedes
    assert "S.R.O. 297/2025" in meta.supersedes
    assert "53/2025/LSGD" not in meta.supersedes


def test_parser_panchayat_and_empty():
    assert (
        parse_notification_text(
            "Kerala Panchayat Building (Amendment) Rules, 2023"
        ).rulebook
        == "kpbr"
    )
    assert parse_notification_text("").go_number is None


# -- sources / fetcher --------------------------------------------------------
def test_allowlist():
    assert is_allowed_url(RULES_BASE + "x.pdf")
    assert not is_allowed_url("http://buildingpermit.lsgkerala.gov.in/x.pdf")
    assert not is_allowed_url("https://teamleaseregtech.com/x.pdf")
    assert not is_allowed_url("https://evil.example/https://lsgkerala.gov.in/x.pdf")


def test_candidates_include_year_probes(env):
    urls = [c.url for c in candidate_urls()]
    assert RULES_BASE + "2019_kpbr.pdf" in urls
    assert any(u.endswith("KBR2025.pdf") for u in urls)
    probes = [c for c in candidate_urls() if not c.required]
    assert probes and all(c.url.startswith(RULES_BASE + "KBR") for c in probes)


@respx.mock
def test_fetch_rejects_non_pdf_and_foreign_host():
    respx.get(KMBR_2025).mock(return_value=httpx.Response(200, content=b"<html>"))
    with pytest.raises(FetchError, match="Not a PDF"):
        fetch_pdf(KMBR_2025)
    with pytest.raises(FetchError, match="allowlist"):
        fetch_pdf("https://example.com/a.pdf")


@respx.mock
def test_fetch_refuses_redirect_off_allowlist_and_handles_404():
    respx.get(KMBR_2025).mock(
        return_value=httpx.Response(
            302, headers={"location": "https://evil.example/a.pdf"}
        )
    )
    with pytest.raises(FetchError, match="Redirect"):
        fetch_pdf(KMBR_2025)
    respx.get(KMBR_2025).mock(return_value=httpx.Response(404))
    assert fetch_pdf(KMBR_2025) is None


# -- check flow ---------------------------------------------------------------
def test_check_stages_new_document_once(env):
    db, kbr = env
    pdf = make_pdf(NOTIFICATION)
    with respx.mock(assert_all_called=False) as router:
        _mock_sources(router, pdf)
        first = service.check_for_updates(db)
        second = service.check_for_updates(db)
    assert [n["filename"] for n in first["new"]] == ["KBR2025.pdf"]
    assert second["new"] == []
    doc = db.query(AmendmentDocument).one()
    assert doc.status == STATUS_PENDING
    assert doc.go_number == "53/2025/LSGD"
    assert doc.supersedes
    assert (kbr / service.STAGING_DIRNAME / f"{doc.sha256}.pdf").is_file()
    # nothing reaches the indexed corpus before approval
    assert not (kbr / "KBR2025.pdf").exists()


def test_check_new_version_at_same_url_is_a_second_row(env):
    db, _ = env
    with respx.mock(assert_all_called=False) as router:
        _mock_sources(router, make_pdf(NOTIFICATION))
        service.check_for_updates(db)
        _mock_sources(router, make_pdf(NOTIFICATION + " revised"))
        out = service.check_for_updates(db)
    assert len(out["new"]) == 1
    assert db.query(AmendmentDocument).count() == 2


def test_check_marks_byte_identical_corpus_file_as_present(env):
    db, kbr = env
    pdf = make_pdf(NOTIFICATION)
    (kbr / "already-here.pdf").write_bytes(pdf)
    with respx.mock(assert_all_called=False) as router:
        _mock_sources(router, pdf)
        out = service.check_for_updates(db)
    assert out["new"] == []
    assert db.query(AmendmentDocument).one().status == STATUS_PRESENT


def test_check_survives_a_failing_source(env):
    db, _ = env
    with respx.mock(assert_all_called=False) as router:
        router.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        out = service.check_for_updates(db)
    assert out["errors"] and out["new"] == []


# -- approve / reject ---------------------------------------------------------
def _stage(db, text=NOTIFICATION):
    with respx.mock(assert_all_called=False) as router:
        _mock_sources(router, make_pdf(text))
        service.check_for_updates(db)
    return db.query(AmendmentDocument).order_by(AmendmentDocument.id.desc()).first()


def test_approve_copies_into_corpus_and_ingests_incrementally(env):
    db, kbr = env
    doc = _stage(db)
    calls = []
    out = service.approve(db, doc.id, "u1", ingest=calls.append)
    assert out.status == STATUS_APPROVED and out.reviewed_by == "u1"
    assert (kbr / "KBR2025.pdf").is_file()
    assert calls == [False]
    assert not (kbr / service.STAGING_DIRNAME / f"{doc.sha256}.pdf").exists()


def test_approve_superseding_document_retires_old_and_rebuilds(env):
    db, kbr = env
    old = AmendmentDocument(
        url=RULES_BASE + "march.pdf",
        sha256="a" * 64,
        filename="march.pdf",
        go_number="16/2025/LSGD",
        status=STATUS_APPROVED,
    )
    db.add(old)
    db.commit()
    (kbr / "march.pdf").write_bytes(b"%PDF-old")
    doc = _stage(db)
    calls = []
    service.approve(db, doc.id, None, ingest=calls.append)
    db.refresh(old)
    assert old.status == STATUS_SUPERSEDED
    assert not (kbr / "march.pdf").exists()
    assert calls == [True]


def test_approve_ingest_failure_leaves_corpus_unchanged(env):
    db, kbr = env
    doc = _stage(db)

    def boom(rebuild):
        raise RuntimeError("embeddings down")

    with pytest.raises(RuntimeError):
        service.approve(db, doc.id, None, ingest=boom)
    assert not (kbr / "KBR2025.pdf").exists()
    db.refresh(doc)
    assert doc.status == STATUS_PENDING


def test_reject_and_state_guards(env):
    db, kbr = env
    doc = _stage(db)
    service.reject(db, doc.id, "u1", "not needed")
    assert doc.status == STATUS_REJECTED
    assert not (kbr / service.STAGING_DIRNAME / f"{doc.sha256}.pdf").exists()
    with pytest.raises(service.AmendmentError) as e:
        service.approve(db, doc.id, None, ingest=lambda r: None)
    assert e.value.status_code == 409
    with pytest.raises(service.AmendmentError) as e:
        service.reject(db, 9999, None)
    assert e.value.status_code == 404


def test_approve_missing_staged_file_is_410(env):
    db, kbr = env
    doc = _stage(db)
    (kbr / service.STAGING_DIRNAME / f"{doc.sha256}.pdf").unlink()
    with pytest.raises(service.AmendmentError) as e:
        service.approve(db, doc.id, None, ingest=lambda r: None)
    assert e.value.status_code == 410


# -- HTTP API -----------------------------------------------------------------
def test_api_check_list_approve_reject(app_client, env):
    db, kbr = env
    with respx.mock(assert_all_called=False) as router:
        # let the TestClient itself through; only official hosts are mocked
        router.route(host="testserver").pass_through()
        _mock_sources(router, make_pdf(NOTIFICATION))
        resp = app_client.post("/api/amendments/check")
    assert resp.status_code == 200 and len(resp.json()["new"]) == 1

    listing = app_client.get("/api/amendments").json()
    assert listing[0]["status"] == STATUS_PENDING
    assert app_client.get("/api/amendments/status").json()["last_check"]["ok"] is True

    doc_id = listing[0]["id"]
    ok = app_client.post(f"/api/amendments/{doc_id}/approve")
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == STATUS_APPROVED
    assert (kbr / "KBR2025.pdf").is_file()
    assert app_client.post(f"/api/amendments/{doc_id}/reject").status_code == 409
    assert app_client.post("/api/amendments/99999/approve").status_code == 404
