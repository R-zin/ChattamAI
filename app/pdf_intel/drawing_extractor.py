"""Title block metadata extractor for architectural PDFs.

Identifies:
- Statutory Jurisdiction (Grama Panchayat -> KPBR vs Municipality/Corporation -> KMBR)
- Occupancy Group (Residential A1, Commercial F, Educational B, etc.)
- Drawing Scale & Project Title
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict
import fitz  # PyMuPDF
from app.rules.models import Jurisdiction, OccupancyGroup


def extract_title_block_info(pdf_path: Path) -> Dict[str, Any]:
    """Scan PDF for title block metadata."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    doc = fitz.open(str(pdf_path))
    aggregated_text = ""
    try:
        if len(doc) == 0:
            return classify_text_metadata("")
        # Check first page and last page (where title blocks typically reside)
        pages_to_check = [0]
        if len(doc) > 1:
            pages_to_check.append(len(doc) - 1)
        for idx in pages_to_check:
            aggregated_text += " " + doc[idx].get_text("text")
    finally:
        doc.close()

    return classify_text_metadata(aggregated_text)


def _has_word(keywords: list[str], text: str) -> bool:
    """Check if any keyword appears as a whole word in text."""
    for kw in keywords:
        if re.search(r"\b" + re.escape(kw) + r"\b", text, re.IGNORECASE):
            return True
    return False


# "Occupancy: Group A1", "GROUP F", "Occupancy - B" ...
_EXPLICIT_GROUP = re.compile(
    r"(?:occupancy(?:\s*group)?|group)\s*[:\-]?\s*(?:group\s*)?"
    r"(A1|A2|B|C|D1|D|E|F|G1|G2|G3|H|I|J)\b",
    re.IGNORECASE,
)

# Keyword hints, most specific first. Generic room words ("hall", "office"
# alone in a house plan) are left out: they appear on most residential plans.
_KEYWORDS = (
    (
        OccupancyGroup.F_MERCANTILE,
        ["commercial building", "mercantile", "shopping", "shop building", "mall"],
    ),
    (OccupancyGroup.E_OFFICE, ["office building", "administrative building"]),
    (
        OccupancyGroup.B_EDUCATIONAL,
        ["school", "college", "educational", "kindergarten"],
    ),
    (OccupancyGroup.C_MEDICAL, ["hospital", "clinic", "nursing home", "dispensary"]),
    (
        OccupancyGroup.D_ASSEMBLY,
        [
            "auditorium",
            "assembly",
            "theatre",
            "convention centre",
            "community hall",
            "marriage hall",
            "wedding hall",
        ],
    ),
    (OccupancyGroup.H_STORAGE, ["warehouse", "godown"]),
    (OccupancyGroup.G1_INDUSTRIAL_NON_HAZARDOUS, ["industrial", "factory"]),
    (OccupancyGroup.A2_SPECIAL_RESIDENTIAL, ["hostel", "lodge", "dormitory"]),
    (
        OccupancyGroup.A1_RESIDENTIAL,
        ["residential", "residence", "villa", "dwelling", "house"],
    ),
)


def classify_text_metadata(text: str) -> Dict[str, Any]:
    """Jurisdiction and occupancy as the drawing states them (None if it does not).

    ``*_source`` says how each was found: ``title block`` when stated outright
    (e.g. "Group A1", "Grama Panchayat"), ``title block keyword`` when only
    guessed from wording such as "villa"; those need the user's confirmation.
    """
    lower = text.lower()

    jurisdiction = None
    if _has_word(["corporation", "municipality", "kmbr", "municipal"], lower):
        jurisdiction = Jurisdiction.MUNICIPALITY
    elif _has_word(["panchayat", "grama panchayat", "kpbr"], lower):
        jurisdiction = Jurisdiction.PANCHAYAT

    occupancy = None
    occupancy_source = None
    explicit = _EXPLICIT_GROUP.search(text)
    if explicit:
        occupancy = OccupancyGroup(explicit.group(1).upper())
        occupancy_source = "title block"
    else:
        for group, words in _KEYWORDS:
            if _has_word(words, lower):
                occupancy = group
                occupancy_source = "title block keyword"
                break

    scale_match = re.search(
        r"scale\s*[:=]?\s*([0-9]+\s*:\s*[0-9]+)", text, re.IGNORECASE
    )

    return {
        "jurisdiction": jurisdiction,
        "jurisdiction_source": "title block" if jurisdiction else None,
        "occupancy": occupancy,
        "occupancy_source": occupancy_source,
        "drawing_scale": scale_match.group(1).replace(" ", "") if scale_match else None,
        "has_explicit_jurisdiction": jurisdiction is not None,
        "has_explicit_occupancy": occupancy_source == "title block",
    }
