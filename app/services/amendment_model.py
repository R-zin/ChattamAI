"""ORM model for official KBR amendment documents found by the sync job."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.services.database import Base

# discovered -> pending_review -> approved (indexed) | rejected | superseded
# A document is not staged when it is byte-identical to a corpus file
# (already_present), when every notification in it is already held by another
# document (covered), or when every one has been superseded (superseded).
STATUS_PENDING = "pending_review"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_SUPERSEDED = "superseded"
STATUS_PRESENT = "already_present"  # byte-identical to a corpus file
STATUS_COVERED = "covered"  # its notifications are all in other documents


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AmendmentDocument(Base):
    """One version (by SHA-256) of an official rule / amendment PDF."""

    __tablename__ = "amendment_document"
    __table_args__ = (UniqueConstraint("url", "sha256", name="uq_amendment_url_hash"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    url = Column(String, nullable=False, index=True)
    sha256 = Column(String(64), nullable=False)
    filename = Column(String, nullable=False)
    rulebook = Column(String, nullable=True)  # "kpbr" | "kmbr" | "kmbr,kpbr" | None
    title = Column(String, nullable=True)
    # e.g. "53/2025/LSGD"; comma-separated for a file holding several notifications
    go_number = Column(String, nullable=True)
    notification_date = Column(
        String, nullable=True
    )  # as printed, e.g. "29th October, 2025"
    supersedes = Column(JSON, nullable=True)  # list of G.O. / S.R.O. numbers replaced
    size_bytes = Column(Integer, nullable=False, default=0)
    etag = Column(String, nullable=True)
    last_modified = Column(String, nullable=True)
    status = Column(String, nullable=False, default=STATUS_PENDING, index=True)
    discovered_at = Column(DateTime, default=_now, nullable=False)
    reviewed_at = Column(DateTime, nullable=True)
    reviewed_by = Column(String, nullable=True)
    note = Column(Text, nullable=True)


__all__ = [
    "AmendmentDocument",
    "STATUS_APPROVED",
    "STATUS_COVERED",
    "STATUS_PENDING",
    "STATUS_PRESENT",
    "STATUS_REJECTED",
    "STATUS_SUPERSEDED",
]
