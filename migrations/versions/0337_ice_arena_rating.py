"""Вопрос после «Я иду» и оценка льда на карточке катка.

Таблица уже может быть на проде без колонки оценки — тогда только добавляем колонки
и расширяем допустимые статусы. Если таблицы нет, создаём её целиком.

Revision ID: 0337_ice_arena_rating
Revises: 0336_ice_session_going
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0337_ice_arena_rating"
down_revision = "0336_ice_session_going"
branch_labels = None
depends_on = None

_STATUS = "status IN ('sent', 'load', 'ice', 'note', 'done', 'missed', 'blocked')"
_STATUS_OLD = "status IN ('sent', 'load', 'done', 'missed', 'blocked')"
_SCORE = "ice_score IS NULL OR ice_score BETWEEN 1 AND 5"


def _create() -> None:
    op.create_table(
        "ice_going_asks",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "ice_session_id",
            sa.Integer(),
            sa.ForeignKey("ice_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="sent"),
        sa.Column("went", sa.Boolean(), nullable=True),
        sa.Column("load_level", sa.SmallInteger(), nullable=True),
        sa.Column("ice_score", sa.SmallInteger(), nullable=True),
        sa.Column("ice_note", sa.String(400), nullable=True),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("client_id", "ice_session_id", name="uq_ice_going_asks_client_session"),
        sa.CheckConstraint(_STATUS, name="ck_ice_going_asks_status"),
        sa.CheckConstraint("load_level IS NULL OR load_level IN (1, 2, 3)", name="ck_ice_going_asks_load"),
        sa.CheckConstraint(_SCORE, name="ck_ice_going_asks_score"),
    )
    op.create_index("ix_ice_going_asks_session", "ice_going_asks", ["ice_session_id"])


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("ice_going_asks"):
        _create()
        return
    cols = {c["name"] for c in insp.get_columns("ice_going_asks")}
    if "ice_score" not in cols:
        op.add_column("ice_going_asks", sa.Column("ice_score", sa.SmallInteger(), nullable=True))
    if "ice_note" not in cols:
        op.add_column("ice_going_asks", sa.Column("ice_note", sa.String(400), nullable=True))
    for ck in insp.get_check_constraints("ice_going_asks"):
        sqltext = str(ck.get("sqltext") or "")
        name = ck.get("name")
        if name and "status" in sqltext and "'ice'" not in sqltext:
            op.drop_constraint(name, "ice_going_asks", type_="check")
    names = {ck.get("name") for ck in sa.inspect(bind).get_check_constraints("ice_going_asks")}
    if "ck_ice_going_asks_status" not in names:
        op.create_check_constraint("ck_ice_going_asks_status", "ice_going_asks", _STATUS)
    if "ck_ice_going_asks_score" not in names:
        op.create_check_constraint("ck_ice_going_asks_score", "ice_going_asks", _SCORE)
    indexes = {i["name"] for i in insp.get_indexes("ice_going_asks")}
    if "ix_ice_going_asks_session" not in indexes:
        op.create_index("ix_ice_going_asks_session", "ice_going_asks", ["ice_session_id"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("ice_going_asks"):
        return
    names = {ck.get("name") for ck in insp.get_check_constraints("ice_going_asks")}
    if "ck_ice_going_asks_score" in names:
        op.drop_constraint("ck_ice_going_asks_score", "ice_going_asks", type_="check")
    cols = {c["name"] for c in insp.get_columns("ice_going_asks")}
    if "ice_note" in cols:
        op.drop_column("ice_going_asks", "ice_note")
    if "ice_score" in cols:
        op.drop_column("ice_going_asks", "ice_score")
    if "ck_ice_going_asks_status" in names:
        op.drop_constraint("ck_ice_going_asks_status", "ice_going_asks", type_="check")
        op.create_check_constraint("ck_ice_going_asks_status", "ice_going_asks", _STATUS_OLD)
