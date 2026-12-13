"""Когда касса последний раз подтвердила остаток мест.

Число на витрине живёт только пока эта отметка свежая. Отдельная строка
опроса кассы нужна алерту: снимок продаж пишется лишь когда счётчики
изменились, и по нему не видно, что кассу только что перечитали.

Revision ID: 0341_zamok_seat_freshness
Revises: 0340_ice_going_tickets
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0341_zamok_seat_freshness"
down_revision = "0340_ice_going_tickets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ice_sessions",
        sa.Column("capacity_checked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "ice_ticket_polls",
        sa.Column("arena_id", sa.Integer(), primary_key=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("outage_since", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["arena_id"], ["arenas.id"], ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("ice_ticket_polls")
    op.drop_column("ice_sessions", "capacity_checked_at")
