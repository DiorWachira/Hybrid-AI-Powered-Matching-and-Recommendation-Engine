"""Record when a hire ends: the candidate resigned or the employer let them go.

A separate table, because any update to a job_applications row resets its updated_at,
which is the recorded hire date.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261130_0012"
down_revision = "20261104_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "employment_endings",
        sa.Column("application_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("job_applications.application_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("last_day", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.Column("recorded_by", sa.String(16), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.user_id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("reason IN ('resigned', 'dismissed')", name="ck_employment_end_reason"),
        sa.CheckConstraint("recorded_by IN ('candidate', 'recruiter')", name="ck_employment_end_recorder"),
    )


def downgrade() -> None:
    op.drop_table("employment_endings")
