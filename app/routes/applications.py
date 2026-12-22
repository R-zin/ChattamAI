"""API v2 application workflow: one case per plan, taken stage by stage.

``/api/v2/applications`` creates an application, collects facts and documents,
runs scrutiny (the same engine and graph as ``/api/v2/check/facts``), turns each
failed or unanswerable check into a query, and exports a package once nothing
is outstanding. It is an advisory self-assessment: no stage means approval, and
the local body decides on a permit.
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.applications import workflow
from app.routes.auth import get_db, require_auth
from app.routes.rag_v2 import (
    FACT_SOURCES,
    KSmartExportRequest,
    _check_response,
    _read_upload,
    _run_graph,
    export_ksmart_payload,
)
from app.rules.models import ComplianceEvaluation, PlanFacts
from app.services.application_model import (
    Application,
    ApplicationDocument,
    ApplicationEvent,
    ApplicationQuery,
)

if TYPE_CHECKING:
    from app.services.dbmodel import User

router = APIRouter(prefix="/api/v2/applications", tags=["applications-v2"])
logger = logging.getLogger(__name__)

DOCUMENT_KINDS = ("plan_drawing", "supporting")
SUPPORTING_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg")
MAX_SUPPORTING_SIZE = 25 * 1024 * 1024
_FACT_FIELDS = set(PlanFacts.model_fields)

Actor = Optional["User"]


# --- request models ------------------------------------------------------------
class ApplicationCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    facts: Dict[str, Any] = Field(default_factory=dict)


class FactsPatch(BaseModel):
    """Facts to set (``facts``) or clear (``clear``); sources are ``entered``."""

    facts: Dict[str, Any] = Field(default_factory=dict)
    clear: List[str] = Field(default_factory=list)


class AdvanceRequest(BaseModel):
    manual_entry: bool = False
    acknowledge_open_queries: bool = False


class StageRequest(BaseModel):
    stage: str


class AnswerRequest(BaseModel):
    response: str = Field(..., min_length=1, max_length=2000)
    facts: Dict[str, Any] = Field(default_factory=dict)


# --- helpers -------------------------------------------------------------------
def _scoped(actor: Actor) -> bool:
    # require_auth yields a user only when auth is enforced.
    return actor is not None


def _load(db: Session, application_id: int, actor: Actor) -> Application:
    q = db.query(Application).filter(Application.application_id == application_id)
    if _scoped(actor):
        q = q.filter(Application.user_id == actor.user_id)
    row = q.first()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return row


def _event(
    db: Session, app: Application, type_: str, detail: Dict[str, Any], actor: Actor
) -> None:
    db.add(
        ApplicationEvent(
            application_id=app.application_id,
            type=type_,
            detail=jsonable_encoder(detail),
            actor_id=actor.user_id if actor is not None else None,
        )
    )


def _bad_facts(values: Dict[str, Any]) -> List[str]:
    """Names of facts whose value cannot be right (missing ones are fine here)."""
    try:
        PlanFacts(**values)
    except ValidationError as exc:
        return sorted(
            {
                str(e["loc"][0])
                for e in exc.errors()
                if e.get("loc") and e.get("type") != "missing"
            }
        )
    return []


def _clean_values(values: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in values.items():
        if k in _FACT_FIELDS and v is not None:
            out[k] = v.value if hasattr(v, "value") else v
    return out


def _apply_facts(
    app: Application,
    set_values: Dict[str, Any],
    clear: List[str],
    source: str,
    *,
    keep_entered: bool = False,
) -> List[str]:
    """Merge facts into the application; return the keys that changed.

    ``keep_entered`` stops a drawing read from overwriting a fact the user
    entered by hand. Unknown or invalid values are a 422, never dropped.
    """
    unknown = sorted(k for k in list(set_values) + list(clear) if k not in _FACT_FIELDS)
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"Unknown facts: {', '.join(unknown)}"
        )
    facts = dict(app.facts or {})
    sources = dict(app.fact_sources or {})
    values = _clean_values(set_values)
    if keep_entered:
        values = {k: v for k, v in values.items() if sources.get(k) != "entered"}
    candidate = {**facts, **values}
    for k in clear:
        candidate.pop(k, None)
    bad = _bad_facts(candidate)
    if bad:
        raise HTTPException(
            status_code=422, detail={"message": "Invalid values.", "invalid_facts": bad}
        )
    changed = [
        k for k in set(candidate) | set(facts) if candidate.get(k) != facts.get(k)
    ]
    if not changed:
        return []
    # Validated: store the JSON form (enums as their values).
    stored = {}
    for k, v in candidate.items():
        stored[k] = v
    app.facts = jsonable_encoder(stored)
    for k in changed:
        if k in candidate:
            sources[k] = source
        else:
            sources.pop(k, None)
    app.fact_sources = sources
    app.facts_version = (app.facts_version or 1) + 1
    return sorted(changed)


def _open_count(db: Session, app: Application) -> int:
    return (
        db.query(ApplicationQuery)
        .filter(
            ApplicationQuery.application_id == app.application_id,
            ApplicationQuery.status.in_(workflow.OPEN_QUERY_STATUSES),
        )
        .count()
    )


def _query_out(q: ApplicationQuery) -> Dict[str, Any]:
    return {
        "id": q.id,
        "check_id": q.check_id,
        "kind": q.kind,
        "parameter": q.parameter,
        "rule_reference": q.rule_reference,
        "message": q.message,
        "missing_facts": q.missing_facts or [],
        "status": q.status,
        "response": q.response,
        "opened_in_run": q.opened_in_run,
        "resolved_in_run": q.resolved_in_run,
    }


def _summary(app: Application, open_queries: int) -> Dict[str, Any]:
    stale = app.scrutinised_version is not None and (
        app.scrutinised_version != app.facts_version
    )
    return {
        "application_id": app.application_id,
        "title": app.title,
        "stage": app.stage,
        "stages": list(workflow.STAGES),
        "latest_status": app.latest_status,
        "open_queries": open_queries,
        "scrutiny_runs": app.scrutiny_runs,
        "scrutiny_stale": stale,
        "latest_report_id": app.latest_report_id,
        "created_at": app.created_at,
        "updated_at": app.updated_at,
    }


def _detail(db: Session, app: Application) -> Dict[str, Any]:
    docs = (
        db.query(ApplicationDocument)
        .filter(ApplicationDocument.application_id == app.application_id)
        .order_by(ApplicationDocument.id)
        .all()
    )
    queries = (
        db.query(ApplicationQuery)
        .filter(ApplicationQuery.application_id == app.application_id)
        .order_by(ApplicationQuery.id)
        .all()
    )
    events = (
        db.query(ApplicationEvent)
        .filter(ApplicationEvent.application_id == app.application_id)
        .order_by(ApplicationEvent.id)
        .all()
    )
    out = _summary(app, sum(q.status in workflow.OPEN_QUERY_STATUSES for q in queries))
    out.update(
        {
            "facts": app.facts or {},
            "fact_sources": app.fact_sources or {},
            "missing_required_facts": workflow.missing(
                app.facts or {}, workflow.REQUIRED_FACTS
            ),
            "manual_entry": bool(app.manual_entry),
            "latest_result": app.latest_result,
            "documents": [
                {
                    "id": d.id,
                    "kind": d.kind,
                    "filename": d.filename,
                    "size_bytes": d.size_bytes,
                    "sha256": d.sha256,
                    "extracted": d.extracted,
                    "created_at": d.created_at,
                }
                for d in docs
            ],
            "queries": [_query_out(q) for q in queries],
            "events": [
                {
                    "id": e.id,
                    "type": e.type,
                    "detail": e.detail,
                    "created_at": e.created_at,
                }
                for e in events
            ],
        }
    )
    return out


def _commit(db: Session, app: Application) -> Dict[str, Any]:
    db.commit()
    db.refresh(app)
    return _detail(db, app)


# --- routes --------------------------------------------------------------------
@router.post("", status_code=201)
def create_application(
    req: ApplicationCreate,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    app = Application(
        title=req.title.strip(),
        stage="start",
        facts={},
        fact_sources={},
        user_id=actor.user_id if actor is not None else None,
    )
    if not app.title:
        raise HTTPException(status_code=422, detail="A title is required.")
    _apply_facts(app, req.facts, [], "entered")
    db.add(app)
    db.flush()
    _event(db, app, "created", {"title": app.title}, actor)
    return _commit(db, app)


@router.get("")
def list_applications(
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> List[Dict[str, Any]]:
    q = db.query(Application)
    if _scoped(actor):
        q = q.filter(Application.user_id == actor.user_id)
    rows = (
        q.order_by(Application.application_id.desc())
        .offset(max(0, offset))
        .limit(max(1, min(100, limit)))
        .all()
    )
    return [_summary(a, _open_count(db, a)) for a in rows]


@router.get("/{application_id}")
def get_application(
    application_id: int,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    return _detail(db, _load(db, application_id, actor))


@router.patch("/{application_id}/facts")
def patch_facts(
    application_id: int,
    req: FactsPatch,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    app = _load(db, application_id, actor)
    changed = _apply_facts(app, req.facts, req.clear, "entered")
    if changed:
        _event(db, app, "facts_changed", {"facts": changed}, actor)
    return _commit(db, app)


@router.post("/{application_id}/documents", status_code=201)
async def upload_document(
    application_id: int,
    kind: str = Form("supporting"),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    """Add a document. A plan drawing is also read for the facts it states."""
    app = _load(db, application_id, actor)
    if kind not in DOCUMENT_KINDS:
        raise HTTPException(
            status_code=422, detail=f"kind must be one of {', '.join(DOCUMENT_KINDS)}."
        )
    filename = (file.filename or "document").strip()[:200]
    extracted = None
    if kind == "plan_drawing":
        tmp = await _read_upload(file)
        try:
            content = tmp.read_bytes()
            from app.pdf_intel.normalizer import read_plan_values_from_pdf

            values, sources = await run_in_threadpool(read_plan_values_from_pdf, tmp)
        finally:
            tmp.unlink(missing_ok=True)
        values = _clean_values(values)
        bad = _bad_facts(values)
        for k in bad:  # a misread is dropped, never corrected
            values.pop(k, None)
        sources = {
            k: (v if v in FACT_SOURCES else "area statement")
            for k, v in sources.items()
            if k in values
        }
        extracted = {"values": jsonable_encoder(values), "sources": sources}
        before = dict(app.fact_sources or {})
        changed = _apply_facts(app, values, [], "area statement", keep_entered=True)
        merged = dict(app.fact_sources or {})
        for k in changed:  # keep the drawing's own source label
            merged[k] = sources.get(k) or "area statement"
        app.fact_sources = merged
        if before != merged or changed:
            _event(db, app, "facts_read", {"facts": changed}, actor)
    else:
        if not filename.lower().endswith(SUPPORTING_SUFFIXES):
            raise HTTPException(
                status_code=400, detail="Upload a PDF, PNG or JPG document."
            )
        content = await file.read(MAX_SUPPORTING_SIZE + 1)
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(content) > MAX_SUPPORTING_SIZE:
            raise HTTPException(status_code=413, detail="File too large (25 MB max).")
    doc = ApplicationDocument(
        application_id=app.application_id,
        kind=kind,
        filename=filename,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        extracted=extracted,
    )
    db.add(doc)
    _event(db, app, "document_added", {"kind": kind, "filename": filename}, actor)
    return _commit(db, app)


@router.post("/{application_id}/advance")
def advance(
    application_id: int,
    req: AdvanceRequest,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    app = _load(db, application_id, actor)
    has_drawing = (
        db.query(ApplicationDocument)
        .filter(
            ApplicationDocument.application_id == app.application_id,
            ApplicationDocument.kind == "plan_drawing",
        )
        .count()
        > 0
    )
    manual = bool(app.manual_entry or req.manual_entry)
    try:
        target = workflow.check_advance(
            stage=app.stage,
            facts=app.facts or {},
            has_plan_drawing=has_drawing,
            manual_entry=manual,
            scrutinised_version=app.scrutinised_version,
            facts_version=app.facts_version,
            open_queries=_open_count(db, app),
            acknowledge_open_queries=req.acknowledge_open_queries,
        )
    except workflow.WorkflowError as exc:
        raise HTTPException(
            status_code=409, detail={"message": exc.message, "code": exc.code}
        )
    previous = app.stage
    if previous == "documents" and not has_drawing:
        app.manual_entry = True
    if previous == "queries":
        app.acknowledged_open_queries = bool(
            _open_count(db, app) and req.acknowledge_open_queries
        )
    app.stage = target
    _event(
        db,
        app,
        "stage_changed",
        {
            "from": previous,
            "to": target,
            "acknowledged_open_queries": app.acknowledged_open_queries
            if target == "ready_to_submit"
            else False,
        },
        actor,
    )
    return _commit(db, app)


@router.post("/{application_id}/stage")
def go_back(
    application_id: int,
    req: StageRequest,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    """Return to an earlier stage (to fix facts or add a document)."""
    app = _load(db, application_id, actor)
    if not workflow.can_go_back(app.stage, req.stage):
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Only an earlier stage can be chosen.",
                "code": "forward",
            },
        )
    previous = app.stage
    app.stage = req.stage
    app.acknowledged_open_queries = False
    _event(db, app, "stage_changed", {"from": previous, "to": req.stage}, actor)
    return _commit(db, app)


@router.post("/{application_id}/scrutinise")
async def scrutinise(
    application_id: int,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    """Run the checks on the current facts and update the queries."""
    app = _load(db, application_id, actor)
    if workflow.stage_index(app.stage) < workflow.stage_index("scrutiny"):
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Review the facts and move to scrutiny first.",
                "code": "too_early",
            },
        )
    absent = workflow.missing(app.facts or {}, workflow.REQUIRED_FACTS)
    if absent:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Facts still not stated: " + ", ".join(absent) + ".",
                "missing_facts": absent,
            },
        )
    facts = PlanFacts(**(app.facts or {}))
    sources = {
        k: v
        for k, v in (app.fact_sources or {}).items()
        if k in (app.facts or {}) and v in FACT_SOURCES
    }
    result = await _run_graph({"plan_facts": facts, "fact_sources": sources})
    shaped = _check_response(
        result,
        plan_text=f"Application {app.application_id}: {app.title}",
        source="application_v2",
        actor=actor,
    )
    evaluation = jsonable_encoder(shaped["evaluation"])
    run = (app.scrutiny_runs or 0) + 1
    rows = (
        db.query(ApplicationQuery)
        .filter(ApplicationQuery.application_id == app.application_id)
        .all()
    )
    by_check = {q.check_id: q for q in rows}
    upserts, opened, resolved, reopened = workflow.reconcile(
        {cid: {"status": q.status} for cid, q in by_check.items()},
        workflow.queries_from_checks(evaluation.get("checks") or []),
        run,
    )
    for u in upserts:
        row = by_check.get(u["check_id"])
        if row is None:
            db.add(ApplicationQuery(application_id=app.application_id, **u))
            continue
        for k, v in u.items():
            setattr(row, k, v)
    for cid in resolved:
        row = by_check[cid]
        row.status = "resolved"
        row.resolved_in_run = run
    app.scrutiny_runs = run
    app.scrutinised_version = app.facts_version
    app.latest_status = shaped["status"]
    app.latest_report_id = shaped.get("report_id")
    app.latest_result = {
        "status": shaped["status"],
        "verdict": shaped["verdict"],
        "executive_summary": shaped["executive_summary"],
        "evaluation": evaluation,
        "remediations": jsonable_encoder(shaped.get("remediations")),
    }
    app.acknowledged_open_queries = False
    previous = app.stage
    app.stage = "queries"
    _event(
        db,
        app,
        "scrutiny_run",
        {
            "run": run,
            "status": shaped["status"],
            "opened": opened,
            "reopened": reopened,
            "resolved": resolved,
            "report_id": shaped.get("report_id"),
            "from_stage": previous,
        },
        actor,
    )
    return _commit(db, app)


@router.post("/{application_id}/queries/{query_id}/answer")
def answer_query(
    application_id: int,
    query_id: int,
    req: AnswerRequest,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    """Record a response (optionally with corrected facts); scrutinise again to close it."""
    app = _load(db, application_id, actor)
    q = (
        db.query(ApplicationQuery)
        .filter(
            ApplicationQuery.id == query_id,
            ApplicationQuery.application_id == app.application_id,
        )
        .first()
    )
    if q is None:
        raise HTTPException(status_code=404, detail="Query not found")
    if q.status == "resolved":
        raise HTTPException(
            status_code=409,
            detail={"message": "This query is already resolved.", "code": "resolved"},
        )
    changed = _apply_facts(app, req.facts, [], "entered")
    q.response = req.response.strip()
    q.status = "answered"
    _event(
        db,
        app,
        "query_answered",
        {"query_id": q.id, "check_id": q.check_id, "facts": changed},
        actor,
    )
    return _commit(db, app)


@router.get("/{application_id}/export")
def export_package(
    application_id: int,
    db: Session = Depends(get_db),
    actor: Actor = Depends(require_auth),
) -> Dict[str, Any]:
    """Self-assessment package for filing with the local body (not an approval)."""
    app = _load(db, application_id, actor)
    if app.stage != "ready_to_submit" or app.scrutinised_version != app.facts_version:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "The application is not ready to submit.",
                "code": "not_ready",
            },
        )
    payload = export_ksmart_payload(
        KSmartExportRequest(
            facts=PlanFacts(**(app.facts or {})),
            evaluation=ComplianceEvaluation(**app.latest_result["evaluation"]),
            remediations=(app.latest_result or {}).get("remediations"),
        )
    )
    queries = (
        db.query(ApplicationQuery)
        .filter(ApplicationQuery.application_id == app.application_id)
        .all()
    )
    docs = (
        db.query(ApplicationDocument)
        .filter(ApplicationDocument.application_id == app.application_id)
        .all()
    )
    payload["application"] = {
        "application_id": app.application_id,
        "title": app.title,
        "stage": app.stage,
        "scrutiny_runs": app.scrutiny_runs,
        "latest_status": app.latest_status,
        "acknowledged_open_queries": bool(app.acknowledged_open_queries),
        "outstanding_queries": [
            _query_out(q) for q in queries if q.status in workflow.OPEN_QUERY_STATUSES
        ],
        "fact_sources": app.fact_sources or {},
        "documents": [
            {"kind": d.kind, "filename": d.filename, "sha256": d.sha256} for d in docs
        ],
    }
    return jsonable_encoder(payload)
