"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-13
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rooms",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_available", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_table(
        "bookings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("room_id", sa.String(36), nullable=False),
        sa.Column("topic", sa.String(), nullable=False),
        sa.Column("start_at", sa.String(), nullable=False),   # ISO-8601 UTC
        sa.Column("end_at", sa.String(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
    )
    op.create_index(
        "ix_bookings_conflict", "bookings",
        ["room_id", "state", "start_at", "end_at"],
    )
    op.create_index(
        "ix_bookings_owner", "bookings",
        ["owner_id", "start_at"],
    )

    op.create_table(
        "booking_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("booking_id", sa.String(36),
                  sa.ForeignKey("bookings.id"), nullable=False),
        sa.Column("from_state", sa.String(32), nullable=True),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("reason", sa.String(64), nullable=False),
        sa.Column("at", sa.String(), nullable=False),
        sa.Column("correlation_id", sa.String(36), nullable=True),
    )
    op.create_index("ix_history_booking", "booking_history", ["booking_id"])

    op.create_table(
        "idempotency_keys",
        sa.Column("scope", sa.String(), nullable=False),      # actor:operation
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_fingerprint", sa.String(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),    # IN_PROGRESS|DONE
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("scope", "key"),
    )

    op.create_table(
        "notifications",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("booking_id", sa.String(36),
                  sa.ForeignKey("bookings.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),     # created|cancelled|rescheduled
        sa.Column("status", sa.String(16), nullable=False),   # PENDING|SENT|FAILED|UNKNOWN
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("notifications")
    op.drop_table("idempotency_keys")
    op.drop_table("booking_history")
    op.drop_index("ix_bookings_owner", table_name="bookings")
    op.drop_index("ix_bookings_conflict", table_name="bookings")
    op.drop_table("bookings")
    op.drop_table("rooms")
