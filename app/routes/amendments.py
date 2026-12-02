"""Admin endpoints for the official KBR amendment sync."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.amendments import service
from app.config import get_settings
from app.rag.system import RAGSystem
from app.routes.auth import get_db, require_admin, require_auth
from app.routes.rag import get_rag
from app.services.amendment_model import AmendmentDocument

if TYPE_CHECKING:
    from app.services.dbmodel import User

# Reading the list is open to any signed-in user; checking sources and
# approving/rejecting documents changes the rule corpus, so it is admin-only.
router = APIRouter(prefix="/api/amendments", tags=["amendments"])


class DecisionRequest(BaseModel):
    note: Optional[str] = None


def _out(doc: AmendmentDocument) -> Dict[str, Any]:
    return {
        "id": doc.id,
        "url": doc.url,
        "filename": doc.filename,
        "rulebook": doc.rulebook,
        "title": doc.title,
        "go_number": doc.go_number,
        "notification_date": doc.notification_date,
        "supersedes": doc.supersedes or [],
        "size_bytes": doc.size_bytes,
        "status": doc.status,
        "discovered_at": doc.discovered_at.isoformat() if doc.discovered_at else None,
        "reviewed_at": doc.reviewed_at.isoformat() if doc.reviewed_at else None,
        "reviewed_by": doc.reviewed_by,
        "note": doc.note,
    }


@router.get("", dependencies=[Depends(require_auth)])
def list_amendments(db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    rows = db.query(AmendmentDocument).order_by(AmendmentDocument.id.desc()).all()
    return [_out(r) for r in rows]


@router.get("/status", dependencies=[Depends(require_auth)])
def sync_status() -> Dict[str, Any]:
    s = get_settings()
    return {
        "enabled": s.amendment_sync_enabled,
        "interval_hours": s.amendment_check_interval_hours,
        "last_check": service.last_check(),
    }


@router.post("/check", dependencies=[Depends(require_admin)])
def check_now(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Fetch official sources now and stage anything new for review."""
    return service.run_check_and_record(db)


def _reviewer(actor: Optional["User"]) -> Optional[str]:
    return getattr(actor, "user_id", None)


@router.post("/{doc_id}/approve")
def approve_amendment(
    doc_id: int,
    body: DecisionRequest = DecisionRequest(),
    db: Session = Depends(get_db),
    rag: RAGSystem = Depends(get_rag),
    actor: Optional["User"] = Depends(require_admin),
) -> Dict[str, Any]:
    if not rag.embeddings_ready:
        raise HTTPException(status_code=503, detail="Embeddings are not configured.")
    try:
        doc = service.approve(
            db,
            doc_id,
            _reviewer(actor),
            ingest=lambda rebuild: rag.ingest(rebuild=rebuild),
            note=body.note,
        )
    except service.AmendmentError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return _out(doc)


@router.post("/{doc_id}/reject")
def reject_amendment(
    doc_id: int,
    body: DecisionRequest = DecisionRequest(),
    db: Session = Depends(get_db),
    actor: Optional["User"] = Depends(require_admin),
) -> Dict[str, Any]:
    try:
        doc = service.reject(db, doc_id, _reviewer(actor), body.note)
    except service.AmendmentError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return _out(doc)
