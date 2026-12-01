"""Check official sources, stage new documents, and apply admin decisions."""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from app.amendments.fetcher import FetchError, fetch_pdf
from app.amendments.parser import parse_notification_pdf
from app.amendments.sources import candidate_urls
from app.config import get_settings
from app.services.amendment_model import (
    STATUS_APPROVED,
    STATUS_PENDING,
    STATUS_PRESENT,
    STATUS_REJECTED,
    STATUS_SUPERSEDED,
    AmendmentDocument,
)

logger = logging.getLogger(__name__)

STAGING_DIRNAME = "_staging"
_check_lock = threading.Lock()

# In-memory result of the latest check (per replica); the DB holds the documents.
_last_check: Dict[str, Any] = {"at": None, "ok": None, "summary": None, "error": None}


class AmendmentError(Exception):
    """An approve/reject request cannot be applied (maps to an HTTP error)."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def last_check() -> Dict[str, Any]:
    return dict(_last_check)


def _safe_filename(url: str) -> str:
    name = Path(urlparse(url).path).name or "document.pdf"
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return name if name.lower().endswith(".pdf") else name + ".pdf"


def _staging_dir() -> Path:
    path = get_settings().kbr_data_dir / STAGING_DIRNAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def _staged_path(doc: AmendmentDocument) -> Path:
    return _staging_dir() / f"{doc.sha256}.pdf"


def _corpus_hashes() -> Dict[str, str]:
    """SHA-256 -> filename of every PDF already in the KBR corpus."""
    out: Dict[str, str] = {}
    data_dir = get_settings().kbr_data_dir
    if not data_dir.is_dir():
        return out
    for p in data_dir.iterdir():
        if p.is_file() and p.suffix.lower() == ".pdf":
            out[hashlib.sha256(p.read_bytes()).hexdigest()] = p.name
    return out


def check_for_updates(
    db: Session, client: Optional[httpx.Client] = None
) -> Dict[str, Any]:
    """Fetch every candidate source; stage new or changed documents.

    Never indexes anything: new versions land as ``pending_review`` (or
    ``already_present`` when byte-identical to a corpus file). One failing
    source does not stop the others. Returns a summary dict.
    """
    if not _check_lock.acquire(blocking=False):
        return {"skipped": "a check is already running"}
    summary: Dict[str, Any] = {"checked": 0, "new": [], "unchanged": 0, "errors": []}
    try:
        corpus = _corpus_hashes()
        for cand in candidate_urls():
            summary["checked"] += 1
            known = (
                db.query(AmendmentDocument)
                .filter(AmendmentDocument.url == cand.url)
                .order_by(AmendmentDocument.id.desc())
                .first()
            )
            try:
                fetched = fetch_pdf(
                    cand.url,
                    etag=known.etag if known else None,
                    last_modified=known.last_modified if known else None,
                    client=client,
                )
            except FetchError as exc:
                logger.warning("Amendment source failed: %s", exc)
                summary["errors"].append({"url": cand.url, "error": str(exc)})
                continue
            if fetched is None:
                if cand.required and known is None:
                    logger.info("Amendment source not found: %s", cand.url)
                summary["unchanged"] += 1
                continue
            exists = (
                db.query(AmendmentDocument)
                .filter(
                    AmendmentDocument.url == cand.url,
                    AmendmentDocument.sha256 == fetched.sha256,
                )
                .first()
            )
            if exists is not None:
                exists.etag = fetched.etag or exists.etag
                exists.last_modified = fetched.last_modified or exists.last_modified
                db.commit()
                summary["unchanged"] += 1
                continue

            meta = parse_notification_pdf(fetched.content)
            doc = AmendmentDocument(
                url=cand.url,
                sha256=fetched.sha256,
                filename=_safe_filename(cand.url),
                rulebook=meta.rulebook,
                title=meta.title,
                go_number=meta.go_number,
                notification_date=meta.notification_date,
                supersedes=meta.supersedes or None,
                size_bytes=len(fetched.content),
                etag=fetched.etag,
                last_modified=fetched.last_modified,
                status=STATUS_PENDING,
            )
            if fetched.sha256 in corpus:
                doc.status = STATUS_PRESENT
                doc.note = f"Identical to corpus file {corpus[fetched.sha256]}."
            else:
                _staged_path(doc).write_bytes(fetched.content)
            db.add(doc)
            db.commit()
            if doc.status == STATUS_PENDING:
                summary["new"].append(
                    {"id": doc.id, "filename": doc.filename, "title": doc.title}
                )
        return summary
    finally:
        _check_lock.release()


def run_check_and_record(db: Session) -> Dict[str, Any]:
    """:func:`check_for_updates` plus remembering the outcome for ``/status``."""
    try:
        summary = check_for_updates(db)
        _last_check.update(
            at=datetime.now(timezone.utc).isoformat(),
            ok=not summary.get("errors"),
            summary=summary,
            error=None,
        )
        return summary
    except Exception as exc:  # noqa: BLE001 - recorded, then re-raised
        _last_check.update(
            at=datetime.now(timezone.utc).isoformat(), ok=False, error=str(exc)
        )
        raise


def _get(db: Session, doc_id: int) -> AmendmentDocument:
    doc = db.get(AmendmentDocument, doc_id)
    if doc is None:
        raise AmendmentError("Amendment document not found.", 404)
    return doc


def reject(
    db: Session, doc_id: int, reviewer: Optional[str], note: Optional[str] = None
) -> AmendmentDocument:
    doc = _get(db, doc_id)
    if doc.status != STATUS_PENDING:
        raise AmendmentError(
            f"Only pending documents can be rejected ({doc.status}).", 409
        )
    doc.status = STATUS_REJECTED
    doc.reviewed_at = datetime.now(timezone.utc)
    doc.reviewed_by = reviewer
    doc.note = note or doc.note
    _staged_path(doc).unlink(missing_ok=True)
    db.commit()
    return doc


def approve(
    db: Session,
    doc_id: int,
    reviewer: Optional[str],
    ingest: Callable[[bool], Any],
    note: Optional[str] = None,
) -> AmendmentDocument:
    """Move a staged PDF into the corpus and index it.

    ``ingest(rebuild)`` is the RAG ingest. A rebuild is requested when this
    approval replaces a file already in the corpus (same name, or a document it
    supersedes), so stale chunks stop being retrieved; otherwise the index is
    extended incrementally.
    """
    doc = _get(db, doc_id)
    if doc.status != STATUS_PENDING:
        raise AmendmentError(
            f"Only pending documents can be approved ({doc.status}).", 409
        )
    staged = _staged_path(doc)
    if not staged.is_file():
        raise AmendmentError("Staged file is missing; run a new check.", 410)

    data_dir = get_settings().kbr_data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / doc.filename
    needs_rebuild = target.exists()

    # Retire documents this one supersedes (same rulebook, listed G.O. number).
    retired: List[AmendmentDocument] = []
    for old in db.query(AmendmentDocument).filter(
        AmendmentDocument.status == STATUS_APPROVED,
        AmendmentDocument.id != doc.id,
    ):
        same_url = old.url == doc.url
        listed = bool(old.go_number) and old.go_number in (doc.supersedes or [])
        if same_url or listed:
            retired.append(old)

    shutil.copy2(staged, target)
    for old in retired:
        old_file = data_dir / old.filename
        if old_file.exists() and old_file != target:
            old_file.unlink()
            needs_rebuild = True
        old.status = STATUS_SUPERSEDED
        old.note = f"Superseded by {doc.go_number or doc.filename}."
    try:
        ingest(needs_rebuild)
    except Exception:
        # Keep the corpus consistent with the DB: undo the move on failure.
        if not needs_rebuild:
            target.unlink(missing_ok=True)
        db.rollback()
        raise
    doc.status = STATUS_APPROVED
    doc.reviewed_at = datetime.now(timezone.utc)
    doc.reviewed_by = reviewer
    doc.note = note or doc.note
    staged.unlink(missing_ok=True)
    db.commit()
    return doc
