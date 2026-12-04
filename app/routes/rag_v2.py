"""API v2 routes: Deterministic compliance evaluation and statutory table queries."""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from app.services.dbmodel import User

from app.pdf_intel.normalizer import MissingPlanFacts
from app.rag.multi_agent_graph import get_multi_agent_graph
from app.routes.auth import require_auth
from app.routes.rag import _persist_report
from app.rules.evaluator import evaluate_plan_facts
from app.rules.models import (
    ComplianceEvaluation,
    Jurisdiction,
    OccupancyGroup,
    OccupancySubtype,
    PlanFacts,
)
from app.rules.rulebook import load_rule_data, rulebook_for
from app.services.pdf_report_v2 import generate_compliance_pdf_report_v2

router = APIRouter(prefix="/api/v2", tags=["symbolic-compliance-v2"])
logger = logging.getLogger(__name__)

MAX_UPLOAD_SIZE = 25 * 1024 * 1024  # 25 MiB safety cap

# Engine status -> short verdict shown to users. Never "compliant"/"approved":
# the checks are an advisory self-assessment of the rules modelled.
VERDICTS = {
    "pass": "No issues found",
    "fail": "Issues found",
    "incomplete": "Incomplete: more information needed",
}


class SetbackLookupRequest(BaseModel):
    jurisdiction: Jurisdiction
    occupancy: OccupancyGroup
    occupancy_subtype: Optional[OccupancySubtype] = None
    building_height_m: float = Field(..., gt=0)
    built_up_area_sqm: float = Field(..., gt=0)
    plot_area_sqm: float = Field(..., gt=0)


@router.post(
    "/evaluate",
    response_model=ComplianceEvaluation,
    dependencies=[Depends(require_auth)],
)
def evaluate_compliance(facts: PlanFacts) -> ComplianceEvaluation:
    """Run the deterministic checks (coverage, FSI, setbacks, parking) on plan facts.

    Nothing is saved: the workbench calls this on every what-if change, so
    persisting each call filled Reports with near-identical rows. Saved reports
    come from the check endpoints.
    """
    return evaluate_plan_facts(facts)


@router.post("/rules/setbacks-lookup")
def lookup_setbacks(req: SetbackLookupRequest) -> Dict[str, Any]:
    """Minimum and average yards from Table 4 (Rule 26) for the given building."""
    rb = rulebook_for(req.jurisdiction)
    row = rb.yard_row(
        req.occupancy, req.occupancy_subtype, req.built_up_area_sqm, req.plot_area_sqm
    )
    if row is None:
        raise HTTPException(
            status_code=422,
            detail="Table 4 has no row for this occupancy and built-up area.",
        )
    from app.rules.evaluator import _required_yard

    inc = rb.height_increment
    yards = {}
    for name, values in (("front", row.front), ("rear", row.rear), ("side", row.side)):
        minimum, average = _required_yard(values, req.building_height_m, inc)
        yards[name] = {"minimum_m": minimum, "average_m": average}
    return {
        "rules_version": rb.version,
        "table_4_row": row.sl_no,
        "row_label": row.label,
        "required_yards": yards,
        "citation": rb.cite(rb.yards_source()),
    }


@router.get("/rules/tables")
def get_rule_tables() -> Dict[str, Any]:
    """The sourced KPBR / KMBR rule values the engine uses (app/rules/data)."""
    return load_rule_data()


# Where a fact came from (app/pdf_intel/normalizer.py); anything else is dropped.
FACT_SOURCES = {
    "area statement",
    "OCR",
    "title block",
    "title block keyword",
    "vision model",
    "entered",
}


class FactsCheckRequest(BaseModel):
    """Plan facts the user reviewed or entered (blank = not stated)."""

    facts: PlanFacts
    fact_sources: Dict[str, str] = Field(default_factory=dict)
    document_name: Optional[str] = Field(default=None, max_length=200)


def _clean_sources(
    sources: Optional[Dict[str, str]], facts: PlanFacts
) -> Dict[str, str]:
    stated = {k for k, v in facts.model_dump().items() if v is not None}
    return {
        k: v for k, v in (sources or {}).items() if k in stated and v in FACT_SOURCES
    }


def _missing_facts_error(exc: MissingPlanFacts) -> HTTPException:
    """422 naming the facts to enter, with what the drawing did state."""
    return HTTPException(
        status_code=422,
        detail={
            "message": str(exc),
            "missing_facts": exc.missing,
            "extracted": exc.extracted,
            "fact_sources": exc.sources,
        },
    )


def _fact_lines(facts: PlanFacts, sources: Dict[str, str]) -> List[str]:
    lines = []
    for key, value in facts.model_dump(mode="json").items():
        if value is None or key.startswith("bounding_box") or key == "source_pdf_page":
            continue
        source = sources.get(key)
        lines.append(f"{key}: {value}" + (f" ({source})" if source else ""))
    return lines


async def _read_upload(file: UploadFile) -> Path:
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=400, detail="Uploaded file must be a PDF document."
        )
    content = await file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Uploaded PDF is empty.")
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(
            status_code=413,
            detail="File too large. Maximum upload size is 25 MB.",
        )
    if not content.lstrip().startswith(b"%PDF"):
        raise HTTPException(
            status_code=400,
            detail="Corrupted or invalid PDF document (missing %PDF magic header).",
        )
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(content)
        return Path(tmp.name)


async def _run_graph(state: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return await get_multi_agent_graph().ainvoke(state)
    except MissingPlanFacts as exc:
        raise _missing_facts_error(exc)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _check_response(
    result: Dict[str, Any], plan_text: str, source: str, actor: Optional["User"]
) -> Dict[str, Any]:
    """Shape a graph result for the client and save it as a report."""
    facts: PlanFacts = result["plan_facts"]
    sources = dict(result.get("fact_sources") or {})
    critic = result["critic_result"]
    evaluation_dict = dict(result.get("symbolic_result", {}))
    status = evaluation_dict.get("status") or (
        "pass" if critic["is_compliant"] else "fail"
    )
    evaluation_dict["violations"] = critic["active_violations"]
    evaluation_dict["applied_concessions"] = critic["applied_concessions"]
    evaluation_dict["concessions_eligible"] = critic["eligible_concessions"]

    persist_payload = {
        "status": status,
        "summary": result["executive_summary"],
        "extracted_facts": _fact_lines(facts, sources),
        "violations": critic["active_violations"],
        "retrieved_rules": [
            {"rule_id": c, "source": "KBR 2019", "excerpt": c, "score": 1.0}
            for c in evaluation_dict.get("rule_citations", [])
        ],
        "verification": result.get("verification"),
    }
    _persist_report(
        plan_text=plan_text,
        source=source,
        result=persist_payload,
        user_id=actor.user_id if actor is not None else None,
    )
    return {
        "is_compliant": status == "pass",
        "status": status,
        "verdict": VERDICTS[status],
        "executive_summary": result["executive_summary"],
        "plan_facts": facts.model_dump(mode="json"),
        "fact_sources": sources,
        "evaluation": evaluation_dict,
        "violations": critic["active_violations"],
        "exonerated_violations": critic["exonerated_violations"],
        "applied_concessions": critic["applied_concessions"],
        "eligible_concessions": critic["eligible_concessions"],
        "remediations": result["remediations"],
        "verification": result.get("verification"),
        "telemetry": result.get("telemetry", {}),
        "report_id": persist_payload.get("report_id"),
    }


@router.post("/check/pdf")
async def check_architectural_pdf(
    file: UploadFile = File(...),
    actor: Optional["User"] = Depends(require_auth),
) -> Dict[str, Any]:
    """Check an architectural drawing PDF (saved as a report).

    Only facts the drawing states are used. When it does not state the
    jurisdiction, occupancy, plot area or built-up area, the response is 422
    with ``detail.missing_facts`` and what was read (``detail.extracted``), so
    the user can enter them and call ``/check/facts``.
    """
    tmp_path = await _read_upload(file)
    try:
        result = await _run_graph({"pdf_path": str(tmp_path)})
    finally:
        tmp_path.unlink(missing_ok=True)
    return _check_response(
        result,
        plan_text=f"Uploaded PDF: {file.filename or 'drawing.pdf'}",
        source="pdf_v2",
        actor=actor,
    )


@router.post("/check/facts")
async def check_reviewed_facts(
    req: FactsCheckRequest,
    actor: Optional["User"] = Depends(require_auth),
) -> Dict[str, Any]:
    """Re-run the checks on facts the user reviewed or entered (saved as a report).

    Facts the user typed are sent with source ``entered``; reports show it.
    """
    sources = _clean_sources(req.fact_sources, req.facts)
    result = await _run_graph({"plan_facts": req.facts, "fact_sources": sources})
    name = req.document_name or "facts entered by hand"
    return _check_response(
        result,
        plan_text=f"Reviewed facts: {name}",
        source="facts_v2",
        actor=actor,
    )


def _pdf_response(result: Dict[str, Any], document_name: Optional[str]) -> Response:
    facts: PlanFacts = result["plan_facts"]
    evaluation = ComplianceEvaluation(**result["symbolic_result"])
    pdf_bytes = generate_compliance_pdf_report_v2(
        facts=facts,
        evaluation=evaluation,
        remediations=result.get("remediations"),
        document_title=document_name or "Plan facts entered by hand",
        fact_sources=result.get("fact_sources") or {},
    )
    stem = Path(document_name or "plan").stem
    safe_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", stem) or "plan"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="KBR_self_assessment_{safe_stem}.pdf"',
            "Content-Type": "application/pdf",
        },
    )


@router.post("/check/pdf/export-report")
async def check_pdf_and_export_report(
    file: UploadFile = File(...),
    actor: Optional["User"] = Depends(require_auth),
) -> Response:
    """Upload a PDF plan and download the advisory self-assessment report (not an LSGD document)."""
    tmp_path = await _read_upload(file)
    try:
        result = await _run_graph({"pdf_path": str(tmp_path)})
    finally:
        tmp_path.unlink(missing_ok=True)
    return _pdf_response(result, file.filename)


@router.post("/reports/pdf")
async def export_report_from_facts(
    req: FactsCheckRequest,
    actor: Optional["User"] = Depends(require_auth),
) -> Response:
    """Advisory self-assessment PDF for reviewed facts (lists each fact's source)."""
    sources = _clean_sources(req.fact_sources, req.facts)
    result = await _run_graph({"plan_facts": req.facts, "fact_sources": sources})
    return _pdf_response(result, req.document_name)


class KSmartExportRequest(BaseModel):
    facts: PlanFacts
    evaluation: ComplianceEvaluation
    remediations: Optional[List[Dict[str, Any]]] = None


@router.post("/reports/ksmart")
def export_ksmart_payload(
    req: KSmartExportRequest,
    actor: Optional["User"] = Depends(require_auth),
) -> Dict[str, Any]:
    """Structured JSON export of the self-assessment.

    Not an official K-SMART / Sanketham schema and not an approval: a passing
    self-check is reported as ``NO_ISSUES_FOUND``; the local body decides.
    """
    f = req.facts
    ev = req.evaluation
    return {
        "ksmart_metadata": {
            "version": "1.0",
            "statutory_rules": "KPBR_2019"
            if f.jurisdiction == Jurisdiction.PANCHAYAT
            else "KMBR_2019",
            "jurisdiction_type": f.jurisdiction.value.upper(),
            "occupancy_classification": f"GROUP_{f.occupancy.value}",
            "advisory": True,
            "disclaimer": (
                "Automated self-assessment for the checks listed. Not a permit, "
                "approval or certificate; the local body decides on the application."
            ),
        },
        "compliance_summary": {
            "overall_status": {
                "pass": "NO_ISSUES_FOUND",
                "fail": "REVISION_REQUIRED",
                "incomplete": "INCOMPLETE",
            }[ev.status or ("pass" if ev.is_compliant else "fail")],
            "checks_needing_input": [
                c.id for c in ev.checks if c.status == "needs_input"
            ],
            "missing_facts": ev.missing_facts,
            "rules_version": ev.rules_version,
            "total_violations_count": len(ev.violations),
            "ground_coverage_percent": ev.coverage_percent,
            "max_permissible_coverage_percent": ev.max_coverage_percent,
            "achieved_far": ev.fsi_actual,
            "max_permissible_far": ev.max_fsi_permitted,
            "parking_slots_required": ev.parking_required,
            "parking_slots_provided": ev.parking_slots_provided,
        },
        "violations_ledger": [
            {
                "rule_code": v.rule_reference,
                "parameter_name": v.parameter,
                "severity_level": v.severity.upper(),
                "actual_value": v.actual_value,
                "statutory_value": v.required_value,
                "deficit": v.deficit,
                "unit": v.unit,
                "legal_description": v.description,
            }
            for v in ev.violations
        ],
        "statutory_concessions": {
            "eligible_concessions": ev.concessions_eligible,
            "applied_concessions": ev.applied_concessions,
        },
        "remediation_actions": req.remediations or [],
    }
