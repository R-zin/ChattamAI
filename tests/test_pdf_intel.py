"""Unit tests for the Architectural PDF Intelligence pipeline."""

import os
from pathlib import Path
import fitz  # PyMuPDF
import pytest

from app.pdf_intel.area_statement_parser import parse_pdf_area_statement
from app.pdf_intel.drawing_extractor import extract_title_block_info
from app.pdf_intel.normalizer import (
    MissingPlanFacts,
    build_plan_facts_from_pdf,
    read_plan_facts_from_pdf,
)
from app.pdf_intel.vision_extractor import (
    extract_plan_facts_with_nemotron_vl,
    render_pdf_page_to_image,
)
from app.rules.models import Jurisdiction, OccupancyGroup


@pytest.fixture
def sample_drawing_pdf(tmp_path: Path) -> Path:
    """Generate a clean synthetic architectural drawing PDF with an Area Statement."""
    pdf_path = tmp_path / "test_blueprint.pdf"
    doc = fitz.open()
    page = doc.new_page(width=842, height=595)  # A4 landscape

    # Draw Title Block
    page.insert_text(
        (50, 50),
        "PROPOSED RESIDENTIAL BUILDING IN EDAPPALLY GRAMA PANCHAYAT\n"
        "OWNER: ANAND MENON | DRAWING: GROUND & FIRST FLOOR PLAN\n"
        "SCALE: 1:100 | OCCUPANCY: GROUP A1 RESIDENTIAL\n",
        fontsize=12,
    )

    # Draw Area Statement Table
    table_text = (
        "SCHEDULE OF AREAS & COMPLIANCE\n"
        "-------------------------------\n"
        "Plot Area: 280.00 Sq.m (6.91 Cents)\n"
        "Ground Floor Area: 110.00 Sq.m\n"
        "First Floor Area: 95.00 Sq.m\n"
        "Total Built-up Area: 205.00 Sq.m\n"
        "Building Height: 7.80 m\n"
        "No. of Floors: 2 (G+1)\n"
        "Access Road Width: 4.20 m\n"
        "Front Setback: 3.40 m\n"
        "Rear Setback: 1.80 m\n"
        "Side Setback 1: 1.50 m\n"
        "Side Setback 2: 1.20 m\n"
        "Car Parking: 1 slot\n"
    )
    page.insert_text((50, 150), table_text, fontsize=10)

    doc.save(str(pdf_path))
    doc.close()
    return pdf_path


@pytest.fixture
def small_plot_drawing_pdf(tmp_path: Path) -> Path:
    """Generate a synthetic PDF for a small plot (2.5 cents) with relaxed setbacks."""
    pdf_path = tmp_path / "small_plot.pdf"
    doc = fitz.open()
    page = doc.new_page(width=842, height=595)

    page.insert_text(
        (50, 50),
        "PROPOSED SINGLE FAMILY VILLA - KERALA PANCHAYAT BUILDING RULES\n"
        "LOCATION: CHERANELLORE PANCHAYAT\n",
        fontsize=12,
    )

    table_text = (
        "AREA STATEMENT\n"
        "Plot Area: 2.50 Cents\n"
        "Ground Floor Area: 62.00 Sq.m\n"
        "Total Built-up Area: 105.00 Sq.m\n"
        "Building Height: 6.80 m\n"
        "Road Width: 3.00 m\n"
        "Front Setback: 2.10 m\n"
        "Rear Setback: 1.20 m\n"
        "Side Setback 1: 1.00 m\n"
        "Side Setback 2: 0.80 m\n"
        "Car Parking: 0\n"
    )
    page.insert_text((50, 120), table_text, fontsize=10)
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path


def test_parse_pdf_area_statement(sample_drawing_pdf: Path):
    """Verify regex-based table extraction from architectural PDF."""
    data = parse_pdf_area_statement(sample_drawing_pdf)
    assert data["plot_area_sqm"] == 280.00
    assert data["ground_coverage_sqm"] == 110.00
    assert data["built_up_area_sqm"] == 205.00
    assert data["building_height_m"] == 7.80
    assert data["number_of_floors"] == 2
    assert data["road_width_m"] == 4.20
    assert data["front_setback_m"] == 3.40
    assert data["rear_setback_m"] == 1.80
    assert data["side_setback_1_m"] == 1.50
    assert data["side_setback_2_m"] == 1.20
    assert data["parking_slots_provided"] == 1


def test_cent_conversion_in_small_plot(small_plot_drawing_pdf: Path):
    """Verify that '2.5 Cents' converts accurately to ~101.17 sq.m."""
    data = parse_pdf_area_statement(small_plot_drawing_pdf)
    assert "plot_area_sqm" in data
    # 2.5 * 40.4686 = 101.17 sqm
    assert pytest.approx(data["plot_area_sqm"], 0.1) == 101.17
    assert data["front_setback_m"] == 2.10


def test_title_block_classification(sample_drawing_pdf: Path):
    """Verify title block metadata classification."""
    meta = extract_title_block_info(sample_drawing_pdf)
    assert meta["jurisdiction"] == Jurisdiction.PANCHAYAT
    assert meta["occupancy"] == OccupancyGroup.A1_RESIDENTIAL
    assert meta["drawing_scale"] == "1:100"


def test_normalizer_build_plan_facts(sample_drawing_pdf: Path):
    """Verify building validated PlanFacts from PDF."""
    facts = build_plan_facts_from_pdf(sample_drawing_pdf)
    assert facts.jurisdiction == Jurisdiction.PANCHAYAT
    assert facts.occupancy == OccupancyGroup.A1_RESIDENTIAL
    assert facts.plot_area_sqm == 280.0
    assert facts.built_up_area_sqm == 205.0
    assert facts.front_setback_m == 3.40


def test_normalizer_raises_error_on_missing_mandatory_params(
    tmp_path: Path, monkeypatch
):
    """Nothing is assumed: an unreadable PDF names every required fact it lacks."""
    empty_pdf = tmp_path / "empty_blueprint.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.save(str(empty_pdf))
    doc.close()

    import app.pdf_intel.vision_extractor as ve

    monkeypatch.setattr(ve, "extract_plan_values_with_vision", lambda *a, **kw: None)

    with pytest.raises(MissingPlanFacts, match="does not state") as err:
        build_plan_facts_from_pdf(empty_pdf)
    assert err.value.missing == [
        "jurisdiction",
        "occupancy",
        "plot_area_sqm",
        "built_up_area_sqm",
    ]
    assert set(err.value.extracted) <= {"source_pdf_page"}


def test_render_pdf_page_to_image(sample_drawing_pdf: Path):
    """Verify rendering PDF sheet to JPEG bytes."""
    img_bytes, mime = render_pdf_page_to_image(sample_drawing_pdf, page_num=0)
    assert mime == "image/jpeg"
    assert len(img_bytes) > 1000
    assert img_bytes[:2] == b"\xff\xd8"  # JPEG magic bytes


def test_extract_plan_facts_with_nemotron_vl_mock(
    sample_drawing_pdf: Path, monkeypatch
):
    """Verify vision extraction parses LLM multimodal response into PlanFacts."""

    class MockVisionClient:
        def complete_vision(
            self,
            system: str,
            prompt: str,
            image_bytes: bytes,
            mime_type: str = "image/png",
        ) -> str:
            assert len(image_bytes) > 0
            assert mime_type == "image/jpeg"
            assert "JSON" in system
            return """```json
            {
                "jurisdiction": "panchayat",
                "occupancy": "A1",
                "plot_area_sqm": 350.0,
                "ground_coverage_sqm": 140.0,
                "built_up_area_sqm": 260.0,
                "building_height_m": 8.2,
                "number_of_floors": 2,
                "road_width_m": 5.0,
                "front_setback_m": 4.0,
                "rear_setback_m": 2.0,
                "side_setback_1_m": 1.8,
                "side_setback_2_m": 1.5,
                "parking_slots_provided": 2
            }
            ```"""

    facts = extract_plan_facts_with_nemotron_vl(
        sample_drawing_pdf,
        client=MockVisionClient(),
    )
    assert facts is not None
    assert facts.jurisdiction == Jurisdiction.PANCHAYAT
    assert facts.occupancy == OccupancyGroup.A1_RESIDENTIAL
    assert facts.plot_area_sqm == 350.0
    assert facts.ground_coverage_sqm == 140.0
    assert facts.built_up_area_sqm == 260.0
    assert facts.building_height_m == 8.2
    assert facts.number_of_floors == 2
    assert facts.road_width_m == 5.0
    assert facts.front_setback_m == 4.0
    assert facts.rear_setback_m == 2.0
    assert facts.side_setback_1_m == 1.8
    assert facts.side_setback_2_m == 1.5
    assert facts.parking_slots_provided == 2


def test_extract_plan_facts_with_nemotron_vl_invalid_json(sample_drawing_pdf: Path):
    """Ensure invalid or corrupted LLM output returns None gracefully."""

    class BadClient:
        def complete_vision(
            self,
            system: str,
            prompt: str,
            image_bytes: bytes,
            mime_type: str = "image/png",
        ) -> str:
            return "Sorry, I am unable to read this blueprint image."

    facts = extract_plan_facts_with_nemotron_vl(sample_drawing_pdf, client=BadClient())
    assert facts is None


def test_extract_plan_facts_no_credentials_returns_none(
    sample_drawing_pdf: Path, monkeypatch
):
    """When no API credentials exist, vision extractor returns None without raising."""
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "nvidia_api_key", None)
    monkeypatch.setattr(settings, "gemini_api_key", None)

    facts = extract_plan_facts_with_nemotron_vl(sample_drawing_pdf, client=None)
    assert facts is None


def test_normalizer_falls_back_to_vision_extractor(tmp_path: Path, monkeypatch):
    """Ensure build_plan_facts_from_pdf calls vision extractor when text parsing misses fields."""
    blank_pdf = tmp_path / "raster_blueprint.pdf"
    doc = fitz.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text((50, 50), "SCANNED RASTER DRAWING - NO TEXT TABLES", fontsize=14)
    doc.save(str(blank_pdf))
    doc.close()

    vision_values = {
        "jurisdiction": Jurisdiction.MUNICIPALITY,
        "occupancy": OccupancyGroup.A1_RESIDENTIAL,
        "plot_area_sqm": 300.0,
        "ground_coverage_sqm": 120.0,
        "built_up_area_sqm": 210.0,
        "front_setback_m": 3.5,
    }

    import app.pdf_intel.vision_extractor as ve

    monkeypatch.setattr(
        ve,
        "extract_plan_values_with_vision",
        lambda pdf_path, **kwargs: vision_values,
    )

    facts, sources = read_plan_facts_from_pdf(blank_pdf)
    assert facts.plot_area_sqm == 300.0
    assert facts.ground_coverage_sqm == 120.0
    assert facts.built_up_area_sqm == 210.0
    assert facts.front_setback_m == 3.5
    assert facts.jurisdiction == Jurisdiction.MUNICIPALITY
    assert sources["plot_area_sqm"] == "vision model"
    # What the model did not read stays unknown.
    assert facts.building_height_m is None
    assert facts.rear_setback_m is None
    assert facts.parking_slots_provided is None


@pytest.mark.live_nvidia
@pytest.mark.skipif(
    not os.getenv("NVIDIA_API_KEY")
    or os.getenv("NVIDIA_API_KEY", "").startswith(("nvapi-test", "sk-test", "mock")),
    reason="Live NVIDIA_API_KEY secret not available in environment",
)
def test_live_nemotron_vl_blueprint_parsing(sample_drawing_pdf: Path):
    """Live verification against NVIDIA NIM Nemotron-3.5-VL using Git Secret."""
    facts = extract_plan_facts_with_nemotron_vl(sample_drawing_pdf)
    assert facts is not None
    assert facts.plot_area_sqm > 0
    assert facts.ground_coverage_sqm > 0
    assert facts.built_up_area_sqm > 0
    assert facts.front_setback_m > 0


# -- OCR for scanned drawings -------------------------------------------------
_OCR_AREA_TEXT = (
    "PROPOSED RESIDENTIAL BUILDING IN EDAPPALLY GRAMA PANCHAYAT\n"
    "OCCUPANCY: GROUP A1 RESIDENTIAL\n"
    "Plot Area: 280.00 Sq.m\n"
    "Ground Floor Area: 110.00 Sq.m\n"
    "First Floor Area: 95.00 Sq.m\n"
    "Total Built-up Area: 205.00 Sq.m\n"
    "Building Height: 7.80 m\n"
    "No. of Floors: 2 (G+1)\n"
    "Access Road Width: 4.20 m\n"
    "Front Setback: 3.40 m\n"
    "Rear Setback: 1.80 m\n"
    "Side Setback 1: 1.50 m\n"
    "Side Setback 2: 1.20 m\n"
)


def _blank_pdf(tmp_path: Path, pages: int = 1) -> Path:
    pdf = tmp_path / "scan.pdf"
    doc = fitz.open()
    for _ in range(pages):
        doc.new_page()
    doc.save(str(pdf))
    doc.close()
    return pdf


def _ocr_on(monkeypatch, max_pages: int = 30):
    import app.pdf_intel.normalizer as norm

    class S:
        ocr_enabled = True
        ocr_max_pages = max_pages

    monkeypatch.setattr(norm, "get_settings", lambda: S())
    return norm


def test_scanned_pdf_is_ocrd_into_plan_facts(tmp_path: Path, monkeypatch):
    _ocr_on(monkeypatch)
    monkeypatch.setattr("app.rag.ocr.pdf_images_to_text", lambda p: _OCR_AREA_TEXT)
    facts = build_plan_facts_from_pdf(_blank_pdf(tmp_path))
    assert facts.plot_area_sqm == 280.0
    assert facts.built_up_area_sqm == 205.0
    assert facts.front_setback_m == 3.40
    assert facts.jurisdiction == Jurisdiction.PANCHAYAT


def test_scanned_pdf_over_page_cap_rejected(tmp_path: Path, monkeypatch):
    _ocr_on(monkeypatch, max_pages=2)
    monkeypatch.setattr(
        "app.rag.ocr.pdf_images_to_text",
        lambda p: pytest.fail("OCR must not run past the page cap"),
    )
    with pytest.raises(ValueError, match="OCR_MAX_PAGES"):
        build_plan_facts_from_pdf(_blank_pdf(tmp_path, pages=3))


def test_text_pdf_does_not_trigger_ocr(sample_drawing_pdf: Path, monkeypatch):
    _ocr_on(monkeypatch)
    monkeypatch.setattr(
        "app.rag.ocr.pdf_images_to_text",
        lambda p: pytest.fail("OCR must not run on a text PDF"),
    )
    assert build_plan_facts_from_pdf(sample_drawing_pdf).plot_area_sqm == 280.0


def test_scanned_pdf_ocr_failure_falls_through_to_clear_error(
    tmp_path: Path, monkeypatch
):
    _ocr_on(monkeypatch)

    def boom(p):
        raise RuntimeError("OCR dependency missing")

    monkeypatch.setattr("app.rag.ocr.pdf_images_to_text", boom)
    import app.pdf_intel.vision_extractor as ve

    monkeypatch.setattr(ve, "extract_plan_values_with_vision", lambda *a, **kw: None)
    with pytest.raises(MissingPlanFacts, match="does not state"):
        build_plan_facts_from_pdf(_blank_pdf(tmp_path))


def test_total_floor_area_is_kept_apart_from_built_up_area():
    from app.pdf_intel.area_statement_parser import _extract_from_text

    data = _extract_from_text(
        "AREA STATEMENT\n"
        "Plot Area: 300.00 Sq.m\n"
        "Total Built-up Area: 260.00 Sq.m\n"
        "Total Floor Area: 231.50 Sq.m\n"
        "No. of Dwelling Units: 1\n"
        "Category II Grama Panchayat\n"
    )
    assert data["built_up_area_sqm"] == 260.0
    assert data["total_floor_area_sqm"] == 231.5
    assert data["dwelling_units"] == 1
    assert data["panchayat_category"] == "II"


@pytest.mark.parametrize(
    "line,expected",
    [
        ("Panchayat Category: I", "I"),
        ("Category-I Village Panchayat", "I"),
        ("category 2 panchayat", "II"),
        ("Occupancy Category: A1", None),
    ],
)
def test_panchayat_category_parsing(line, expected):
    from app.pdf_intel.area_statement_parser import _extract_from_text

    assert _extract_from_text(line).get("panchayat_category") == expected


def test_normalizer_passes_new_facts_and_drops_impossible_total_floor_area(
    tmp_path: Path,
):
    def plan(total_floor: float) -> Path:
        path = tmp_path / f"plan_{total_floor}.pdf"
        doc = fitz.open()
        doc.new_page().insert_text(
            (50, 50),
            "Plot Area: 300.00 Sq.m\n"
            "Ground Floor Area: 120.00 Sq.m\n"
            "Total Built-up Area: 210.00 Sq.m\n"
            f"Total Floor Area: {total_floor:.2f} Sq.m\n"
            "Front Setback: 3.50 m\n"
            "No. of Units: 4\n"
            "Occupancy: Group A1\n"
            "Panchayat Category: II\n",
        )
        doc.save(str(path))
        doc.close()
        return path

    facts = build_plan_facts_from_pdf(plan(190.0))
    assert facts.total_floor_area_sqm == 190.0
    assert facts.dwelling_units == 4
    assert facts.panchayat_category is not None
    assert facts.panchayat_category.value == "II"
    # Above the built-up area it cannot be right; it is left for the engine to ask.
    assert build_plan_facts_from_pdf(plan(250.0)).total_floor_area_sqm is None


def test_unstated_facts_stay_empty_and_sources_are_recorded(
    tmp_path: Path, monkeypatch
):
    import app.pdf_intel.vision_extractor as ve

    monkeypatch.setattr(ve, "extract_plan_values_with_vision", lambda *a, **kw: None)
    pdf = tmp_path / "partial.pdf"
    doc = fitz.open()
    doc.new_page().insert_text(
        (50, 50),
        "PROPOSED VILLA, KUMARAKOM GRAMA PANCHAYAT\n"
        "Plot Area: 300.00 Sq.m\n"
        "Total Built-up Area: 180.00 Sq.m\n",
    )
    doc.save(str(pdf))
    doc.close()

    facts, sources = read_plan_facts_from_pdf(pdf)
    for field in (
        "building_height_m",
        "road_width_m",
        "rear_setback_m",
        "side_setback_1_m",
        "side_setback_2_m",
        "ground_coverage_sqm",
        "number_of_floors",
        "parking_slots_provided",
    ):
        assert getattr(facts, field) is None, field
    assert sources["plot_area_sqm"] == "area statement"
    assert sources["jurisdiction"] == "title block"
    # "villa" is only a hint, so the user is asked to confirm it.
    assert sources["occupancy"] == "title block keyword"


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "RESIDENCE FOR MR X - LIVING HALL, DINING HALL",
            OccupancyGroup.A1_RESIDENTIAL,
        ),
        ("Occupancy: Group F (shops) with a dining hall", OccupancyGroup.F_MERCANTILE),
        ("COMMUNITY HALL FOR THE PANCHAYAT", OccupancyGroup.D_ASSEMBLY),
        ("SITE PLAN", None),
    ],
)
def test_title_block_occupancy(text, expected):
    from app.pdf_intel.drawing_extractor import classify_text_metadata

    assert classify_text_metadata(text)["occupancy"] == expected


def test_title_block_states_nothing_when_text_is_silent():
    from app.pdf_intel.drawing_extractor import classify_text_metadata

    meta = classify_text_metadata("GROUND FLOOR PLAN")
    assert meta["jurisdiction"] is None and meta["occupancy"] is None
    assert meta["drawing_scale"] is None


def test_vision_values_keep_only_what_the_model_states():
    from app.pdf_intel.vision_extractor import _stated_values

    values = _stated_values(
        {
            "jurisdiction": "unknown",
            "occupancy": "Building",
            "plot_area_sqm": 240,
            "built_up_area_sqm": "180",
            "building_height_m": None,
            "rear_setback_m": 0,
            "parking_slots_provided": None,
            "number_of_floors": 2.5,
        }
    )
    assert values == {
        "plot_area_sqm": 240.0,
        "built_up_area_sqm": 180.0,
        "rear_setback_m": 0.0,
        "source_pdf_page": 1,
    }
