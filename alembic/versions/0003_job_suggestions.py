"""job suggestions and operator decisions

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_suggestions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("evidence_json", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("correlation_id", sa.String(36), nullable=True),
        sa.UniqueConstraint("job_id", "attempt", name="uq_suggestion_job_attempt"),
    )
    op.create_index("ix_suggestions_job", "job_suggestions", ["job_id"])

    op.create_table(
        "job_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("suggestion_id", sa.String(36),
                  sa.ForeignKey("job_suggestions.id"), nullable=False, unique=True),
        sa.Column("decision", sa.String(16), nullable=False),  # ACCEPT|REJECT
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.String(), nullable=False),
        sa.Column("correlation_id", sa.String(36), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("job_decisions")
    op.drop_index("ix_suggestions_job", table_name="job_suggestions")
    op.drop_table("job_suggestions")
