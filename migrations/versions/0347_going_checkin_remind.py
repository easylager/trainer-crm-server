"""Напоминание отметиться в «Ледовом маршруте» тем, кто нажал «Я иду».

Revision ID: 0347_going_checkin_remind
Revises: 0346_ice_route
"""

import sqlalchemy as sa
from alembic import op

revision = "0347_going_checkin_remind"
down_revision = "0346_ice_route"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ADD COLUMN takes ACCESS EXCLUSIVE on ice_session_goings. Fail fast and retry the deploy.
    op.execute("SET LOCAL lock_timeout = '3s'")
    # Поиск напоминаний идёт от сеанса по ix_ice_session_goings_session, отдельный индекс не нужен.
    op.add_column("ice_session_goings", sa.Column("checkin_reminded_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("ice_session_goings", "checkin_reminded_at")
