"""После «Я иду»: спросить, дошёл ли и сколько народу.

Revision ID: 0337_ice_going_asks
Revises: 0336_ice_session_going
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0337_ice_going_asks"
down_revision = "0336_ice_session_going"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ice_going_asks",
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
        sa.Column("status", sa.String(16), nullable=False, server_default="sent"),
        sa.Column("went", sa.Boolean(), nullable=True),
        sa.Column("load_level", sa.SmallInteger(), nullable=True),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("client_id", "ice_session_id", name="uq_ice_going_asks_client_session"),
        sa.CheckConstraint(
            "status IN ('sent', 'load', 'done', 'missed', 'blocked')",
            name="ck_ice_going_asks_status",
        ),
        sa.CheckConstraint(
            "load_level IS NULL OR load_level IN (1, 2, 3)",
            name="ck_ice_going_asks_load",
        ),
    )
    op.create_index("ix_ice_going_asks_session", "ice_going_asks", ["ice_session_id"])


def downgrade() -> None:
    op.drop_index("ix_ice_going_asks_session", table_name="ice_going_asks")
    op.drop_table("ice_going_asks")
