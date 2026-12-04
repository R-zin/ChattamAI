"""Normalizer bridging raw PDF extractions into a validated PlanFacts model."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import fitz
from pydantic import ValidationError

from app.config import get_settings
from app.pdf_intel.area_statement_parser import (
    _extract_from_text,
    parse_pdf_area_statement,
)
from app.pdf_intel.drawing_extractor import (
    classify_text_metadata,
    extract_title_block_info,
)
from app.rules.models import Jurisdiction, PlanFacts

logger = logging.getLogger(__name__)

# Below this many characters of embedded text a PDF is treated as a scan.
_MIN_TEXT_LAYER_CHARS = 40


def _ocr_scanned_pdf(pdf_path: Path) -> Optional[str]:
    """OCR text of an image-only PDF, or None when it has a text layer / OCR is off.

    Raises ``ValueError`` when the scan exceeds ``OCR_MAX_PAGES``. An OCR engine
    failure is logged and returns None so the vision fallback can still run.
    """
    settings = get_settings()
    if not settings.ocr_enabled:
        return None
    with fitz.open(str(pdf_path)) as doc:
        page_count = len(doc)
        text_chars = sum(len(page.get_text("text").strip()) for page in doc)
    if text_chars >= _MIN_TEXT_LAYER_CHARS:
        return None
    if page_count > settings.ocr_max_pages:
        raise ValueError(
            f"Scanned PDF has {page_count} pages; OCR is limited to "
            f"{settings.ocr_max_pages} (OCR_MAX_PAGES). Split the plan."
        )
    try:
        from app.rag.ocr import normalize_ocr_text, pdf_images_to_text

        return normalize_ocr_text(pdf_images_to_text(pdf_path)) or None
    except Exception as exc:  # noqa: BLE001 - fall back to vision extraction
        logger.warning("OCR of scanned PDF failed: %s", exc)
        return None


# Without these the engine cannot pick a rulebook, a Table 4 row or a Table 6 row.
REQUIRED_FACTS: Tuple[str, ...] = (
    "jurisdiction",
    "occupancy",
    "plot_area_sqm",
    "built_up_area_sqm",
)
# If any of these is missing after reading the text, ask the vision model too.
_VISION_TRIGGER = REQUIRED_FACTS + ("ground_coverage_sqm", "front_setback_m")

# Facts the review form offers, in display order (all optional except REQUIRED_FACTS).
REVIEW_FACTS: Tuple[str, ...] = REQUIRED_FACTS + (
    "panchayat_category",
    "occupancy_subtype",
    "total_floor_area_sqm",
    "ground_coverage_sqm",
    "building_height_m",
    "number_of_floors",
    "dwelling_units",
    "road_width_m",
    "front_setback_m",
    "rear_setback_m",
    "side_setback_1_m",
    "side_setback_2_m",
    "parking_slots_provided",
)

_INT_FACTS = {"number_of_floors", "dwelling_units", "parking_slots_provided"}
_PLAN_FIELDS = set(PlanFacts.model_fields)


class MissingPlanFacts(ValueError):
    """The drawing does not state a fact the check cannot run without."""

    def __init__(
        self,
        missing: List[str],
        extracted: Dict[str, Any],
        sources: Dict[str, str],
    ) -> None:
        self.missing = list(missing)
        self.extracted = dict(extracted)
        self.sources = dict(sources)
        super().__init__(
            "The drawing does not state: "
            + ", ".join(m.replace("_sqm", "").replace("_", " ") for m in missing)
            + ". Enter these facts and check again."
        )


def _jsonable(values: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (v.value if hasattr(v, "value") else v) for k, v in values.items()}


def read_plan_values_from_pdf(
    pdf_path: Path,
    overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Facts the drawing states, and where each came from. Nothing is assumed.

    Sources: ``area statement``, ``OCR``, ``title block``, ``vision model`` or
    ``entered`` (an override). A fact missing from the result is not stated.
    """
    overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
    ocr_text = _ocr_scanned_pdf(pdf_path)
    if ocr_text:
        # Scanned drawing: run the same text parsers over the OCR output.
        text_values = _extract_from_text(ocr_text)
        text_values["source_pdf_page"] = 1
        title = classify_text_metadata(ocr_text)
        text_source = "OCR"
    else:
        text_values = parse_pdf_area_statement(pdf_path)
        title = extract_title_block_info(pdf_path)
        text_source = "area statement"

    values: Dict[str, Any] = {}
    sources: Dict[str, str] = {}
    for key in ("jurisdiction", "occupancy"):
        if title.get(key) is not None:
            values[key] = title[key]
            sources[key] = title.get(f"{key}_source") or "title block"
    for key, value in text_values.items():
        if key in _PLAN_FIELDS and value is not None:
            values[key] = value
            sources.setdefault(key, text_source)
    if "source_pdf_page" in text_values:
        values["source_pdf_page"] = text_values["source_pdf_page"]

    if any(values.get(k) is None and k not in overrides for k in _VISION_TRIGGER):
        try:
            from app.pdf_intel.vision_extractor import extract_plan_values_with_vision

            for key, value in (extract_plan_values_with_vision(pdf_path) or {}).items():
                if (
                    key in _PLAN_FIELDS
                    and values.get(key) is None
                    and value is not None
                ):
                    values[key] = value
                    sources[key] = "vision model"
        except Exception as exc:  # noqa: BLE001 - the text values still stand
            logger.warning("Vision extraction fallback failed: %s", exc)

    for key, value in overrides.items():
        if key in _PLAN_FIELDS:
            values[key] = value
            sources[key] = "entered"
    return _consistent_values(values, sources), sources


def _consistent_values(
    values: Dict[str, Any], sources: Dict[str, str]
) -> Dict[str, Any]:
    """Drop values that contradict each other instead of guessing which is right."""
    out = dict(values)
    for key in _INT_FACTS:
        if out.get(key) is not None:
            out[key] = int(out[key])
    built_up = out.get("built_up_area_sqm")
    total_floor = out.get("total_floor_area_sqm")
    if (
        built_up is not None
        and total_floor is not None
        and float(total_floor) > float(built_up)
    ):
        # Total floor area is the built-up area less exclusions; a larger value
        # means one of the two was misread. Leave it unknown (the engine asks).
        logger.warning(
            "Ignoring total floor area %s m2 above built-up area %s m2",
            total_floor,
            built_up,
        )
        out.pop("total_floor_area_sqm")
        sources.pop("total_floor_area_sqm", None)
    jurisdiction = out.get("jurisdiction")
    if (
        jurisdiction is not None
        and Jurisdiction(jurisdiction) != Jurisdiction.PANCHAYAT
    ):
        out.pop("panchayat_category", None)
        sources.pop("panchayat_category", None)
    return out


def _invalid_facts(values: Dict[str, Any]) -> List[str]:
    """Stated facts whose value breaks the fact's own limits (e.g. a 0 m2 plot)."""
    try:
        PlanFacts.model_validate({k: v for k, v in values.items() if k in _PLAN_FIELDS})
    except ValidationError as exc:
        return sorted(
            {
                str(err["loc"][0])
                for err in exc.errors()
                if err.get("loc") and err.get("type") != "missing"
            }
        )
    return []


def plan_facts_from_values(
    values: Dict[str, Any], sources: Optional[Dict[str, str]] = None
) -> PlanFacts:
    """Validated PlanFacts, or MissingPlanFacts naming what must be entered.

    A value that cannot be right for its fact (a 0 m2 plot from an unfilled
    area statement, 0 floors) is a misread: it is dropped and treated as not
    stated, never corrected. ``sources`` is updated to match.
    """
    values = dict(values)
    sources = sources if sources is not None else {}
    for key in _invalid_facts(values):
        logger.warning("Ignoring %s=%r: not a valid value", key, values.get(key))
        values.pop(key, None)
        sources.pop(key, None)
    missing = [k for k in REQUIRED_FACTS if values.get(k) is None]
    if missing:
        raise MissingPlanFacts(missing, _jsonable(values), sources)
    return PlanFacts(**{k: v for k, v in values.items() if k in _PLAN_FIELDS})


def read_plan_facts_from_pdf(
    pdf_path: Path,
    overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[PlanFacts, Dict[str, str]]:
    values, sources = read_plan_values_from_pdf(pdf_path, overrides)
    return plan_facts_from_values(values, sources), sources


def build_plan_facts_from_pdf(
    pdf_path: Path,
    overrides: Optional[Dict[str, Any]] = None,
) -> PlanFacts:
    """PlanFacts from a drawing: only what it states (MissingPlanFacts otherwise)."""
    return read_plan_facts_from_pdf(pdf_path, overrides)[0]
