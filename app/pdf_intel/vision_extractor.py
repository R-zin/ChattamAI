"""Multimodal Vision Extractor using NVIDIA Nemotron 3.5 Super VL 120B.

Renders architectural drawing PDF sheets to high-resolution raster images
and uses multimodal vision-language models to extract certified Area Statements,
Site Plans, and statutory compliance parameters directly into PlanFacts models.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import fitz

from app.config import get_settings
from app.rules.models import Jurisdiction, OccupancyGroup, PlanFacts

logger = logging.getLogger(__name__)

NEMOTRON_VL_SYSTEM_PROMPT = """You are an expert architectural blueprint and CAD drawing analyzer specialized in Kerala Building Rules (KMBR / KPBR).
Your job is to read the architectural drawing image, locate the Area Statement schedule table, Site Plan, and Title Block, and extract the exact statutory parameters in square metres and metres.

Return ONLY a valid JSON object matching this schema:
{
  "jurisdiction": "panchayat" or "municipality",
  "occupancy": "A1" or other valid Chapter IV group,
  "plot_area_sqm": <float, total plot area in square metres>,
  "ground_coverage_sqm": <float, plinth / ground coverage area in square metres>,
  "built_up_area_sqm": <float, total built-up area (all floors) in square metres>,
  "total_floor_area_sqm": <float or null, "total floor area" if the drawing states it separately from the built-up area>,
  "panchayat_category": "I" or "II" or null (Village Panchayat category, if stated),
  "dwelling_units": <int or null, number of dwelling units / flats, if stated>,
  "building_height_m": <float, total building height in metres from ground to terrace floor>,
  "number_of_floors": <int, total number of floors>,
  "road_width_m": <float, width of abutting access road in metres>,
  "front_setback_m": <float, clear front setback distance in metres>,
  "rear_setback_m": <float, clear rear setback distance in metres>,
  "side_setback_1_m": <float, first / larger side yard setback in metres>,
  "side_setback_2_m": <float, second / smaller side yard setback in metres>,
  "parking_slots_provided": <int, number of car parking slots provided>
}

Rules:
1. All areas must be converted to square metres (sqm). If in cents, multiply by 40.47. If in sqft, divide by 10.764.
2. All setbacks and heights must be in metres (m). If in feet/inches, convert to metres (1 ft = 0.3048 m).
3. If ground coverage is specified as a percentage, multiply by plot_area_sqm.
4. Use null for anything the drawing does not state; never estimate it.
5. Output raw JSON only. Do not wrap in markdown or add conversational filler.
"""

NEMOTRON_VL_EXTRACTION_PROMPT = "Extract all architectural schedule parameters and site plan setbacks from this drawing into JSON."


def render_pdf_page_to_image(
    pdf_path: Path,
    page_num: int = 0,
    target_dpi: int = 150,
) -> Tuple[bytes, str]:
    """Render a PDF sheet into high-resolution JPEG bytes for vision models.

    Scales the page dynamically to keep maximum dimensions around 2048px for optimal
    token economy and vision model performance.
    """
    doc = fitz.open(str(pdf_path))
    if len(doc) == 0 or page_num >= len(doc):
        return b"", "image/jpeg"

    page = doc[page_num]
    rect = page.rect
    max_dim = max(rect.width, rect.height)
    if max_dim > 0:
        target_max_pixels = 2048.0
        zoom = min(2.5, max(1.0, target_max_pixels / max_dim))
    else:
        zoom = target_dpi / 72.0

    matrix = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=matrix)
    img_bytes = pix.tobytes("jpeg")
    return img_bytes, "image/jpeg"


def _clean_json_text(raw_text: str) -> Optional[Dict[str, Any]]:
    """Extract and parse JSON object from LLM response text."""
    if not raw_text or not raw_text.strip():
        return None

    cleaned = raw_text.strip()
    if "```json" in cleaned:
        cleaned = cleaned.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in cleaned:
        cleaned = cleaned.split("```", 1)[1].split("```", 1)[0].strip()

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    # Fallback to regex search for { ... }
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass

    return None


def _normalize_jurisdiction(raw_val: Any) -> Optional[Jurisdiction]:
    """Jurisdiction named in the model output, or None if it names none."""
    val = str(raw_val or "").strip().lower()
    if any(k in val for k in ("municip", "corp", "urban", "kmbr")):
        return Jurisdiction.MUNICIPALITY
    if any(k in val for k in ("panchayat", "kpbr", "village", "grama")):
        return Jurisdiction.PANCHAYAT
    return None


_GROUP_RE = re.compile(
    r"^\s*(?:GROUP[\s-]*)?(A1|A2|B|C|D1|D|E|F|G1|G2|G3|H|I|J)\b", re.IGNORECASE
)


def _normalize_occupancy(raw_val: Any) -> Optional[OccupancyGroup]:
    """Occupancy group named in the model output ("A1", "Group F"...), else None."""
    match = _GROUP_RE.match(str(raw_val or ""))
    return OccupancyGroup(match.group(1).upper()) if match else None


_POSITIVE = (
    "plot_area_sqm",
    "built_up_area_sqm",
    "ground_coverage_sqm",
    "total_floor_area_sqm",
    "building_height_m",
    "road_width_m",
)
_NON_NEGATIVE = (
    "front_setback_m",
    "rear_setback_m",
    "side_setback_1_m",
    "side_setback_2_m",
)
_COUNTS = {"number_of_floors": 1, "dwelling_units": 1, "parking_slots_provided": 0}


def _number(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _stated_values(data: Dict[str, Any], source_page: int = 1) -> Dict[str, Any]:
    """Keep only the facts the model actually read; nothing is filled in."""
    out: Dict[str, Any] = {}
    for key in _POSITIVE:
        value = _number(data.get(key))
        if value is not None and value > 0:
            out[key] = value
    for key in _NON_NEGATIVE:
        value = _number(data.get(key))
        if value is not None and value >= 0:
            out[key] = value
    for key, minimum in _COUNTS.items():
        value = _number(data.get(key))
        if value is not None and value >= minimum and float(value).is_integer():
            out[key] = int(value)
    jurisdiction = _normalize_jurisdiction(data.get("jurisdiction"))
    if jurisdiction is not None:
        out["jurisdiction"] = jurisdiction
    occupancy = _normalize_occupancy(data.get("occupancy"))
    if occupancy is not None:
        out["occupancy"] = occupancy
    category = str(data.get("panchayat_category") or "").strip().upper()
    if category in ("I", "II") and jurisdiction != Jurisdiction.MUNICIPALITY:
        out["panchayat_category"] = category
    if isinstance(data.get("bounding_boxes"), dict):
        out["bounding_boxes"] = data["bounding_boxes"]
    if out:
        out["source_pdf_page"] = source_page
    return out


def _convert_dict_to_plan_facts(
    data: Dict[str, Any],
    source_page: int = 1,
) -> Optional[PlanFacts]:
    """PlanFacts from the stated values, or None when a required fact is missing."""
    values = _stated_values(data, source_page)
    required = ("jurisdiction", "occupancy", "plot_area_sqm", "built_up_area_sqm")
    if any(values.get(k) is None for k in required):
        logger.warning(
            "Vision extraction did not state: %s",
            ", ".join(k for k in required if values.get(k) is None),
        )
        return None
    total_floor = values.get("total_floor_area_sqm")
    if total_floor is not None and total_floor > values["built_up_area_sqm"]:
        values.pop("total_floor_area_sqm")
    try:
        return PlanFacts(**values)
    except Exception as exc:  # noqa: BLE001 - malformed model output
        logger.warning("Error constructing PlanFacts from vision data: %s", exc)
        return None


def _vision_client(client: Optional[Any]) -> Optional[Any]:
    if client is not None:
        return client
    settings = get_settings()
    has_nvidia = bool(
        os.getenv("NVIDIA_API_KEY")
        or os.getenv("NIM_API_KEY")
        or getattr(settings, "nvidia_api_key", None)
    )
    has_gemini = bool(
        os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or getattr(settings, "gemini_api_key", None)
    )
    if has_nvidia:
        from app.rag.llm import NimClient

        return NimClient(model="nvidia/nemotron-3.5-super-vl-120b-a12b")
    if has_gemini:
        from app.rag.llm import GeminiClient

        return GeminiClient()
    logger.info("No vision LLM credentials configured. Skipping vision extraction.")
    return None


def _vision_json(
    pdf_path: Path, page_num: int, client: Any
) -> Optional[Dict[str, Any]]:
    img_bytes, mime_type = render_pdf_page_to_image(pdf_path, page_num=page_num)
    if not img_bytes:
        return None
    raw_response = client.complete_vision(
        system=NEMOTRON_VL_SYSTEM_PROMPT,
        prompt=NEMOTRON_VL_EXTRACTION_PROMPT,
        image_bytes=img_bytes,
        mime_type=mime_type,
    )
    data = _clean_json_text(raw_response)
    if not data:
        logger.warning("Vision model returned non-JSON content: %s", raw_response[:200])
    return data


def extract_plan_values_with_vision(
    pdf_path: Path,
    page_num: int = 0,
    client: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Facts a vision model reads off the drawing (only those it states)."""
    client = _vision_client(client)
    if client is None:
        return None
    try:
        data = _vision_json(pdf_path, page_num, client)
        return _stated_values(data, source_page=page_num + 1) if data else None
    except Exception as exc:  # noqa: BLE001 - extraction is best effort
        logger.warning("Vision extraction failed: %s", exc)
        return None


def extract_plan_facts_with_nemotron_vl(
    pdf_path: Path,
    page_num: int = 0,
    client: Optional[Any] = None,
) -> Optional[PlanFacts]:
    """PlanFacts read by a vision model, or None if it misses a required fact.

    Nothing the model does not state is filled in.
    """
    client = _vision_client(client)
    if client is None:
        return None
    try:
        data = _vision_json(pdf_path, page_num, client)
        return (
            _convert_dict_to_plan_facts(data, source_page=page_num + 1)
            if data
            else None
        )
    except Exception as exc:  # noqa: BLE001 - extraction is best effort
        logger.warning("Nemotron-VL vision extraction failed: %s", exc)
        return None
