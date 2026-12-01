"""add amendment_document table

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01 12:00:00.000000+00:00

"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "amendment_document",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("rulebook", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("go_number", sa.String(), nullable=True),
        sa.Column("notification_date", sa.String(), nullable=True),
        sa.Column("supersedes", sa.JSON(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("etag", sa.String(), nullable=True),
        sa.Column("last_modified", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("discovered_at", sa.DateTime(), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("reviewed_by", sa.String(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.UniqueConstraint("url", "sha256", name="uq_amendment_url_hash"),
    )
    op.create_index("ix_amendment_document_url", "amendment_document", ["url"])
    op.create_index("ix_amendment_document_status", "amendment_document", ["status"])


def downgrade() -> None:
    op.drop_index("ix_amendment_document_status", table_name="amendment_document")
    op.drop_index("ix_amendment_document_url", table_name="amendment_document")
    op.drop_table("amendment_document")
