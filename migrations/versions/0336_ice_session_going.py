"""RSVP «Я иду» на публичный сеанс катка.

Revision ID: 0336_ice_session_going
Revises: 0335_kk_evening_boards
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0336_ice_session_going"
down_revision = "0335_kk_evening_boards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ice_session_goings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "client_id",
            sa.Integer(),
            sa.ForeignKey("clients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ice_session_id",
            sa.Integer(),
            sa.ForeignKey("ice_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("client_id", "ice_session_id", name="uq_ice_session_goings_client_session"),
    )
    op.create_index("ix_ice_session_goings_session", "ice_session_goings", ["ice_session_id"])
    op.create_index("ix_ice_session_goings_client", "ice_session_goings", ["client_id"])


def downgrade() -> None:
    op.drop_index("ix_ice_session_goings_client", table_name="ice_session_goings")
    op.drop_index("ix_ice_session_goings_session", table_name="ice_session_goings")
    op.drop_table("ice_session_goings")
