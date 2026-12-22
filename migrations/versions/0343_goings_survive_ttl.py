"""Отметки «Я иду» переживают удаление сеанса (TTL-чистка, перепарсинг, админ).

Revision ID: 0343_goings_survive_ttl
Revises: 0342_glide_giveaway
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0343_goings_survive_ttl"
down_revision = "0342_glide_giveaway"
branch_labels = None
depends_on = None

_FK = "ice_session_goings_ice_session_id_fkey"


def _drop_session_fks(insp: sa.Inspector) -> None:
    for fk in insp.get_foreign_keys("ice_session_goings"):
        if fk.get("referred_table") == "ice_sessions" and fk.get("constrained_columns") == ["ice_session_id"]:
            name = fk.get("name")
            if name:
                op.drop_constraint(name, "ice_session_goings", type_="foreignkey")


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("ice_session_goings"):
        return

    _drop_session_fks(insp)
    op.alter_column("ice_session_goings", "ice_session_id", nullable=True)
    op.create_foreign_key(
        _FK,
        "ice_session_goings",
        "ice_sessions",
        ["ice_session_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("ice_session_goings"):
        return

    detached = bind.execute(
        sa.text("SELECT COUNT(*) FROM ice_session_goings WHERE ice_session_id IS NULL")
    ).scalar()
    if detached and int(detached) > 0:
        raise RuntimeError(
            f"ice_session_goings: {int(detached)} row(s) with ice_session_id IS NULL; "
            "archive or re-link sessions before downgrading 0343"
        )

    _drop_session_fks(insp)
    op.alter_column("ice_session_goings", "ice_session_id", nullable=False)
    op.create_foreign_key(
        _FK,
        "ice_session_goings",
        "ice_sessions",
        ["ice_session_id"],
        ["id"],
        ondelete="CASCADE",
    )
