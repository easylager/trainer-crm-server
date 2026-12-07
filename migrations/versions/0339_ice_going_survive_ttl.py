"""Ответы после «Я иду» переживают TTL ice_sessions; окно отзыва и arena_id на строке.

Revision ID: 0339_ice_going_survive_ttl
Revises: 0338_ice_arena_rating
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0339_ice_going_survive_ttl"
down_revision = "0338_ice_arena_rating"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("ice_going_asks"):
        return

    cols = {c["name"] for c in insp.get_columns("ice_going_asks")}
    if "arena_id" not in cols:
        op.add_column("ice_going_asks", sa.Column("arena_id", sa.Integer(), nullable=True))
    if "session_weekday" not in cols:
        op.add_column("ice_going_asks", sa.Column("session_weekday", sa.SmallInteger(), nullable=True))
    if "session_starts_hhmm" not in cols:
        op.add_column("ice_going_asks", sa.Column("session_starts_hhmm", sa.String(length=5), nullable=True))
    if "note_prompt_at" not in cols:
        op.add_column("ice_going_asks", sa.Column("note_prompt_at", sa.DateTime(timezone=True), nullable=True))
    if "note_prompt_message_id" not in cols:
        op.add_column(
            "ice_going_asks",
            sa.Column("note_prompt_message_id", sa.BigInteger(), nullable=True),
        )

    op.execute(
        """
        UPDATE ice_going_asks k
        SET arena_id = s.arena_id,
            session_weekday = EXTRACT(ISODOW FROM s.local_date)::int - 1,
            session_starts_hhmm = to_char(s.starts_at_local, 'HH24:MI')
        FROM ice_sessions s
        WHERE k.ice_session_id = s.id
          AND k.arena_id IS NULL
        """
    )
    orphans = bind.execute(sa.text("SELECT COUNT(*) FROM ice_going_asks WHERE arena_id IS NULL")).scalar()
    if orphans and int(orphans) > 0:
        raise RuntimeError(
            f"ice_going_asks: {int(orphans)} row(s) without arena_id; fix data before running 0339"
        )

    op.alter_column("ice_going_asks", "arena_id", nullable=False)
    fk_names = {fk["name"] for fk in insp.get_foreign_keys("ice_going_asks")}
    for fk in insp.get_foreign_keys("ice_going_asks"):
        if fk.get("referred_table") == "ice_sessions" and fk.get("constrained_columns") == ["ice_session_id"]:
            name = fk.get("name")
            if name:
                op.drop_constraint(name, "ice_going_asks", type_="foreignkey")
                break

    op.alter_column("ice_going_asks", "ice_session_id", nullable=True)
    op.create_foreign_key(
        "ice_going_asks_ice_session_id_fkey",
        "ice_going_asks",
        "ice_sessions",
        ["ice_session_id"],
        ["id"],
        ondelete="SET NULL",
    )
    if "ice_going_asks_arena_id_fkey" not in fk_names:
        op.create_foreign_key(
            "ice_going_asks_arena_id_fkey",
            "ice_going_asks",
            "arenas",
            ["arena_id"],
            ["id"],
            ondelete="CASCADE",
        )

    indexes = {i["name"] for i in insp.get_indexes("ice_going_asks")}
    if "ix_ice_going_asks_arena" not in indexes:
        op.create_index("ix_ice_going_asks_arena", "ice_going_asks", ["arena_id"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("ice_going_asks"):
        return

    indexes = {i["name"] for i in insp.get_indexes("ice_going_asks")}
    if "ix_ice_going_asks_arena" in indexes:
        op.drop_index("ix_ice_going_asks_arena", table_name="ice_going_asks")

    fk_names = {fk["name"] for fk in insp.get_foreign_keys("ice_going_asks")}
    if "ice_going_asks_arena_id_fkey" in fk_names:
        op.drop_constraint("ice_going_asks_arena_id_fkey", "ice_going_asks", type_="foreignkey")

    if "ice_going_asks_ice_session_id_fkey" in fk_names:
        op.drop_constraint("ice_going_asks_ice_session_id_fkey", "ice_going_asks", type_="foreignkey")

    detached = bind.execute(
        sa.text("SELECT COUNT(*) FROM ice_going_asks WHERE ice_session_id IS NULL")
    ).scalar()
    if detached and int(detached) > 0:
        raise RuntimeError(
            f"ice_going_asks: {int(detached)} row(s) with ice_session_id IS NULL; "
            "archive or re-link sessions before downgrading 0339"
        )

    op.alter_column("ice_going_asks", "ice_session_id", nullable=False)
    op.create_foreign_key(
        "ice_going_asks_ice_session_id_fkey",
        "ice_going_asks",
        "ice_sessions",
        ["ice_session_id"],
        ["id"],
        ondelete="CASCADE",
    )

    cols = {c["name"] for c in insp.get_columns("ice_going_asks")}
    for col in ("note_prompt_message_id", "note_prompt_at", "session_starts_hhmm", "session_weekday", "arena_id"):
        if col in cols:
            op.drop_column("ice_going_asks", col)
