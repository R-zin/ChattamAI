"""Application (case) models: one building plan taken through the workflow.

An application groups the facts, documents, scrutiny runs and queries for one
plan. It is an advisory self-assessment record, not a filing with a local body
and never an approval; the last stage is ``ready_to_submit``.

Python 3.9 compatible: ``from __future__ import annotations`` and no PEP 604
``X | None`` unions.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from app.services.database import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Application(Base):
    """One plan going through start -> ... -> ready to submit."""

    __tablename__ = "application"

    application_id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, ForeignKey("user.user_id"), nullable=True, index=True)
    title = Column(String, nullable=False)
    stage = Column(String, nullable=False, default="start")
    # Plan facts as entered or read from the drawing; a missing key = not stated.
    facts = Column(JSON, nullable=False, default=dict)
    fact_sources = Column(JSON, nullable=False, default=dict)
    # Bumped whenever the facts change; scrutiny records the version it ran on.
    facts_version = Column(Integer, nullable=False, default=1)
    scrutinised_version = Column(Integer, nullable=True)
    scrutiny_runs = Column(Integer, nullable=False, default=0)
    latest_status = Column(String, nullable=True)  # pass | fail | incomplete
    latest_report_id = Column(Integer, ForeignKey("report.report_id"), nullable=True)
    # Verdict, summary and the engine's checks from the latest scrutiny run.
    latest_result = Column(JSON, nullable=True)
    manual_entry = Column(Boolean, nullable=False, default=False)
    acknowledged_open_queries = Column(Boolean, nullable=False, default=False)
    # Ids of the checklist documents the applicant confirmed (app/rules/submission.py).
    confirmed_items = Column(JSON, nullable=True)
    acknowledged_unconfirmed_items = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class ApplicationDocument(Base):
    """Metadata of a document the user supplied (the bytes are not stored)."""

    __tablename__ = "application_document"

    id = Column(Integer, primary_key=True, autoincrement=True)
    application_id = Column(
        Integer, ForeignKey("application.application_id"), nullable=False, index=True
    )
    kind = Column(String, nullable=False)  # plan_drawing | supporting
    filename = Column(String, nullable=False)
    size_bytes = Column(Integer, nullable=False, default=0)
    sha256 = Column(String(64), nullable=False)
    # Facts read from a plan drawing: {"values": {...}, "sources": {...}}.
    extracted = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)


class ApplicationQuery(Base):
    """A question raised by scrutiny: a check that failed or needs a fact."""

    __tablename__ = "application_query"
    __table_args__ = (
        UniqueConstraint(
            "application_id", "check_id", name="uq_query_application_check"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    application_id = Column(
        Integer, ForeignKey("application.application_id"), nullable=False, index=True
    )
    check_id = Column(String, nullable=False)
    kind = Column(String, nullable=False)  # fail | needs_input
    parameter = Column(String, nullable=False, default="")
    rule_reference = Column(String, nullable=False, default="")
    message = Column(Text, nullable=False, default="")
    missing_facts = Column(JSON, nullable=False, default=list)
    status = Column(String, nullable=False, default="open")  # open|answered|resolved
    response = Column(Text, nullable=True)
    opened_in_run = Column(Integer, nullable=False, default=1)
    resolved_in_run = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class ApplicationEvent(Base):
    """Timeline entry: stage moves, uploads, fact edits, scrutiny runs."""

    __tablename__ = "application_event"

    id = Column(Integer, primary_key=True, autoincrement=True)
    application_id = Column(
        Integer, ForeignKey("application.application_id"), nullable=False, index=True
    )
    type = Column(String, nullable=False)
    detail = Column(JSON, nullable=False, default=dict)
    actor_id = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)


__all__ = [
    "Application",
    "ApplicationDocument",
    "ApplicationEvent",
    "ApplicationQuery",
]
