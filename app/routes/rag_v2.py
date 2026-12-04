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
    jurisdiction: Jurisdiction = Field(default=Jurisdiction.PANCHAYAT)
    occupancy: OccupancyGroup = Field(default=OccupancyGroup.A1_RESIDENTIAL)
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


@router.post("/check/pdf")
async def check_architectural_pdf(
    file: UploadFile = File(...),
    actor: Optional["User"] = Depends(require_auth),
) -> Dict[str, Any]:
    """Upload an architectural drawing PDF for automated compliance auditing.

    Extracts Area Statement schedule, title block metadata, runs deterministic
    symbolic rules, critiques statutory concessions, and provides remediations.
    """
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
        tmp_path = Path(tmp.name)

    try:
        graph = get_multi_agent_graph()
        result = await graph.ainvoke({"pdf_path": str(tmp_path)})

        facts: PlanFacts = result["plan_facts"]
        critic = result["critic_result"]
        evaluation_dict = dict(result.get("symbolic_result", {}))
        status = evaluation_dict.get("status") or (
            "pass" if critic["is_compliant"] else "fail"
        )
        evaluation_dict["violations"] = critic["active_violations"]
        evaluation_dict["applied_concessions"] = critic["applied_concessions"]
        evaluation_dict["concessions_eligible"] = critic["eligible_concessions"]

        persist_payload = {
            "summary": result["executive_summary"],
            "extracted_facts": [
                f"{k}: {v}"
                for k, v in facts.model_dump().items()
                if not k.startswith("bounding_box")
            ],
            "violations": critic["active_violations"],
            "retrieved_rules": [
                {"rule_id": c, "source": "KBR 2019", "excerpt": c, "score": 1.0}
                for c in evaluation_dict.get("rule_citations", [])
            ],
            "verification": result.get("verification"),
        }
        _persist_report(
            plan_text=f"Uploaded PDF: {file.filename or 'drawing.pdf'}",
            source="pdf_v2",
            result=persist_payload,
            user_id=actor.user_id if actor is not None else None,
        )

        return {
            "is_compliant": status == "pass",
            "status": status,
            "verdict": VERDICTS[status],
            "executive_summary": result["executive_summary"],
            "plan_facts": facts.model_dump(),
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
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


@router.post("/check/pdf/export-report")
async def check_pdf_and_export_report(
    file: UploadFile = File(...),
    actor: Optional["User"] = Depends(require_auth),
) -> Response:
    """Upload a PDF plan and download the advisory self-assessment report (not an LSGD document)."""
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
        tmp_path = Path(tmp.name)

    try:
        graph = get_multi_agent_graph()
        result = await graph.ainvoke({"pdf_path": str(tmp_path)})
        facts: PlanFacts = result["plan_facts"]
        evaluation = ComplianceEvaluation(**result["symbolic_result"])

        pdf_bytes = generate_compliance_pdf_report_v2(
            facts=facts,
            evaluation=evaluation,
            remediations=result.get("remediations"),
            document_title=file.filename,
        )

        safe_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", Path(file.filename).stem) or "plan"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="KBR_self_assessment_{safe_stem}.pdf"',
                "Content-Type": "application/pdf",
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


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
