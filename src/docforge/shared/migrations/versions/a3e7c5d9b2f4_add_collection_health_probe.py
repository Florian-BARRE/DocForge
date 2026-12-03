# ====== Code Summary ======
# add column health_probe to collection (JSONB, nullable)
#
# Revision: a3e7c5d9b2f4
# Revises: e5c1a8f3b7d2
# Created: 2026-12-03 00:00:00.000000
#
# The collection list no longer calls a collection ready without a probe: the app records the last
# provider-reachability probe of a collection's blobs ({"outcome", "checked_at", "blob_hash"}) after
# each blob write and each on-demand health check, and the list serves it with its date. NULL = never
# probed (every existing row), which the list reads as "unchecked".
#
# Data safety: SAFE ONLINE upgrade (a nullable column, no default, no rewrite). The DOWNGRADE drops the
# column, restoring the previous schema verbatim; only the recorded probe results are lost (the next
# probe records them again).

# ====== Third-Party Library Imports ======
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Revision identifiers used by Alembic.
revision = "a3e7c5d9b2f4"
down_revision = "e5c1a8f3b7d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the nullable ``collection.health_probe`` record of the last probe."""
    op.add_column(
        "collection",
        sa.Column("health_probe", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Drop ``collection.health_probe``, restoring the previous ``collection`` shape exactly."""
    op.drop_column("collection", "health_probe")
