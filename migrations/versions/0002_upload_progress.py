"""An upload job keeps what the AI has read so far, and how long it is expected to take.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("upload_job", sa.Column("expected_seconds", sa.Integer))
    op.add_column("upload_job", sa.Column("read_so_far", postgresql.JSONB(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("upload_job", "read_so_far")
    op.drop_column("upload_job", "expected_seconds")
