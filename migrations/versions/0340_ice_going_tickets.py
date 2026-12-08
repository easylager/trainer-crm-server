"""Одноразовый токен «Я иду» / «Передумал»: страница узнаёт, что бот подтвердил именно этот клик.

Revision ID: 0340_ice_going_tickets
Revises: 0339_ice_going_survive_ttl
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0340_ice_going_tickets"
down_revision = "0339_ice_going_survive_ttl"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ice_going_tickets",
        sa.Column("token", sa.String(length=43), primary_key=True),
        sa.Column(
            "ice_session_id",
            sa.Integer(),
            sa.ForeignKey("ice_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(length=8), nullable=False),
        sa.Column("claim_key", sa.String(length=43), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('go', 'ungo')", name="ck_ice_going_tickets_action"),
    )
    op.create_index("ix_ice_going_tickets_claim", "ice_going_tickets", ["claim_key", "created_at"])
    op.create_index("ix_ice_going_tickets_expires", "ice_going_tickets", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_ice_going_tickets_expires", table_name="ice_going_tickets")
    op.drop_index("ix_ice_going_tickets_claim", table_name="ice_going_tickets")
    op.drop_table("ice_going_tickets")
