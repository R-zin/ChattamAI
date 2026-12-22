"""add the document checklist to applications

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22 09:00:00.000000+00:00

"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("application") as batch:
        batch.add_column(sa.Column("confirmed_items", sa.JSON(), nullable=True))
        batch.add_column(
            sa.Column(
                "acknowledged_unconfirmed_items",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("application") as batch:
        batch.drop_column("acknowledged_unconfirmed_items")
        batch.drop_column("confirmed_items")
