"""Add review quality summary columns to slide jobs.

Revision ID: a7c3e91d5b24
Revises: d3f7a1b8c5e2
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e91d5b24"
down_revision: Union[str, Sequence[str], None] = "d3f7a1b8c5e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("slide_jobs") as batch:
        batch.add_column(sa.Column("review_status", sa.String(32), nullable=True))
        batch.add_column(sa.Column("review_findings", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("published_attempt", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("slide_jobs") as batch:
        batch.drop_column("published_attempt")
        batch.drop_column("review_findings")
        batch.drop_column("review_status")
