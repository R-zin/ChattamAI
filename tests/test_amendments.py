"""Official KBR amendment sync: parser, fetcher, check/approve flow, API (offline)."""

from __future__ import annotations

import json
from pathlib import Path

import fitz  # PyMuPDF
import httpx
import pytest
import respx

from app.amendments import service
from app.amendments.fetcher import FetchError, fetch_json, fetch_pdf
from app.amendments.parser import parse_notification_text
from app.amendments.sources import (
    KNOWN_RULE_URLS,
    LSGD_GAZETTE_BASE,
    LSGD_GAZETTE_FEED,
    RULES_BASE,
    candidate_urls,
    is_allowed_url,
    parse_gazette_feed,
)
from app.services.amendment_model import (
    STATUS_APPROVED,
    STATUS_COVERED,
    STATUS_PENDING,
    STATUS_PRESENT,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    AmendmentDocument,
)

KMBR_2025 = RULES_BASE + "KBR2025.pdf"
LSGD_KMBR_2025 = LSGD_GAZETTE_BASE + "gz20251029_39867.pdf"
LSGD_KPBR_2025 = LSGD_GAZETTE_BASE + "gz20251029_39868.pdf"
GAZETTE = json.loads(
    (Path(__file__).parent / "fixtures" / "gazette_preambles.json").read_text()
)

NOTIFICATION = (
    "GOVERNMENT OF KERALA NOTIFICATION\n"
    "G.O. (P) No. 53/2025/LSGD.   Dated, Thiruvananthapuram, 29th October, 2025\n"
    "In exercise of the powers conferred under section 381 of the Kerala Municipality "
    "Act, 1994 and in supersession of the Kerala Municipality Building (Amendment) "
    "Rules, 2025 issued under G.O.(P) No.16/2025/LSGD dated 19th March, 2025 and "
    "published as S.R.O. No.297/2025, the Government hereby makes the Kerala "
    "Municipality Building (Amendment) Rules, 2025."
)


# The Panchayat notification published alongside NOTIFICATION (2025 layout).
KPBR_54 = (
    "GOVERNMENT OF KERALA NOTIFICATION\n"
    "G.O. (P) No. 54/2025/LSGD.   Dated, Thiruvananthapuram, 29th October, 2025\n"
    "In exercise of the powers conferred by section 235A of the Kerala Panchayat Raj "
    "Act, 1994 and in supersession of the Kerala Panchayat Building (Amendment) "
    "Rules, 2025 issued under G.O. (P) No.15/2025/LSGD dated 19th March, 2025, the "
    "Government of Kerala hereby make the following rules, namely:- "
    "1. These Rules may be called the Kerala Panchayat Building (Amendment) Rules, 2025."
)
# The March 2025 Panchayat notification that KPBR_54 supersedes.
KPBR_15 = (
    "GOVERNMENT OF KERALA NOTIFICATION\n"
    "G.O. (P) No. 15/2025/LSGD.   Dated, Thiruvananthapuram, 19th March, 2025\n"
    "In exercise of the powers conferred by section 235A of the Kerala Panchayat Raj "
    "Act, 1994, the Government of Kerala hereby make the following rules, namely:- "
    "1. These Rules may be called the Kerala Panchayat Building (Amendment) Rules, 2025."
)


def make_pdf(*pages: str) -> bytes:
    """A PDF with one page per text (one notification per page)."""
    doc = fitz.open()
    for text in pages:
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


def _serve(router, docs: dict, feed=None):
    """Serve ``{url: pdf}`` and the LSGD feed (``feed`` posts, default none);
    everything else is a 404."""
    # respx uses the first matching route, so register the specific ones first.
    router.routes.clear()
    router.get(LSGD_GAZETTE_FEED).mock(
        return_value=httpx.Response(200, json=feed if feed is not None else [])
    )
    for url, pdf in docs.items():
        router.get(url).mock(
            return_value=httpx.Response(
                200,
                content=pdf,
                headers={"etag": '"v1"', "content-type": "application/pdf"},
            )
        )
    router.get(url__regex=r".*").mock(return_value=httpx.Response(404))


def _mock_sources(router, pdf: bytes | None, url: str = KMBR_2025):
    _serve(router, {url: pdf} if pdf is not None else {})


def _feed_post(url: str, title: str, date: str = "2026-08-02T00:00:00") -> dict:
    return {
        "id": 1,
        "date": date,
        "title": {"rendered": title},
        "content": {"rendered": f"<p>{title}</p>"},
        "acf": {"short_title": "Vol XV", "upload_pdf": url},
    }


def _by_url(db, url: str) -> AmendmentDocument:
    return db.query(AmendmentDocument).filter(AmendmentDocument.url == url).one()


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


def test_parser_kpbr_2019_rules_own_go_not_the_superseded_one():
    meta = parse_notification_text(GAZETTE["kpbr_2019"]["text"])
    (note,) = meta.notifications
    assert note.go_number == "78/2019/LSGD"
    assert note.notification_date == "2nd November, 2019"
    assert note.sro_number == "S.R.O. 829/2019"
    assert note.title == "Kerala Panchayat Building Rules, 2019"
    assert note.rulebook == "kpbr"
    assert note.supersedes == ["41/2011/LSGD", "S.R.O. 127/2011"]


def test_parser_amendment_ignores_the_referenced_base_rules():
    # The preamble cites "issued under notification G.O.(P) No.78/2019 dated 2nd
    # November, 2019" before the notification's own G.O. and date.
    meta = parse_notification_text(GAZETTE["kpbr_amendment_2020"]["text"])
    assert meta.go_number == "56/2020/LSGD"
    assert meta.notification_date == "24th September, 2020"
    assert meta.title == "Kerala Panchayat Building (Amendment) Rules, 2020"
    assert meta.supersedes == []


def test_parser_normalises_split_ordinal_dates():
    meta = parse_notification_text(GAZETTE["kpbr_amendment_2023"]["text"])
    assert meta.go_number == "10/2023/LSGD"
    assert meta.notification_date == "17th January, 2023"
    assert meta.notifications[0].sro_number == "S.R.O. 101/2023"


def test_parser_splits_a_bundle_into_its_notifications():
    meta = parse_notification_text(GAZETTE["kbr_2025_bundle"]["text"])
    kmbr, kpbr = meta.notifications
    assert (kmbr.rulebook, kmbr.go_number) == ("kmbr", "53/2025/LSGD")
    assert kmbr.supersedes == ["16/2025/LSGD", "S.R.O. 297/2025"]
    assert (kpbr.rulebook, kpbr.go_number) == ("kpbr", "54/2025/LSGD")
    # S.R.O. 298/2025 is printed after a gazette masthead that interrupts the
    # clause; the masthead's own S.R.O. 1241/2025 must not be read as superseded.
    assert kpbr.supersedes == ["15/2025/LSGD", "S.R.O. 298/2025"]
    assert kpbr.sro_number == "S.R.O. 1241/2025"
    assert meta.rulebook == "kmbr,kpbr"
    assert meta.go_number == "53/2025/LSGD, 54/2025/LSGD"
    assert meta.go_numbers == ["53/2025/LSGD", "54/2025/LSGD"]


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


def test_known_sources_cover_every_in_force_amendment():
    # KPBR 2019 and its 2020, 2021 (self-certification), 2023 and 2025
    # amendments; KMBR 2019 and its 2023 and 2025 amendments.
    assert RULES_BASE + "2023SCP.pdf" in KNOWN_RULE_URLS
    for name in (
        "gz20191108_24872.pdf",
        "gz20201001_27700.pdf",
        "gz20230119_33861.pdf",
        "gz20251029_39868.pdf",
        "gz20191108_24873.pdf",
        "gz20230119_33860.pdf",
        "gz20251029_39867.pdf",
    ):
        assert LSGD_GAZETTE_BASE + name in KNOWN_RULE_URLS
    assert all(is_allowed_url(u) for u in KNOWN_RULE_URLS)


def test_candidates_check_single_notifications_before_bundles(env):
    new = LSGD_GAZETTE_BASE + "gz20260802_1.pdf"
    urls = [c.url for c in candidate_urls(discovered=[new])]
    first_bundle = urls.index(RULES_BASE + "2019_kpbr.pdf")
    assert first_bundle == min(
        urls.index(RULES_BASE + n)
        for n in ("2019_kpbr.pdf", "2019_kmbr.pdf", "KBR2025.pdf")
    )
    assert urls.index(LSGD_KPBR_2025) < first_bundle
    assert urls.index(new) < first_bundle
    # a single notification hosted on Sanketham is not treated as a bundle
    assert urls.index(RULES_BASE + "2023SCP.pdf") < first_bundle


def test_feed_keeps_only_building_rule_notifications_since_2019():
    good = LSGD_GAZETTE_BASE + "gz20260802_1.pdf"
    feed = [
        _feed_post(good, "Kerala Municipality Building (Amendment) Rules, 2026."),
        _feed_post(
            LSGD_GAZETTE_BASE + "reg.pdf",
            "Kerala Panchayat Building (Regularisation of Unauthorised "
            "Construction) Amendment Rules, 2020.",
        ),
        _feed_post(
            LSGD_GAZETTE_BASE + "metro.pdf",
            "In exercise of powers conferred under clause (h) of rule 9 of the "
            "Kerala Municipality Building Rules, 1999 - Kochi Water Metro",
        ),
        _feed_post(
            LSGD_GAZETTE_BASE + "old.pdf",
            "Kerala Panchayat Building (Amendment) Rules, 2014",
            date="2014-01-13T00:00:00",
        ),
        _feed_post("https://evil.example/x.pdf", "Kerala Panchayat Building Rules"),
        "not a post",
    ]
    assert parse_gazette_feed(feed) == [good]
    assert parse_gazette_feed({"code": "rest_no_route"}) == []


@respx.mock
def test_fetch_json_requires_a_feed():
    respx.get(LSGD_GAZETTE_FEED).mock(return_value=httpx.Response(404))
    with pytest.raises(FetchError, match="not found"):
        fetch_json(LSGD_GAZETTE_FEED)
    respx.get(LSGD_GAZETTE_FEED).mock(
        return_value=httpx.Response(200, content=b"<html>")
    )
    with pytest.raises(FetchError, match="JSON"):
        fetch_json(LSGD_GAZETTE_FEED)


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


def test_check_stages_a_notification_found_only_in_the_feed(env):
    db, _ = env
    new = LSGD_GAZETTE_BASE + "gz20260802_1.pdf"
    feed = [_feed_post(new, "Kerala Municipality Building (Amendment) Rules, 2026.")]
    with respx.mock(assert_all_called=False) as router:
        _serve(router, {new: make_pdf(NOTIFICATION)}, feed=feed)
        out = service.check_for_updates(db)
    assert out["discovered"] == 1
    assert [n["filename"] for n in out["new"]] == ["gz20260802_1.pdf"]


def test_check_records_a_feed_failure_and_still_checks_known_sources(env):
    db, _ = env
    with respx.mock(assert_all_called=False) as router:
        _mock_sources(router, make_pdf(NOTIFICATION))
        router.routes.clear()
        router.get(LSGD_GAZETTE_FEED).mock(return_value=httpx.Response(503))
        router.get(KMBR_2025).mock(
            return_value=httpx.Response(200, content=make_pdf(NOTIFICATION))
        )
        router.get(url__regex=r".*").mock(return_value=httpx.Response(404))
        out = service.check_for_updates(db)
    assert [e["url"] for e in out["errors"]] == [LSGD_GAZETTE_FEED]
    assert [n["filename"] for n in out["new"]] == ["KBR2025.pdf"]


def test_bundle_of_held_notifications_is_covered_not_staged(env):
    db, kbr = env
    docs = {
        LSGD_KMBR_2025: make_pdf(NOTIFICATION),
        LSGD_KPBR_2025: make_pdf(KPBR_54),
        KMBR_2025: make_pdf(NOTIFICATION, KPBR_54),
    }
    with respx.mock(assert_all_called=False) as router:
        _serve(router, docs)
        out = service.check_for_updates(db)
    assert sorted(n["filename"] for n in out["new"]) == [
        "gz20251029_39867.pdf",
        "gz20251029_39868.pdf",
    ]
    bundle = _by_url(db, KMBR_2025)
    assert bundle.status == STATUS_COVERED
    assert bundle.go_number == "53/2025/LSGD, 54/2025/LSGD"
    assert bundle.rulebook == "kmbr,kpbr"
    assert "gz20251029_39868.pdf" in bundle.note
    assert not (kbr / service.STAGING_DIRNAME / f"{bundle.sha256}.pdf").exists()


def test_bundle_with_one_new_notification_is_staged_with_a_note(env):
    db, _ = env
    docs = {
        LSGD_KMBR_2025: make_pdf(NOTIFICATION),
        KMBR_2025: make_pdf(NOTIFICATION, KPBR_54),
    }
    with respx.mock(assert_all_called=False) as router:
        _serve(router, docs)
        service.check_for_updates(db)
    bundle = _by_url(db, KMBR_2025)
    assert bundle.status == STATUS_PENDING
    assert "53/2025/LSGD in gz20251029_39867.pdf" in bundle.note


def test_superseded_notification_is_never_staged(env):
    db, kbr = env
    march = LSGD_GAZETTE_BASE + "gz20250319_1.pdf"
    feed = [_feed_post(march, "Kerala Panchayat Building (Amendment) Rules, 2025.")]
    docs = {LSGD_KPBR_2025: make_pdf(KPBR_54), march: make_pdf(KPBR_15)}
    with respx.mock(assert_all_called=False) as router:
        _serve(router, docs, feed=feed)
        out = service.check_for_updates(db)
    assert [n["filename"] for n in out["new"]] == ["gz20251029_39868.pdf"]
    old = _by_url(db, march)
    assert old.status == STATUS_SUPERSEDED
    assert "54/2025/LSGD" in old.note
    assert not (kbr / service.STAGING_DIRNAME / f"{old.sha256}.pdf").exists()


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


def test_approve_retires_pending_notifications_it_supersedes(env):
    db, kbr = env
    march = LSGD_GAZETTE_BASE + "gz20250319_1.pdf"
    feed = [_feed_post(march, "Kerala Panchayat Building (Amendment) Rules, 2025.")]
    march_pdf = make_pdf(KPBR_15)  # same bytes both times: one document
    with respx.mock(assert_all_called=False) as router:
        _serve(router, {march: march_pdf}, feed=feed)
        service.check_for_updates(db)
        _serve(router, {march: march_pdf, LSGD_KPBR_2025: make_pdf(KPBR_54)}, feed=feed)
        service.check_for_updates(db)
    old, new = _by_url(db, march), _by_url(db, LSGD_KPBR_2025)
    assert old.status == new.status == STATUS_PENDING
    service.approve(db, new.id, "u1", ingest=lambda rebuild: None)
    db.refresh(old)
    assert old.status == STATUS_SUPERSEDED
    assert not (kbr / service.STAGING_DIRNAME / f"{old.sha256}.pdf").exists()


def test_approve_keeps_a_bundle_until_all_its_notifications_are_superseded(env):
    db, kbr = env
    bundle = AmendmentDocument(
        url=RULES_BASE + "bundle.pdf",
        sha256="b" * 64,
        filename="bundle.pdf",
        go_number="16/2025/LSGD, 15/2025/LSGD",
        status=STATUS_APPROVED,
    )
    db.add(bundle)
    db.commit()
    (kbr / "bundle.pdf").write_bytes(b"%PDF-old")
    doc = _stage(db)  # supersedes 16/2025 only
    service.approve(db, doc.id, None, ingest=lambda rebuild: None)
    db.refresh(bundle)
    assert bundle.status == STATUS_APPROVED
    assert (kbr / "bundle.pdf").exists()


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
