"""Add a per-chat reasoning effort to chat sessions.

Revision ID: d3f7a1b8c5e2
Revises: c8e2f5a71b94
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d3f7a1b8c5e2"
down_revision: Union[str, Sequence[str], None] = "c8e2f5a71b94"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("chat_sessions") as batch:
        batch.add_column(sa.Column("reasoning_effort", sa.String(16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_sessions") as batch:
        batch.drop_column("reasoning_effort")
