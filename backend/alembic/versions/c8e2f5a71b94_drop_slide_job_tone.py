"""Drop the unused tone column from slide jobs.

Revision ID: c8e2f5a71b94
Revises: b4c1e7d92a68
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c8e2f5a71b94"
down_revision: Union[str, Sequence[str], None] = "b4c1e7d92a68"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("slide_jobs") as batch:
        batch.drop_column("tone")


def downgrade() -> None:
    with op.batch_alter_table("slide_jobs") as batch:
        batch.add_column(sa.Column("tone", sa.String(32), nullable=False, server_default="formal"))
