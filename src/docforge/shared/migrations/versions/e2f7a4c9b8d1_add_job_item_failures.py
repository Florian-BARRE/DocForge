# ====== Code Summary ======
# add job.item_failures: the ForEach items a fail-soft terminal absorbed, per stage, by error type
#
# Revision: e2f7a4c9b8d1
# Revises: d7a2c5e9f1b3
# Created: 2026-12-08 00:00:00.000000
#
# A fail-soft stage (metagen on_error=skip_fields, contextualize on_error=keep_raw) lets an item
# survive when every provider of its chain failed: the job ended "done" and nothing said that 65 of
# 104 chunks got no value. The worker now records those items on the job, per root stage:
# ``{"<stage>": {"items": n, "failed": k, "by_error_type": {"<ExceptionClass>": c, ...}}}`` (class
# names and counts only, never a message); the API serves them as the job's warning.
#
# Data safety: SAFE upgrade (one NULLABLE column, no default, no backfill: older jobs read NULL =
# "nothing recorded"). The DOWNGRADE drops the column; only those counts are lost.

# ====== Third-Party Library Imports ======
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Revision identifiers used by Alembic.
revision = "e2f7a4c9b8d1"
down_revision = "d7a2c5e9f1b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``job.item_failures`` (JSONB, nullable)."""
    op.add_column(
        "job",
        sa.Column("item_failures", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Drop ``job.item_failures``."""
    op.drop_column("job", "item_failures")
