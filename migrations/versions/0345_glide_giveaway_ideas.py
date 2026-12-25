"""Идеи участников розыгрыша Glide."""

import sqlalchemy as sa
from alembic import op

revision = "0345_glide_giveaway_ideas"
down_revision = "0344_kk_board_text"
branch_labels = None
depends_on = None

_TABLE = "glide_giveaway_ideas"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("entry_id", sa.BigInteger(), sa.ForeignKey("glide_giveaway_entries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("body", sa.String(1000), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rejected_at", sa.DateTime(timezone=True)),
        sa.Column("rejected_by", sa.BigInteger()),
        sa.CheckConstraint("char_length(body) BETWEEN 15 AND 1000", name="ck_glide_giveaway_idea_length"),
        sa.CheckConstraint(
            "(rejected_at IS NULL) = (rejected_by IS NULL)", name="ck_glide_giveaway_idea_rejection"
        ),
    )
    op.create_index("ix_glide_giveaway_ideas_entry", _TABLE, ["entry_id", "id"])
    op.create_index(
        "uq_glide_giveaway_active_idea",
        _TABLE,
        ["entry_id"],
        unique=True,
        postgresql_where=sa.text("rejected_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table(_TABLE)
