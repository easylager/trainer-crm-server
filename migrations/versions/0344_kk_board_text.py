"""Последний текст табло «Кто кого» для защиты от повторных правок."""

import sqlalchemy as sa
from alembic import op

revision = "0344_kk_board_text"
down_revision = "0343_goings_survive_ttl"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("hockey_evening_boards", sa.Column("board_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("hockey_evening_boards", "board_text")
