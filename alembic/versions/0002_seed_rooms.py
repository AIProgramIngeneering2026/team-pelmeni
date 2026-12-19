"""seed one fixed room for tests/dev

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

FIXED_ROOM_ID = "00000000-0000-0000-0000-0000000000aa"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute(sa.text(
            "INSERT OR IGNORE INTO rooms (id, name, capacity, is_available) "
            "VALUES (:id, 'Demo room', 8, 1)"
        ).bindparams(id=FIXED_ROOM_ID))
    else:
        op.execute(sa.text(
            "INSERT INTO rooms (id, name, capacity, is_available) "
            "VALUES (:id, 'Demo room', 8, 1) ON CONFLICT (id) DO NOTHING"
        ).bindparams(id=FIXED_ROOM_ID))


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM rooms WHERE id = :id")
               .bindparams(id=FIXED_ROOM_ID))
