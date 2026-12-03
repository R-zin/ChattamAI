"""Advisory KBR self-assessment PDF (V2).

Renders the symbolic engine's checks (app/rules) for a plan evaluated under
the Kerala Panchayat / Municipality Building Rules, 2019 as amended. It is the
applicant's own pre-check, never a government document or an approval.
"""

from __future__ import annotations

import re
import textwrap
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.rules.evaluator import FACT_LABELS
from app.rules.models import ComplianceEvaluation, PlanFacts, RuleCheck

# The built-in PDF fonts are Latin-1 only; spell out the few symbols the
# engine's text uses instead of printing "?".
_ASCII = str.maketrans(
    {
        "²": "2",
        "≥": ">=",
        "≤": "<=",
        "–": "-",
        "—": "-",
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "×": "x",
    }
)


def _escape_pdf_str(text: str) -> str:
    if not text:
        return ""
    text = text.translate(_ASCII)
    text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return re.sub(r"[^\x20-\x7E]", "?", text)


class PDFReportCanvas:
    """Multi-page A4 canvas with typography and layout helpers."""

    def __init__(self):
        self.pages: List[str] = []
        self.current_stream: List[str] = []
        self.page_width = 595.0
        self.page_height = 842.0
        self.margin = 40.0
        self.content_width = self.page_width - (2 * self.margin)
        self.y = self.page_height - self.margin

    def new_page(self):
        if self.current_stream:
            self.pages.append("\n".join(self.current_stream))
            self.current_stream = []
        self.y = self.page_height - self.margin
        self.current_stream.append("0 0 0 rg")

    def ensure_space(self, needed_pt: float):
        if self.y - needed_pt < self.margin + 35:
            self.new_page()

    def draw_rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        r: float,
        g: float,
        b: float,
        fill: bool = True,
    ):
        color_cmd = (
            f"{r:.2f} {g:.2f} {b:.2f} rg" if fill else f"{r:.2f} {g:.2f} {b:.2f} RG"
        )
        op = "f" if fill else "S"
        self.current_stream.append(
            f"q {color_cmd} {x:.1f} {y:.1f} {w:.1f} {h:.1f} re {op} Q"
        )

    def draw_line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        r: float = 0.7,
        g: float = 0.7,
        b: float = 0.7,
        width: float = 1.0,
    ):
        self.current_stream.append(
            f"q {r:.2f} {g:.2f} {b:.2f} RG {width:.1f} w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S Q"
        )

    def draw_text(
        self,
        text: str,
        x: float,
        y: float,
        font: str = "F1",
        size: float = 10.0,
        r: float = 0.1,
        g: float = 0.1,
        b: float = 0.1,
    ):
        clean = _escape_pdf_str(text)
        self.current_stream.append(
            f"BT /{font} {size:.1f} Tf {r:.2f} {g:.2f} {b:.2f} rg {x:.1f} {y:.1f} Td ({clean}) Tj ET"
        )

    def to_bytes(self) -> bytes:
        if self.current_stream:
            self.pages.append("\n".join(self.current_stream))
            self.current_stream = []

        total_pages = len(self.pages)
        if total_pages == 0:
            self.pages.append("")
            total_pages = 1

        objects: List[str] = []
        page_refs: List[str] = []

        # Obj 1: Catalog
        objects.append("<< /Type /Catalog /Pages 2 0 R >>")
        # Obj 2: Pages placeholder
        objects.append("")
        # Obj 3, 4: Standard Fonts
        objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

        # Create Page and Stream objects
        obj_num = 5
        for page_idx, stream_content in enumerate(self.pages):
            page_obj_idx = obj_num
            stream_obj_idx = obj_num + 1
            obj_num += 2

            page_refs.append(f"{page_obj_idx} 0 R")
            page_dict = (
                f"<< /Type /Page /Parent 2 0 R\n"
                f"   /MediaBox [0 0 {self.page_width:.1f} {self.page_height:.1f}]\n"
                f"   /Contents {stream_obj_idx} 0 R\n"
                f"   /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>"
            )
            objects.append(page_dict)

            stream_bytes = stream_content.encode("latin-1", errors="replace")
            stream_obj = (
                f"<< /Length {len(stream_bytes)} >>\n"
                f"stream\n"
                f"{stream_content}\n"
                f"endstream"
            )
            objects.append(stream_obj)

        # Update Obj 2 (Pages)
        objects[1] = (
            f"<< /Type /Pages /Kids [{' '.join(page_refs)}] /Count {total_pages} >>"
        )

        # Build xref table
        pdf_parts: List[bytes] = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
        xref_offsets: List[int] = [0]
        cur_offset = len(pdf_parts[0])

        for i, obj in enumerate(objects, start=1):
            xref_offsets.append(cur_offset)
            block = f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1", errors="replace")
            pdf_parts.append(block)
            cur_offset += len(block)

        xref_pos = cur_offset
        xref_block = f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
        for offset in xref_offsets[1:]:
            xref_block += f"{offset:010d} 00000 n \n"
        pdf_parts.append(xref_block.encode("latin-1"))

        trailer = (
            f"trailer\n"
            f"<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        )
        pdf_parts.append(trailer.encode("latin-1"))

        return b"".join(pdf_parts)


STATUS_LABELS = {
    "pass": ("PASS", (0.1, 0.5, 0.2)),
    "fail": ("ISSUE", (0.8, 0.1, 0.1)),
    "needs_input": ("NEEDS INPUT", (0.75, 0.45, 0.0)),
    "not_applicable": ("N/A", (0.4, 0.4, 0.4)),
}


def _number(value: Optional[float], unit: str) -> str:
    if value is None:
        return "-"
    if unit in ("slots", "floors"):
        return f"{int(round(value))} {unit}"
    if unit == "ratio":
        return f"{value:.2f}"
    if unit == "%":
        return f"{value:.2f} %"
    return f"{value:g} {unit}".strip()


def _requirement(check: RuleCheck) -> str:
    if check.status == "not_applicable":
        return "Does not apply"
    if check.required_value is None:
        return "See note"
    word = "Max" if check.comparison == "max" else "Min"
    return f"{word} {_number(check.required_value, check.unit)}"


# Fact -> unit, in the order the report lists them.
_FACT_UNITS = (
    ("plot_area_sqm", "m2"),
    ("built_up_area_sqm", "m2"),
    ("total_floor_area_sqm", "m2"),
    ("ground_coverage_sqm", "m2"),
    ("building_height_m", "m"),
    ("number_of_floors", ""),
    ("dwelling_units", ""),
    ("road_width_m", "m"),
    ("front_setback_m", "m"),
    ("rear_setback_m", "m"),
    ("side_setback_1_m", "m"),
    ("side_setback_2_m", "m"),
    ("parking_slots_provided", ""),
)
_SOURCE_TEXT = {
    "entered": "entered by the applicant",
    "area statement": "read from the area statement",
    "OCR": "read from the scanned drawing (OCR)",
    "title block": "read from the title block",
    "title block keyword": "inferred from title block wording",
    "vision model": "read by a vision model",
}


def _fact_rows(facts: PlanFacts, sources: Dict[str, str]) -> List[str]:
    """One line per fact: value and source, or "not stated"."""
    rows = []
    for key, unit in _FACT_UNITS:
        value = getattr(facts, key)
        label = FACT_LABELS.get(key, key.replace("_", " "))
        label = label[:1].upper() + label[1:]
        if value is None:
            rows.append(f"{label}: not stated")
            continue
        text = f"{value:g} {unit}".strip() if isinstance(value, float) else str(value)
        source = _SOURCE_TEXT.get(sources.get(key, ""))
        rows.append(f"{label}: {text}" + (f" ({source})" if source else ""))
    return rows


def _wrapped(c: "PDFReportCanvas", text: str, x: float, width: int, **style) -> None:
    """Draw ``text`` wrapped below the current position (baseline 8 pt down)."""
    for line in textwrap.wrap(text, width=width):
        c.ensure_space(11)
        c.draw_text(line, x, c.y - 8, **style)
        c.y -= 10


def generate_compliance_pdf_report_v2(
    facts: PlanFacts,
    evaluation: ComplianceEvaluation,
    remediations: Optional[List[Dict[str, Any]]] = None,
    document_title: str = "Architectural Building Plan",
    fact_sources: Optional[Dict[str, str]] = None,
) -> bytes:
    """Generate the advisory KBR self-assessment report for a plan.

    It is the applicant's own pre-check. It must never read as a government
    document, a certificate or an approval: no LSGD/Government branding, no
    local-body sign-off, no permit wording.
    """
    c = PDFReportCanvas()
    m = c.margin
    cw = c.content_width
    status = evaluation.status or ("pass" if evaluation.is_compliant else "fail")

    # Header bar (neutral; not styled after any government document)
    c.draw_rect(m, c.y - 45, cw, 45, 0.15, 0.20, 0.27, fill=True)
    c.draw_text(
        "CHATTAMAI - KERALA BUILDING RULES SELF-ASSESSMENT (ADVISORY)",
        m + 14,
        c.y - 20,
        font="F2",
        size=10,
        r=1,
        g=1,
        b=1,
    )
    c.draw_text(
        "Automated pre-check (KPBR / KMBR 2019). Not a permit, approval or certificate.",
        m + 14,
        c.y - 35,
        font="F1",
        size=8.5,
        r=0.9,
        g=0.9,
        b=0.9,
    )
    c.y -= 58

    # Metadata block
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.draw_text(f"Submission: {document_title}", m, c.y, font="F2", size=10)
    c.draw_text(f"Checked: {now_str}", m + cw - 160, c.y, font="F1", size=9)
    c.y -= 14
    rules = evaluation.rules_version or (
        "KPBR 2019" if facts.jurisdiction.value == "panchayat" else "KMBR 2019"
    )
    c.draw_text(
        f"Jurisdiction: {facts.jurisdiction.value.upper()} - {rules}",
        m,
        c.y,
        font="F1",
        size=9,
    )
    c.draw_text(
        f"Occupancy: Group {facts.occupancy.value}"
        + (f" ({facts.occupancy_subtype.value})" if facts.occupancy_subtype else ""),
        m + cw - 160,
        c.y,
        font="F1",
        size=9,
    )
    c.y -= 18

    # Result banner
    v_count = len(evaluation.violations)
    if status == "pass":
        banner, colour = "RESULT: NO ISSUES FOUND IN THE CHECKS RUN", (0.10, 0.55, 0.25)
    elif status == "fail":
        banner = f"RESULT: {v_count} ISSUE{'S' if v_count != 1 else ''} FOUND - REVISE BEFORE APPLYING"
        colour = (0.75, 0.15, 0.15)
    else:
        waiting = sum(1 for ch in evaluation.checks if ch.status == "needs_input")
        banner = f"RESULT: INCOMPLETE - {waiting} CHECK{'S' if waiting != 1 else ''} NEED{'S' if waiting == 1 else ''} MORE INFORMATION"
        colour = (0.70, 0.42, 0.0)
    c.draw_rect(m, c.y - 32, cw, 32, *colour, fill=True)
    c.draw_text(banner, m + 15, c.y - 20, font="F2", size=11, r=1, g=1, b=1)
    c.y -= 44

    # Scorecard
    c.draw_text("1. CHECKS RUN", m, c.y, font="F2", size=10)
    c.y -= 14
    c.draw_rect(m, c.y - 18, cw, 18, 0.92, 0.93, 0.95, fill=True)
    c.draw_text("Check", m + 6, c.y - 13, font="F2", size=8.5)
    c.draw_text("Plan", m + 175, c.y - 13, font="F2", size=8.5)
    c.draw_text("Requirement", m + 260, c.y - 13, font="F2", size=8.5)
    c.draw_text("Status", m + 360, c.y - 13, font="F2", size=8.5)
    c.draw_text("Shortfall", m + 445, c.y - 13, font="F2", size=8.5)
    c.y -= 20

    deficits = {v.parameter: v.deficit for v in evaluation.violations}
    for idx, check in enumerate(evaluation.checks):
        c.ensure_space(16)
        bg = (0.97, 0.98, 0.99) if idx % 2 == 0 else (1.0, 1.0, 1.0)
        c.draw_rect(m, c.y - 15, cw, 15, *bg, fill=True)
        label, (r, g, b) = STATUS_LABELS[check.status]
        c.draw_text(check.parameter, m + 6, c.y - 11, font="F1", size=8)
        c.draw_text(_number(check.actual_value, check.unit), m + 175, c.y - 11, size=8)
        c.draw_text(_requirement(check), m + 260, c.y - 11, size=8)
        c.draw_text(label, m + 360, c.y - 11, font="F2", size=8, r=r, g=g, b=b)
        if check.parameter in deficits and check.status == "fail":
            c.draw_text(
                _number(deficits[check.parameter], check.unit),
                m + 445,
                c.y - 11,
                size=8,
            )
        c.y -= 16
        explain = check.status in ("fail", "needs_input") or (
            check.status == "pass" and check.required_value is None
        )
        if explain and check.detail:
            _wrapped(
                c, check.detail, m + 14, 110, font="F1", size=7, r=0.3, g=0.3, b=0.3
            )
            c.y -= 3
    if not evaluation.checks:
        for v in evaluation.violations:
            c.ensure_space(14)
            c.draw_text(f"  {v.parameter}: {v.description}", m + 6, c.y, size=8)
            c.y -= 13
    c.y -= 10

    section = 2
    if evaluation.missing_facts:
        c.ensure_space(40)
        c.draw_text(
            f"{section}. INFORMATION NEEDED TO FINISH THE CHECK",
            m,
            c.y,
            font="F2",
            size=10,
        )
        section += 1
        c.y -= 14
        for fact in evaluation.missing_facts:
            c.ensure_space(13)
            c.draw_text(f"  - {FACT_LABELS.get(fact, fact)}", m + 6, c.y, size=8.5)
            c.y -= 12
        c.y -= 8

    # The facts the checks used, and where each came from
    c.ensure_space(40)
    c.draw_text(f"{section}. PLAN FACTS USED", m, c.y, font="F2", size=10)
    section += 1
    c.y -= 14
    for line in _fact_rows(facts, fact_sources or {}):
        _wrapped(c, line, m + 6, 110, font="F1", size=8, r=0.2, g=0.2, b=0.2)
    c.y -= 8

    # Provisions applied
    c.ensure_space(45)
    c.draw_text(f"{section}. PROVISIONS APPLIED", m, c.y, font="F2", size=10)
    section += 1
    c.y -= 14
    if evaluation.applied_concessions:
        for conc in evaluation.applied_concessions:
            _wrapped(
                c, f"[x] {conc}", m + 6, 105, font="F1", size=8.5, r=0.1, g=0.45, b=0.2
            )
    else:
        c.draw_text(
            "  General limits applied (no relaxation used).",
            m + 6,
            c.y,
            font="F1",
            size=8.5,
            r=0.4,
            g=0.4,
            b=0.4,
        )
        c.y -= 12
    for item in evaluation.concessions_eligible:
        _wrapped(
            c,
            f"May also apply: {item}",
            m + 6,
            105,
            font="F1",
            size=8,
            r=0.3,
            g=0.3,
            b=0.3,
        )
    c.y -= 10

    # Remediation
    if remediations:
        c.ensure_space(50)
        c.draw_text(f"{section}. SUGGESTED CHANGES", m, c.y, font="F2", size=10)
        section += 1
        c.y -= 14
        for idx, rem in enumerate(remediations, start=1):
            c.ensure_space(32)
            c.draw_text(
                f"  {idx}. {rem['parameter']}: {rem['deficit_summary']}",
                m + 6,
                c.y,
                font="F2",
                size=8.5,
                r=0.7,
                g=0.1,
                b=0.1,
            )
            c.y -= 12
            for line_idx, line in enumerate(textwrap.wrap(rem["action"], width=95)):
                c.ensure_space(14)
                prefix = "Action: " if line_idx == 0 else "        "
                c.draw_text(
                    f"     {prefix}{line}", m + 14, c.y, size=8, r=0.2, g=0.2, b=0.2
                )
                c.y -= 11
            c.y -= 4
        c.y -= 8

    # Sources and scope
    c.ensure_space(45)
    c.draw_text(
        f"{section}. RULES USED AND WHAT WAS NOT CHECKED", m, c.y, font="F2", size=10
    )
    c.y -= 14
    for cite in evaluation.rule_citations:
        _wrapped(c, cite, m + 6, 110, font="F1", size=7.5, r=0.2, g=0.2, b=0.2)
    c.y -= 4
    for item in evaluation.not_checked:
        _wrapped(
            c,
            f"Not checked: {item}",
            m + 6,
            110,
            font="F1",
            size=7.5,
            r=0.4,
            g=0.4,
            b=0.4,
        )
    c.y -= 12

    # Advisory note
    c.ensure_space(45)
    c.draw_rect(m, c.y - 30, cw, 30, 0.94, 0.96, 0.98, fill=True)
    c.draw_text(
        "ADVISORY NOTE", m + 10, c.y - 12, font="F2", size=8.5, r=0.1, g=0.2, b=0.4
    )
    note = {
        "pass": "No issues found for the rules this tool checks. The local body decides on the permit.",
        "fail": "Revise the items listed above and check again before applying for a permit.",
        "incomplete": "Add the missing information and check again; the local body decides on the permit.",
    }[status]
    c.draw_text(note, m + 10, c.y - 23, font="F1", size=7.8, r=0.2, g=0.2, b=0.2)
    c.y -= 44

    # Applicant-side sign-off only: the licensee who prepared the plan. No
    # local-body officer block - this report is not issued by the local body.
    c.ensure_space(60)
    c.draw_line(m, c.y, m + 180, c.y, r=0.4, g=0.4, b=0.4, width=0.8)
    c.y -= 12
    c.draw_text("Registered Architect / Supervisor", m + 15, c.y, font="F2", size=8)
    c.y -= 10
    c.draw_text(
        "(Seal & Signature)", m + 45, c.y, font="F1", size=7.5, r=0.5, g=0.5, b=0.5
    )

    return c.to_bytes()
