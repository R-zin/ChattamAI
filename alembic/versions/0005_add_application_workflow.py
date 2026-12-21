"""add application workflow tables

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 09:00:00.000000+00:00

"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "application",
        sa.Column("application_id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("user.user_id"), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False, server_default="start"),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("fact_sources", sa.JSON(), nullable=False),
        sa.Column("facts_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("scrutinised_version", sa.Integer(), nullable=True),
        sa.Column("scrutiny_runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latest_status", sa.String(), nullable=True),
        sa.Column(
            "latest_report_id",
            sa.Integer(),
            sa.ForeignKey("report.report_id"),
            nullable=True,
        ),
        sa.Column("latest_result", sa.JSON(), nullable=True),
        sa.Column(
            "manual_entry", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "acknowledged_open_queries",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_application_user_id", "application", ["user_id"])

    op.create_table(
        "application_document",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "application_id",
            sa.Integer(),
            sa.ForeignKey("application.application_id"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("extracted", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_application_document_application_id",
        "application_document",
        ["application_id"],
    )

    op.create_table(
        "application_query",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "application_id",
            sa.Integer(),
            sa.ForeignKey("application.application_id"),
            nullable=False,
        ),
        sa.Column("check_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("parameter", sa.String(), nullable=False, server_default=""),
        sa.Column("rule_reference", sa.String(), nullable=False, server_default=""),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("missing_facts", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column("response", sa.Text(), nullable=True),
        sa.Column("opened_in_run", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("resolved_in_run", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "application_id", "check_id", name="uq_query_application_check"
        ),
    )
    op.create_index(
        "ix_application_query_application_id", "application_query", ["application_id"]
    )

    op.create_table(
        "application_event",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "application_id",
            sa.Integer(),
            sa.ForeignKey("application.application_id"),
            nullable=False,
        ),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_application_event_application_id", "application_event", ["application_id"]
    )


def downgrade() -> None:
    for table in (
        "application_event",
        "application_query",
        "application_document",
        "application",
    ):
        op.drop_table(table)
