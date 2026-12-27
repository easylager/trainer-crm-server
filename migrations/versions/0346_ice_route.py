"""Ледовый маршрут: визиты, незавершённые тренировки и полученные награды."""

import sqlalchemy as sa
from alembic import op

revision = "0346_ice_route"
down_revision = "0345_glide_giveaway_ideas"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ice_route_visits",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("account_key", sa.BigInteger(), nullable=False),
        sa.Column("arena_id", sa.Integer(), sa.ForeignKey("arenas.id"), nullable=False),
        sa.Column("visited_at", sa.DateTime(timezone=True), nullable=False),
        # Сеансы физически удаляются по TTL. История визитов переживает очистку.
        sa.Column("ice_session_id", sa.Integer()),
        sa.Column("training_date", sa.Date()),
        sa.CheckConstraint("(ice_session_id IS NULL) <> (training_date IS NULL)", name="ck_ice_route_visit_kind"),
        sa.UniqueConstraint("account_key", "ice_session_id", name="uq_ice_route_session"),
        sa.UniqueConstraint("account_key", "arena_id", "training_date", name="uq_ice_route_training_day"),
    )
    op.create_table(
        "ice_route_pending_trainings",
        sa.Column("account_key", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("arena_id", sa.Integer(), sa.ForeignKey("arenas.id"), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "ice_route_badges",
        sa.Column("account_key", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("arena_id", sa.Integer(), sa.ForeignKey("arenas.id"), primary_key=True),
        sa.Column("threshold", sa.SmallInteger(), primary_key=True),
        sa.Column("awarded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("threshold IN (1, 3, 5, 10, 20)", name="ck_ice_route_threshold"),
    )


def downgrade() -> None:
    op.drop_table("ice_route_badges")
    op.drop_table("ice_route_pending_trainings")
    op.drop_table("ice_route_visits")
