"""Drop unused celery_task_id column from schedule_jobs

Revision ID: b2c3d4e5f6a1
Revises: a1b2c3d4e5f6
Create Date: 2026-01-02 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op

revision: str = "b2c3d4e5f6a1"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[Sequence[str], None] = None
depends_on: Union[Sequence[str], None] = None


def upgrade() -> None:
    # render_as_batch=True in env.py handles SQLite's lack of
    # native DROP COLUMN by recreating the table without the column.
    with op.batch_alter_table("schedule_jobs") as batch_op:
        batch_op.drop_column("celery_task_id")


def downgrade() -> None:
    import sqlalchemy as sa
    with op.batch_alter_table("schedule_jobs") as batch_op:
        batch_op.add_column(sa.Column("celery_task_id", sa.String(), nullable=True))
