# ====== Code Summary ======
# add job.wait_stalled: the provider-quota waits in a row a job made without keeping a new paid output
#
# Revision: d7a2c5e9f1b3
# Revises: c4d8e2f6a9b1
# Created: 2026-12-04 00:00:00.000000
#
# A suspended run keeps what its paid calls produced (the job's resume memo), so a resumed run never
# pays for them again. A run that suspends without having kept a single new output made no progress:
# ``wait_stalled`` counts those quota waits in a row (reset by a wait that kept something; a wait on
# a busy provider or a closed schedule window leaves it as it is). Past the worker's limit
# (WORKER_QUOTA_MAX_STALLED_WAITS) the job fails ``provider_quota_no_progress`` instead of waiting
# again, rather than spending the quota until the 14-day ceiling.
#
# Data safety: SAFE upgrade (one NOT NULL column with a constant server default: no table rewrite on
# PostgreSQL 11+). The DOWNGRADE drops the column; a waiting job only loses its stall count (it then
# counts from 0 under code that knows it, or is not counted at all under code that does not).

# ====== Third-Party Library Imports ======
import sqlalchemy as sa
from alembic import op

# Revision identifiers used by Alembic.
revision = "d7a2c5e9f1b3"
down_revision = "c4d8e2f6a9b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``job.wait_stalled`` (NOT NULL, server default 0)."""
    op.add_column(
        "job",
        sa.Column("wait_stalled", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    """Drop ``job.wait_stalled``."""
    op.drop_column("job", "wait_stalled")
