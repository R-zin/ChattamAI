"""Check official sources, stage new documents, and apply admin decisions."""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from app.amendments.fetcher import FetchError, fetch_json, fetch_pdf
from app.amendments.parser import parse_notification_pdf
from app.amendments.sources import (
    LSGD_GAZETTE_FEED,
    candidate_urls,
    parse_gazette_feed,
)
from app.config import get_settings
from app.services.amendment_model import (
    STATUS_APPROVED,
    STATUS_COVERED,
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


def go_numbers(doc: AmendmentDocument) -> List[str]:
    """The G.O. numbers of every notification in ``doc``."""
    return [g.strip() for g in (doc.go_number or "").split(",") if g.strip()]


def _label(doc: AmendmentDocument) -> str:
    return f"{doc.filename} ({doc.status})"


def _classify(
    db: Session, url: str, gos: List[str]
) -> Tuple[Optional[str], Optional[str]]:
    """Whether a new document's notifications are already held or superseded.

    Compares G.O. numbers with documents from *other* URLs (a new version at
    the same URL is always reviewed) that have been staged, reviewed or found
    in the corpus. Returns ``(status, note)``: ``superseded`` when every
    notification has been superseded, ``covered`` when every one is held or
    superseded, else ``(None, note)`` where the note lists any overlap so the
    reviewer can avoid indexing the same rules twice.
    """
    if not gos:
        return None, None
    held: Dict[str, AmendmentDocument] = {}
    replaced: Dict[str, AmendmentDocument] = {}
    others = db.query(AmendmentDocument).filter(
        AmendmentDocument.url != url,
        AmendmentDocument.status.notin_((STATUS_COVERED, STATUS_SUPERSEDED)),
    )
    for row in others:
        for go in go_numbers(row):
            held.setdefault(go, row)
        for old in row.supersedes or []:
            replaced.setdefault(old, row)
    if all(go in replaced for go in gos):
        by = sorted({f"{replaced[g].go_number} ({replaced[g].filename})" for g in gos})
        return STATUS_SUPERSEDED, "Superseded by " + "; ".join(by) + "."
    if all(go in held or go in replaced for go in gos):
        parts = [
            f"{g} in {_label(held[g])}" if g in held else f"{g} superseded" for g in gos
        ]
        return STATUS_COVERED, "Every notification is already held: " + "; ".join(
            parts
        ) + "."
    overlap = [f"{g} in {_label(held[g])}" for g in gos if g in held]
    if overlap:
        return None, "Also contains notifications already held: " + "; ".join(
            overlap
        ) + "."
    return None, None


def _discover(client: Optional[httpx.Client], summary: Dict[str, Any]) -> List[str]:
    """Notification PDFs listed in the LSGD gazette feed (errors are recorded)."""
    if not get_settings().amendment_discovery_enabled:
        return []
    try:
        urls = parse_gazette_feed(fetch_json(LSGD_GAZETTE_FEED, client=client))
    except FetchError as exc:
        logger.warning("Amendment feed failed: %s", exc)
        summary["errors"].append({"url": LSGD_GAZETTE_FEED, "error": str(exc)})
        return []
    summary["discovered"] = len(urls)
    return urls


def check_for_updates(
    db: Session, client: Optional[httpx.Client] = None
) -> Dict[str, Any]:
    """Fetch every candidate source; stage new or changed documents.

    Never indexes anything: new versions land as ``pending_review``, or as
    ``already_present`` (byte-identical to a corpus file), ``covered`` (every
    notification already held by another document) or ``superseded``. One
    failing source does not stop the others. Returns a summary dict.
    """
    if not _check_lock.acquire(blocking=False):
        return {"skipped": "a check is already running"}
    summary: Dict[str, Any] = {
        "checked": 0,
        "discovered": 0,
        "new": [],
        "unchanged": 0,
        "errors": [],
    }
    try:
        corpus = _corpus_hashes()
        discovered = _discover(client, summary)
        for cand in candidate_urls(discovered=discovered):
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
                status, note = _classify(db, cand.url, meta.go_numbers)
                doc.note = note
                if status is not None:
                    doc.status = status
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

    # Retire indexed documents this one replaces: an older version at the same
    # URL, or one whose notifications this one supersedes.
    replaced = set(doc.supersedes or [])

    def superseded(old: AmendmentDocument) -> bool:
        gos = go_numbers(old)
        return bool(gos) and all(go in replaced for go in gos)

    retired: List[AmendmentDocument] = []
    stale: List[AmendmentDocument] = []
    for old in db.query(AmendmentDocument).filter(
        AmendmentDocument.status.in_((STATUS_APPROVED, STATUS_PENDING)),
        AmendmentDocument.id != doc.id,
    ):
        if old.status == STATUS_APPROVED and (old.url == doc.url or superseded(old)):
            retired.append(old)
        elif old.status == STATUS_PENDING and superseded(old):
            stale.append(old)  # never index a notification that is already replaced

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
    label = doc.go_number or doc.filename
    for old in stale:
        old.status = STATUS_SUPERSEDED
        old.note = f"Superseded by {label} before review."
        _staged_path(old).unlink(missing_ok=True)
    doc.status = STATUS_APPROVED
    doc.reviewed_at = datetime.now(timezone.utc)
    doc.reviewed_by = reviewer
    doc.note = note or doc.note
    staged.unlink(missing_ok=True)
    db.commit()
    return doc
