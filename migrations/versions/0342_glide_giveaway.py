"""Конкурс Glide x JUSTSKATE.BY: участники, Instagram-ник и засчитанные шаги.

Revision ID: 0342_glide_giveaway
Revises: 0341_zamok_seat_freshness
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0342_glide_giveaway"
down_revision = "0341_zamok_seat_freshness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "glide_giveaway_entries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "client_id",
            sa.Integer(),
            sa.ForeignKey("clients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("instagram_nick", sa.String(length=30), nullable=False),
        sa.Column(
            "registered_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("kk_credited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("story_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("story_confirmed_by", sa.BigInteger(), nullable=True),
        sa.Column("referred_by_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("disqualified_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("telegram_id", name="uq_glide_giveaway_entries_telegram"),
        sa.UniqueConstraint("instagram_nick", name="uq_glide_giveaway_entries_instagram"),
    )
    op.create_index("ix_glide_giveaway_entries_registered", "glide_giveaway_entries", ["registered_at", "id"])
    op.create_index(
        "ix_glide_giveaway_entries_referred_by",
        "glide_giveaway_entries",
        ["referred_by_telegram_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_glide_giveaway_entries_referred_by", table_name="glide_giveaway_entries")
    op.drop_index("ix_glide_giveaway_entries_registered", table_name="glide_giveaway_entries")
    op.drop_table("glide_giveaway_entries")
