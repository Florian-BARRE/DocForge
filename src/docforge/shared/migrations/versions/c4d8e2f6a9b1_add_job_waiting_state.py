# ====== Code Summary ======
# add the WAITING job state: job.wait_* columns, the active-job partial indexes recreated with 'waiting'
#
# Revision: c4d8e2f6a9b1
# Revises: a3e7c5d9b2f4
# Created: 2026-12-03 00:00:00.000000
#
# An ingest job whose provider quota is exhausted is parked as WAITING until the quota opens again,
# instead of failing. A parked job still holds its document: the three partial indexes over the live
# job states (``ix_job_status_active``, ``uq_job_active_per_document``,
# ``uq_job_active_rebuild_per_collection``) are recreated with 'waiting' in their predicate, so a
# document with a waiting job can never get a second active job. The wait itself is six new columns on
# ``job``: ``wait_reason`` (a reason code), ``wait_resume_at``, ``wait_since`` (the start of the first
# wait), ``wait_count`` (NOT NULL, server default 0), ``wait_scope`` (JSONB) and ``wait_stage``; two
# more keep the task arguments a resumed run replays (``force``, NOT NULL, server default false, and
# ``correlation_id``), since a resume task is queued again from the row, not from the lost message. The
# status values need no DDL: "waiting" (7 chars) fits ``job.status`` (VARCHAR(9)) and
# ``document.status`` (VARCHAR(10)), and ``value_enum`` adds no CHECK constraint.
#
# Data safety: SAFE upgrade (nullable columns, one constant server default: no table rewrite on
# PostgreSQL 11+; the three indexes are rebuilt, a short lock on ``job``). Before this revision no row
# can be 'waiting', so the recreated indexes accept every existing row. The DOWNGRADE first fails every
# WAITING job (its document FAILED, re-ingestable; ``error_type`` 'schema_downgraded', a generic
# "must be run again" category, not the quota-expiry one), since the previous code knows no such state and
# its indexes would leave a waiting job outside the active-job guard; then it restores the previous
# predicates and drops the columns. Only the record of the waits is lost.

# ====== Third-Party Library Imports ======
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Revision identifiers used by Alembic.
revision = "c4d8e2f6a9b1"
down_revision = "a3e7c5d9b2f4"
branch_labels = None
depends_on = None

_NEW_ACTIVE = "status IN ('pending', 'running', 'waiting')"
_OLD_ACTIVE = "status IN ('pending', 'running')"


def _recreate_active_indexes(predicate: str) -> None:
    """Drop and recreate the three partial indexes over the live job states with ``predicate``."""
    op.drop_index("ix_job_status_active", table_name="job")
    op.create_index("ix_job_status_active", "job", ["status"], postgresql_where=sa.text(predicate))
    op.drop_index("uq_job_active_per_document", table_name="job")
    op.create_index(
        "uq_job_active_per_document",
        "job",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text(predicate),
    )
    op.drop_index("uq_job_active_rebuild_per_collection", table_name="job")
    op.create_index(
        "uq_job_active_rebuild_per_collection",
        "job",
        ["collection_id"],
        unique=True,
        postgresql_where=sa.text(f"kind = 'rebuild_index' AND {predicate}"),
    )


def upgrade() -> None:
    """Add the ``job.wait_*`` columns and recreate the active-job indexes with 'waiting'."""
    # 1. The wait record (all nullable but the counter, which defaults to 0 for every row).
    op.add_column("job", sa.Column("wait_reason", sa.String(length=64), nullable=True))
    op.add_column("job", sa.Column("wait_resume_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("job", sa.Column("wait_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "job",
        sa.Column("wait_count", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "job",
        sa.Column("wait_scope", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("job", sa.Column("wait_stage", sa.String(length=64), nullable=True))
    # 1b. The task arguments a resumed run replays, written by the claim.
    op.add_column(
        "job",
        sa.Column("force", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("job", sa.Column("correlation_id", sa.String(length=128), nullable=True))
    # 2. A waiting job stays live: it keeps its document (and a rebuild's collection) locked.
    _recreate_active_indexes(_NEW_ACTIVE)


def downgrade() -> None:
    """Fail the waiting jobs, restore the previous active-job indexes and drop the wait columns."""
    # 1. The previous code knows no 'waiting' state: fail those jobs and their documents first.
    op.execute("UPDATE document SET status = 'failed' WHERE status = 'waiting'")
    op.execute(
        "UPDATE job SET status = 'failed', finished_at = now(), "
        "error_type = 'schema_downgraded', "
        "error = 'the job was waiting for a provider quota when the schema was downgraded — re-run it' "
        "WHERE status = 'waiting'"
    )
    # 2. The previous predicates, then the previous ``job`` shape.
    _recreate_active_indexes(_OLD_ACTIVE)
    for column in (
        "correlation_id",
        "force",
        "wait_stage",
        "wait_scope",
        "wait_count",
        "wait_since",
        "wait_resume_at",
        "wait_reason",
    ):
        op.drop_column("job", column)
